"""OpenRouter access for pipelines.

    from app.llm import get_llm
    llm = get_llm()
    text = await llm.complete([{"role": "user", "content": "..."}])
    async for chunk in llm.stream(messages): ...
    data = await llm.complete_json(messages)          # dict
    ... = await llm.complete(messages, fast=True)     # OPENROUTER_MODEL_FAST

Every call is logged to the session's event log as `llm.call` (model, latency,
and when the provider reports them: token usage, cost, reasoning tokens, prompt
tokens read from / written to the prompt cache; `truncated` when the reply was
cut off at max_tokens), which is what you need for cost and latency numbers later.

The model ids come from backend/.env (OPENROUTER_MODEL, OPENROUTER_MODEL_FAST)
unless an override was set at runtime from the admin page (set_model_override);
the override applies from the next call on.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, AsyncIterator, Optional

from .config import Settings, get_settings
from .pipeline.base import PipelineError
from .session import current_session

Messages = list[dict[str, str]]


class InvalidModelJSON(PipelineError):
    """The model returned text, but its JSON could not be parsed after the allowed attempts."""


class TruncatedModelJSON(InvalidModelJSON):
    """complete_json(reject_truncated=True): the reply was cut off at max_tokens.

    In JSON mode the provider may still close the object it was writing, so the cut-off reply can parse.
    """


# Runtime override of the model ids: (model, model_fast). "" = use the .env value.
_override: tuple[str, str] = ("", "")


def set_model_override(model: str, model_fast: str) -> None:
    global _override
    _override = (model.strip(), model_fast.strip())


def model_override() -> tuple[str, str]:
    return _override


def effective_models(settings: Settings) -> tuple[str, str]:
    """(model, model_fast) in use now. model_fast is "" when fast calls use `model`."""
    return _override[0] or settings.openrouter_model, _override[1] or settings.openrouter_model_fast


def sonnet_token_limit(client: LLM, default: int, sonnet: int, *, fast: bool = False) -> int:
    """Allow for Sonnet's reasoning tokens on calls that opt in to a larger budget."""
    settings = getattr(client, "settings", None)
    if settings is None:  # An injected client may not route by model.
        return default
    main, quick = effective_models(settings)
    name = quick if fast and quick else main
    return sonnet if name.startswith("anthropic/claude-sonnet-") else default


def extract_json(text: str) -> dict[str, Any]:
    """Parse a JSON object out of a model reply (tolerates code fences and chatter)."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in model output")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("model output is not a JSON object")
    return data


# Ask OpenRouter to include token counts and the cost in `usage`.
USAGE_ACCOUNTING = {"usage": {"include": True}}


def reasoning_param(setting: str) -> Optional[dict[str, Any]]:
    """OpenRouter's `reasoning` request field for LLM_REASONING.

    Models such as claude-haiku-5.5 decide on their own to think before answering, and the thinking
    tokens count against max_tokens: a 300-token reply budget can be used up before any text comes
    out. "off" (the default) turns thinking off; "low" / "medium" / "high" set an effort; "default"
    sends nothing and leaves it to the model.
    """
    setting = setting.strip().lower()
    if setting == "off":
        return {"enabled": False}
    if setting in ("low", "medium", "high"):
        return {"effort": setting}
    return None


def _reasoning_only(usage: Any) -> bool:
    """True if the reply has no text because every completion token went into reasoning."""
    details = getattr(usage, "completion_tokens_details", None)
    reasoning = getattr(details, "reasoning_tokens", None) or 0
    return bool(reasoning) and reasoning >= (getattr(usage, "completion_tokens", None) or 0)


REASONING_ONLY = (
    "the model used its whole max_tokens budget for reasoning and wrote no text "
    "(set LLM_REASONING=off, or pick a model that can answer without reasoning)"
)


def _truncated(finish_reason: Any, usage: Any, max_tokens: Optional[int]) -> bool:
    """True if the reply was cut off at max_tokens.

    The finish reason decides when the provider reports one; without it, a reply that used the whole
    max_tokens budget counts as cut off.
    """
    if finish_reason:
        return finish_reason == "length"
    completion = getattr(usage, "completion_tokens", None)
    return bool(max_tokens) and isinstance(completion, int) and completion >= max_tokens


class LLM:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: Any = None
        self._sem = asyncio.Semaphore(settings.llm_concurrency)

    @property
    def client(self) -> Any:
        if self._client is None:
            st = self.settings
            if not st.openrouter_api_key or not effective_models(st)[0]:
                raise PipelineError("OPENROUTER_API_KEY and OPENROUTER_MODEL must be set in backend/.env")
            from openai import AsyncOpenAI

            headers = {"X-Title": st.openrouter_app_title}
            if st.openrouter_app_url:
                headers["HTTP-Referer"] = st.openrouter_app_url
            self._client = AsyncOpenAI(
                api_key=st.openrouter_api_key,
                base_url=st.openrouter_base_url,
                default_headers=headers,
                timeout=st.llm_timeout_seconds,
                max_retries=2,
            )
        return self._client

    def _base_kwargs(
        self, name: str, messages: Messages, temperature: float, max_tokens: Optional[int]
    ) -> dict[str, Any]:
        extra: dict[str, Any] = dict(USAGE_ACCOUNTING)
        reasoning = reasoning_param(self.settings.llm_reasoning)
        if reasoning is not None:
            extra["reasoning"] = reasoning
        # Sticky routing key: OpenRouter otherwise keys stickiness on a hash of the first system and first
        # user message, which differ between agent roles, so one session's calls could land on different
        # provider endpoints and miss each other's prompt cache.
        session = current_session.get()
        if session is not None:
            extra["session_id"] = session.id
        kwargs: dict[str, Any] = {"model": name, "messages": messages, "temperature": temperature, "extra_body": extra}
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        return kwargs

    async def _create(self, kwargs: dict[str, Any]) -> Any:
        """chat.completions.create, dropping optional fields the model rejects (400/404/422).

        Not every model on OpenRouter supports response_format, and models that always reason
        may reject a request to turn reasoning off. session_id (sticky routing for the prompt cache)
        is optional too: if it is ever rejected, the call goes on without it.
        """
        while True:
            try:
                return await self.client.chat.completions.create(**kwargs)
            except Exception as exc:
                if getattr(exc, "status_code", None) not in (400, 404, 422):
                    raise
                extra = kwargs.get("extra_body", {})
                if "response_format" in kwargs:
                    kwargs.pop("response_format")
                elif "reasoning" in extra:
                    kwargs["extra_body"] = {k: v for k, v in extra.items() if k != "reasoning"}
                elif "session_id" in extra:
                    kwargs["extra_body"] = {k: v for k, v in extra.items() if k != "session_id"}
                else:
                    raise

    def _model(self, model: Optional[str], fast: bool) -> str:
        main, quick = effective_models(self.settings)
        return model or (quick if fast and quick else main)

    def _log(
        self, kind: str, model: str, started: float, usage: Any, chars: int, error: Optional[str] = None,
        *, truncated: bool = False,
    ) -> None:
        session = current_session.get()
        if session is None:
            return
        data: dict[str, Any] = {
            "kind": kind,
            "model": model,
            "seconds": round(time.monotonic() - started, 3),
            "outputChars": chars,
        }
        if usage is not None:
            data["promptTokens"] = getattr(usage, "prompt_tokens", None)
            data["completionTokens"] = getattr(usage, "completion_tokens", None)
            details = getattr(usage, "completion_tokens_details", None)
            reasoning = getattr(details, "reasoning_tokens", None) if details is not None else None
            if reasoning:
                data["reasoningTokens"] = reasoning
            # Prompt cache: tokens of the prompt read from the provider's cache, and tokens written to
            # it. cachedTokens is logged (also as 0) whenever the provider reports the figure, so the
            # admin page can tell "no cache hit" from "not reported".
            prompt_details = getattr(usage, "prompt_tokens_details", None)
            cached = getattr(prompt_details, "cached_tokens", None)
            if isinstance(cached, int):
                data["cachedTokens"] = cached
            written = getattr(prompt_details, "cache_write_tokens", None)
            if isinstance(written, int) and written:
                data["cacheWriteTokens"] = written
            # OpenRouter reports the charged amount (USD) in usage.cost.
            cost = getattr(usage, "cost", None)
            if isinstance(cost, (int, float)):
                data["cost"] = cost
        if truncated:  # The reply was cut off at max_tokens (only present when it happened).
            data["truncated"] = True
        if error:
            data["error"] = error
        session.log("llm.call", data)

    async def stream(
        self,
        messages: Messages,
        *,
        model: Optional[str] = None,
        fast: bool = False,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
    ) -> AsyncIterator[str]:
        """Yield text chunks as the model produces them."""
        name = self._model(model, fast)
        started, usage, chars, finish = time.monotonic(), None, 0, None
        kwargs = self._base_kwargs(name, messages, temperature, max_tokens)
        kwargs.update(stream=True, stream_options={"include_usage": True})
        async with self._sem:
            try:
                stream = await self._create(kwargs)
            except Exception as exc:
                self._log("stream", name, started, None, 0, repr(exc))
                raise
            try:
                async for chunk in stream:
                    if getattr(chunk, "usage", None):
                        usage = chunk.usage
                    if chunk.choices:
                        # The finish reason arrives on the last chunk that has choices.
                        finish = getattr(chunk.choices[0], "finish_reason", None) or finish
                    if chunk.choices and chunk.choices[0].delta.content:
                        text = chunk.choices[0].delta.content
                        chars += len(text)
                        yield text
            finally:
                await stream.close()
                self._log("stream", name, started, usage, chars, truncated=_truncated(finish, usage, max_tokens))
        if not chars and usage is not None and _reasoning_only(usage):
            raise PipelineError(REASONING_ONLY)

    async def complete(
        self,
        messages: Messages,
        *,
        model: Optional[str] = None,
        fast: bool = False,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        json_mode: bool = False,
    ) -> str:
        text, _ = await self._complete(
            messages, model=model, fast=fast, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode
        )
        return text

    async def _complete(
        self,
        messages: Messages,
        *,
        model: Optional[str],
        fast: bool,
        temperature: float,
        max_tokens: Optional[int],
        json_mode: bool,
    ) -> tuple[str, bool]:
        """complete(), also returning whether the reply was cut off at max_tokens."""
        name = self._model(model, fast)
        started = time.monotonic()
        kwargs = self._base_kwargs(name, messages, temperature, max_tokens)
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        async with self._sem:
            try:
                resp = await self._create(kwargs)
            except Exception as exc:
                self._log("complete", name, started, None, 0, repr(exc))
                raise
        choice = resp.choices[0] if resp.choices else None
        text = (choice.message.content or "") if choice is not None else ""
        usage = getattr(resp, "usage", None)
        truncated = _truncated(getattr(choice, "finish_reason", None), usage, max_tokens)
        self._log("complete", name, started, usage, len(text), truncated=truncated)
        if not text and usage is not None and _reasoning_only(usage):
            raise PipelineError(REASONING_ONLY)
        return text, truncated

    async def complete_json(
        self,
        messages: Messages,
        *,
        model: Optional[str] = None,
        fast: bool = False,
        temperature: float = 0.3,
        max_tokens: Optional[int] = None,
        attempts: int = 2,
        reject_truncated: bool = False,
    ) -> dict[str, Any]:
        """Like complete(), but returns a parsed JSON object. Retries on unparsable output.

        reject_truncated=True raises TruncatedModelJSON as soon as a reply is cut off at max_tokens, even
        if it parses (JSON mode can close a cut-off object), and does not retry with the same budget.
        """
        last: Exception | None = None
        for _ in range(attempts):
            text, truncated = await self._complete(
                messages, model=model, fast=fast, temperature=temperature, max_tokens=max_tokens, json_mode=True
            )
            if reject_truncated and truncated:
                raise TruncatedModelJSON(f"model reply was cut off at max_tokens={max_tokens}")
            try:
                return extract_json(text)
            except ValueError as exc:
                last = exc
        raise InvalidModelJSON(f"model did not return valid JSON: {last}") from last


_llm: Optional[LLM] = None


def get_llm() -> LLM:
    global _llm
    if _llm is None:
        _llm = LLM(get_settings())
    return _llm


def set_llm(llm: Any) -> None:
    """Swap the client, e.g. for a fake in tests."""
    global _llm
    _llm = llm
