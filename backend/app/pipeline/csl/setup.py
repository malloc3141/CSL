"""Learner-led setup chat (init_turn: csl and csl-init) and the initial peer models of csl-init (build_classroom)."""
from __future__ import annotations

from ...llm import extract_json, get_llm
from ...session import Session
from ..base import Classroom, InitResult, PipelineError, TextSink
from ..baseline import LANG
from . import knowledge

SETUP_SYSTEM = """You are the setup guide. Help the learner choose a question and give their own first prediction or explanation. A guess or "I don't know" is enough. Your public message is a brief, open question in {lang}; leave the answer for the classmates.

{stage}

Return JSON: {{"topic_settled": true|false, "done": true|false, "message": "..."}}. Use true for topic_settled when the question is clear; done means the learner also gave their own thinking. Leave message empty when done. The app handles the handoff."""

SETUP_STAGES = {
    "scope": (
        "A concrete question is already settled even if its answer is unknown. Ask for the learner's own "
        "thinking without suggesting answers. For a broad topic, ask which part interests them. Offer "
        "possible questions to choose from only when asked for examples."
    ),
    "scope_last": "Use the most specific question in the learner's replies and ask for their own thinking.",
}

SCOPE_MAX_REPLIES = 3
HANDOFF = {"en": "Thanks. I’ll set up the classroom.", "ko": "말씀해 주셔서 감사해요. 이제 교실을 준비할게요."}

CLASSROOM_SYSTEM = """You design a simulated classroom. Create {n} classmates to discuss the learner's question in {lang}. Build on what the learner said. Classmates may agree or disagree, give a reason, ask a question, or suggest a way to check an idea.

Return one JSON object with this structure. Fill the fields for this particular classroom:
{{"focus": "", "tutor": {{"reference": "", "key_points": [], "pitfalls": []}},
 "peers": [{{"name": "", "origin": "", "description": "", "beliefs": [{{"text": "", "accuracy": null}}],
            "explanation": "", "explanation_accuracy": null, "open_questions": []}}]}}

The focus is the learner's question. Give the tutor the answer supported by the facts, or the alternatives if a fact is missing.
For each student, use a given name, a brief origin naming what they noticed, and a description for their card.
Record their beliefs. For explanation, write their actual first remark to the group about the question, in their own voice.
Use correct, partial, incorrect, or null for accuracy. Leave open_questions empty unless they already have a practical question."""


def spoken_view(explanation: str) -> str:
    """Discard directions copied from the original classroom schema in saved rooms."""
    text = explanation.strip()
    normalized = text.casefold().replace("’", "'").rstrip(".")
    if normalized in {
        "one or two sentences this student would say aloud to start the discussion",
        "one sentence for the peer's card: what this student thinks",
        "a one-sentence explanation for the peer's card: what this student thinks",
    }:
        return ""
    return text


async def init_turn(session: Session, out: TextSink) -> InitResult:
    transcript = session.init_transcript
    replies = sum(1 for m in transcript if m.role == "user")
    scratch = session.scratch.setdefault("csl_init", {})
    settled_at = scratch.get("settled_at")
    if settled_at is not None and replies > settled_at:
        # The learner has answered the understanding question. A further guide turn
        # can give away the explanation before either classmate has spoken.
        await out.write(HANDOFF[session.language])
        return InitResult(done=True)
    stage = "scope" if replies < SCOPE_MAX_REPLIES else "scope_last"
    system = SETUP_SYSTEM.format(lang=LANG[session.language], stage=SETUP_STAGES[stage])
    # Every message is one JSON call with the chat as a block of text (see BaselinePipeline.init_turn for
    # why); the guide's messages are short, so it does not matter that they arrive whole.
    chat = "\n".join(f"{'Learner' if m.role == 'user' else 'Guide'}: {m.text}" for m in transcript)
    messages = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": f"Topic: {session.topic}\n\nSetup chat so far:\n{chat or '(nothing yet: write the first message)'}\n\n"
            "Write the guide's next message. Reply with the JSON object only.",
        },
    ]
    raw = (await get_llm().complete(messages, temperature=0.5, max_tokens=400, json_mode=True)).strip()
    try:
        data = extract_json(raw)
    except ValueError:
        if not raw or raw.startswith(("{", "`")):
            raise PipelineError("the setup guide returned neither a message nor valid JSON") from None
        data = {"message": raw}
    topic_status = data.get("topic_settled")
    # Some guides return the resolved question itself in place of the flag.
    named_question = isinstance(topic_status, str) and topic_status.strip().endswith(("?", "？"))
    settled = stage == "scope_last" or topic_status in (True, "true") or named_question
    if settled and data.get("done") in (True, "true"):
        await out.write(HANDOFF[session.language])
        return InitResult(done=True)
    text = str(data.get("message") or "").strip()
    if not text:
        raise PipelineError("the setup guide returned no question")
    if settled:
        scratch["settled_at"] = replies
    await out.write(text)
    # Not settled: this message asks the learner to narrow the topic (or lists examples they asked for).
    return InitResult(done=False, topic_rejected=not settled)


async def build_classroom(session: Session) -> Classroom:
    classroom = await knowledge._setup.build_classroom(session, system_template=CLASSROOM_SYSTEM)
    for state in classroom.states.values():
        if not spoken_view(state.explanation):
            state.explanation = ""
            state.explanation_accuracy = None
    # Only rooms generated with a speakable opening can use it directly. A learner may
    # select a different discussion language after seeing the classroom.
    session.scratch.setdefault("csl_init", {})["opening_language"] = session.language
    return classroom
