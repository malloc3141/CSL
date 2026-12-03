from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.llm import LLM, REASONING_ONLY, InvalidModelJSON, TruncatedModelJSON, reasoning_param
from app.pipeline.base import PipelineError
from helpers import make_settings


class BadRequest(Exception):
    status_code = 400


def usage(completion: int, reasoning: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        prompt_tokens=10,
        completion_tokens=completion,
        completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning),
    )


class FakeStream:
    def __init__(self, texts: list[str], final_usage: SimpleNamespace, finish: str | None = None):
        self.chunks = [
            SimpleNamespace(usage=None, choices=[SimpleNamespace(delta=SimpleNamespace(content=t))]) for t in texts
        ]
        if finish is not None:  # The last chunk with choices carries the finish reason and no text.
            last = SimpleNamespace(delta=SimpleNamespace(content=None), finish_reason=finish)
            self.chunks.append(SimpleNamespace(usage=None, choices=[last]))
        self.chunks.append(SimpleNamespace(usage=final_usage, choices=[]))

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for c in self.chunks:
            yield c

    async def close(self):
        pass


class FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append({**kwargs, "extra_body": dict(kwargs.get("extra_body") or {})})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def make_llm(tmp_path, replies, **settings) -> tuple[LLM, FakeCompletions]:
    llm = LLM(make_settings(tmp_path, openrouter_api_key="k", openrouter_model="m", **settings))
    completions = FakeCompletions(replies)
    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return llm, completions


def reply(text: str, u: SimpleNamespace, finish: str | None = None) -> SimpleNamespace:
    choice = SimpleNamespace(message=SimpleNamespace(content=text))
    if finish is not None:
        choice.finish_reason = finish
    return SimpleNamespace(choices=[choice], usage=u)


def test_reasoning_param():
    assert reasoning_param("off") == {"enabled": False}
    assert reasoning_param("High") == {"effort": "high"}
    assert reasoning_param("default") is None


async def test_reasoning_is_off_by_default_and_dropped_if_rejected(tmp_path):
    llm, fake = make_llm(tmp_path, [BadRequest("reasoning cannot be disabled"), reply("hi", usage(2))])
    assert await llm.complete([{"role": "user", "content": "x"}]) == "hi"
    assert fake.calls[0]["extra_body"]["reasoning"] == {"enabled": False}
    assert "reasoning" not in fake.calls[1]["extra_body"]
    assert fake.calls[1]["extra_body"]["usage"] == {"include": True}

    llm, fake = make_llm(tmp_path, [reply("hi", usage(2))], llm_reasoning="default")
    await llm.complete([{"role": "user", "content": "x"}])
    assert "reasoning" not in fake.calls[0]["extra_body"]


async def test_json_mode_fallback_still_works(tmp_path):
    llm, fake = make_llm(tmp_path, [BadRequest("no response_format"), reply('{"a": 1}', usage(5))])
    assert await llm.complete_json([{"role": "user", "content": "x"}], attempts=1) == {"a": 1}
    assert "response_format" in fake.calls[0] and "response_format" not in fake.calls[1]
    assert fake.calls[1]["extra_body"]["reasoning"] == {"enabled": False}


async def test_malformed_output_has_a_distinct_error_after_json_retries(tmp_path):
    llm, fake = make_llm(tmp_path, [reply("unstructured", usage(1)), reply("{unfinished", usage(2))])
    with pytest.raises(InvalidModelJSON):
        await llm.complete_json([{"role": "user", "content": "x"}])
    assert len(fake.calls) == 2


async def test_reply_eaten_by_reasoning_gives_a_clear_error(tmp_path):
    llm, _ = make_llm(tmp_path, [FakeStream([], usage(300, 300))], llm_reasoning="default")
    with pytest.raises(PipelineError, match="reasoning"):
        async for _ in llm.stream([{"role": "user", "content": "x"}], max_tokens=300):
            pass

    llm, _ = make_llm(tmp_path, [reply("", usage(100, 100))], llm_reasoning="default")
    with pytest.raises(PipelineError) as err:
        await llm.complete([{"role": "user", "content": "x"}], max_tokens=100)
    assert str(err.value) == REASONING_ONLY

    llm, fake = make_llm(tmp_path, [FakeStream(["Hel", "lo"], usage(5))])
    assert [c async for c in llm.stream([{"role": "user", "content": "x"}])] == ["Hel", "lo"]
    assert fake.calls[0]["stream"] and fake.calls[0]["stream_options"] == {"include_usage": True}


# In JSON mode the provider closes the object it was writing when the reply hits max_tokens.
CUT_OFF = '{"changed": true, "explanation": "북반구에서 욕조"}'
CUT_OFF_UNCLOSED = '{"changed": true, "explanation": "북반구에서 욕조'


@pytest.mark.parametrize(("text", "finish", "completion"), [
    (CUT_OFF, "length", 40),            # the finish reason decides when the provider reports one
    (CUT_OFF, None, 50),                # no finish reason: the whole budget was used
    (CUT_OFF_UNCLOSED, "length", 50),   # unparsable too, but retrying with the same budget would not help
])
async def test_reject_truncated_fails_at_once_on_a_cut_off_reply(tmp_path, text, finish, completion):
    llm, fake = make_llm(tmp_path, [reply(text, usage(completion), finish), reply('{"changed": false}', usage(5))])
    with pytest.raises(TruncatedModelJSON) as err:
        await llm.complete_json([{"role": "user", "content": "x"}], max_tokens=50, reject_truncated=True)
    assert isinstance(err.value, InvalidModelJSON)
    assert len(fake.calls) == 1  # no second attempt
    assert fake.calls[0]["response_format"] == {"type": "json_object"} and fake.calls[0]["max_tokens"] == 50


@pytest.mark.parametrize(("finish", "completion", "max_tokens"), [
    ("stop", 50, 50),   # a reported "stop" at exactly the budget is complete
    (None, 49, 50),
    (None, 80, None),   # without max_tokens the fallback never applies
])
async def test_reject_truncated_keeps_a_reply_that_was_not_cut_off(tmp_path, finish, completion, max_tokens):
    llm, fake = make_llm(tmp_path, [reply(CUT_OFF, usage(completion), finish)])
    data = await llm.complete_json([{"role": "user", "content": "x"}], max_tokens=max_tokens, reject_truncated=True)
    assert data == {"changed": True, "explanation": "북반구에서 욕조"} and len(fake.calls) == 1


@pytest.mark.parametrize(("finish", "completion"), [("length", 40), (None, 50)])
async def test_without_the_opt_in_a_cut_off_reply_behaves_as_before(tmp_path, finish, completion):
    llm, fake = make_llm(tmp_path, [reply(CUT_OFF, usage(completion), finish)])
    assert await llm.complete_json([{"role": "user", "content": "x"}], max_tokens=50) == {
        "changed": True, "explanation": "북반구에서 욕조",
    }
    assert len(fake.calls) == 1

    # An unparsable cut-off reply is still retried, and complete() still returns the text as it came.
    llm, fake = make_llm(tmp_path, [reply(CUT_OFF_UNCLOSED, usage(completion), finish), reply('{"a": 1}', usage(5))])
    assert await llm.complete_json([{"role": "user", "content": "x"}], max_tokens=50) == {"a": 1}
    assert len(fake.calls) == 2
    llm, _ = make_llm(tmp_path, [reply(CUT_OFF, usage(completion), finish)])
    assert await llm.complete([{"role": "user", "content": "x"}], max_tokens=50, json_mode=True) == CUT_OFF


async def test_llm_call_log_marks_a_cut_off_reply(tmp_path):
    from app.session import Session, current_session

    session = Session("s", "t", "ko", 10)
    logged: list[dict] = []
    session.log = lambda kind, data: logged.append(data) if kind == "llm.call" else None
    llm, _ = make_llm(tmp_path, [
        reply("cut", usage(40), "length"), reply("whole", usage(50), "stop"), reply("fallback", usage(50)),
        reply("whole", usage(10)),
        FakeStream(["Hel"], usage(10), finish="length"), FakeStream(["Hello"], usage(50), finish="stop"),
        FakeStream(["Hello"], usage(50)), FakeStream(["Hello"], usage(5)),
    ])
    token = current_session.set(session)
    try:
        for _ in range(4):
            await llm.complete([{"role": "user", "content": "x"}], max_tokens=50)
        for _ in range(4):
            assert [c async for c in llm.stream([{"role": "user", "content": "x"}], max_tokens=50)]
    finally:
        current_session.reset(token)
    assert [data["kind"] for data in logged] == ["complete"] * 4 + ["stream"] * 4
    assert [data.get("truncated") for data in logged] == [True, None, True, None, True, None, True, None]
    assert all(data["completionTokens"] for data in logged)


async def test_session_id_is_sent_for_sticky_caching_and_dropped_if_rejected(tmp_path):
    from app.session import Session, current_session

    llm, fake = make_llm(tmp_path, [reply("hi", usage(2))])
    await llm.complete([{"role": "user", "content": "x"}])
    assert "session_id" not in fake.calls[0]["extra_body"]  # no session: nothing to key on

    token = current_session.set(Session("sess-123", "topic", "en", 60))
    try:
        llm, fake = make_llm(
            tmp_path, [BadRequest("no reasoning"), BadRequest("no session_id"), reply("hi", usage(2))]
        )
        assert await llm.complete([{"role": "user", "content": "x"}]) == "hi"
        assert fake.calls[0]["extra_body"]["session_id"] == "sess-123"
        assert "reasoning" not in fake.calls[1]["extra_body"] and fake.calls[1]["extra_body"]["session_id"] == "sess-123"
        assert "session_id" not in fake.calls[2]["extra_body"]
    finally:
        current_session.reset(token)
