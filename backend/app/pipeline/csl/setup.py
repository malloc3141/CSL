"""Setup chat of the csl-init pipeline (CslInitPipeline): the initialization experiment (Seongho).

Same contract as BaselinePipeline.init_turn (one guide message per call, InitResult(done=True) on the
closing message), with its own prompts and reply limits so they can be changed freely without touching
csl / csl-shorten. Revisions are logged at the top of this file.

v1 (2026-11-27), from trying csl's setup chat:
- the first question is a concrete one the learner can answer from what they think ("what do you think
  makes X happen?"), not "explain what you understand about it";
- the guide may close after the first reply when it already knows the learner's mechanism and where it
  is thin (INIT_MIN_REPLIES 2 -> 1, INIT_MAX_REPLIES 4 -> 3);
- a follow-up asks only about something the learner has not said yet, never again about a point they
  already explained, guessed at, or said they do not know.
"""
from __future__ import annotations

from ...llm import extract_json, get_llm
from ...session import Session
from ..base import InitResult, PipelineError, TextSink
from ..baseline import LANG, ends_with_question, without_closing_remark

# What the classroom builder needs from this chat (build_classroom reads the whole chat): one concrete
# question, the learner's own account of the mechanism, and the part of it that is weakest or missing.
SETUP_SYSTEM = """You are the setup guide of a learning app. In the app, simulated classmates with incomplete understanding discuss a topic so that the learner notices gaps in their own understanding. You are running a short setup chat before the discussion.
The chat has one job: find out (1) the one concrete why/how question the session is about, (2) what the learner thinks the mechanism is, in their own words, and (3) which part of their account is thin, vague or missing. As soon as you have all three, close the chat. The learner should feel the chat is quick and easy: never make them repeat themselves.
Write in {lang}. Be brief: 1-3 sentences. Never explain the topic, never say whether the learner is right, never hint at the answer. State no fact about the topic.

{stage}"""

_CLOSING = "in one sentence state the specific point the session will be built around (the part of their explanation that most needs examining). Then say you are setting up the classroom. This is the last message of the setup chat and the learner cannot reply to it: do not ask anything, do not invite them to explain more, and do not end with a question."

_FOLLOW_UP = (
    "ask exactly one short question about the part of the mechanism they have not addressed yet. "
    "Never ask again about something they already explained, even in other words: they said it, so take it "
    "as their view. A guess or \"I don't know\" is a complete answer to that point. Prefer a concrete "
    "question they can answer quickly (what they expect to happen in a specific case, or what connects two "
    "things they said) over \"what do you mean by ...\". Do not bring in a concept, term or fact they have "
    "not mentioned. End the message with that question."
)

SETUP_STAGES = {
    "ask": (
        'The learner entered this topic: "{topic}". If it is broad, narrow it to one concrete why/how question '
        "and say which one you picked in a few words. Then ask ONE direct, specific question about it that the "
        "learner can answer from what they think, for example \"What do you think makes ... happen?\". Do not "
        "ask them to explain everything they know or understand about the topic. Say in a few words that a "
        "guess is fine."
    ),
    "decide": (
        'Topic: "{topic}". First check the chat for the three things you need. Then write ONE of these two '
        "messages, never a mix of both. "
        "(a) Only if the learner's own account of the mechanism is still unknown, or it is unclear which part "
        "of it is thin: " + _FOLLOW_UP + " "
        "(b) Otherwise, and whenever in doubt, close the setup chat: " + _CLOSING
    ),
    "close": 'Topic: "{topic}". Close the setup chat: ' + _CLOSING,
}

# ask -> (follow-ups only while something is missing) -> closing message.
# After INIT_MIN_REPLIES learner replies the guide may close; from INIT_MAX_REPLIES on it is told to.
INIT_MIN_REPLIES = 1
INIT_MAX_REPLIES = 3

SETUP_VERDICT = """

Answer with a single JSON object and nothing else, "done" first: {"done": true|false, "message": "<the message the learner reads>"}
"done" is your decision, and the message has to match it. true: the message closes the setup chat and asks or requests nothing from the learner. false: it asks them one question, and it says nothing about setting up the classroom."""


async def init_turn(session: Session, out: TextSink) -> InitResult:
    transcript = session.init_transcript
    replies = sum(1 for m in transcript if m.role == "user")
    if replies == 0:
        stage = "ask"
    elif replies < INIT_MIN_REPLIES:
        stage = "decide"  # unreachable while INIT_MIN_REPLIES is 1; kept so the limits can be raised
    else:
        stage = "decide" if replies < INIT_MAX_REPLIES else "close"
    may_close = replies >= INIT_MIN_REPLIES
    system = SETUP_SYSTEM.format(
        lang=LANG[session.language], stage=SETUP_STAGES[stage].format(topic=session.topic)
    ) + (SETUP_VERDICT if may_close else "")
    if not may_close:  # the first question: always answered by the learner
        messages = [{"role": "system", "content": system}, {"role": "user", "content": session.topic}]
        async for chunk in get_llm().stream(messages, temperature=0.5, max_tokens=300):
            await out.write(chunk)
        return InitResult(done=False)
    # One JSON call with the chat as a block of text (see BaselinePipeline.init_turn for why).
    chat = "\n".join(f"{'Learner' if m.role == 'user' else 'Guide'}: {m.text}" for m in transcript)
    messages = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": f"Topic: {session.topic}\n\nSetup chat so far:\n{chat}\n\n"
            "Write the guide's next message. Reply with the JSON object only.",
        },
    ]
    raw = (await get_llm().complete(messages, temperature=0.5, max_tokens=400, json_mode=True)).strip()
    try:
        data = extract_json(raw)
    except ValueError:
        if not raw or raw.startswith(("{", "`")):
            raise PipelineError("the setup guide returned neither a message nor valid JSON") from None
        await out.write(raw)
        return InitResult(done=not ends_with_question(raw))
    text = str(data.get("message") or "").strip()
    if not text:
        raise PipelineError("the setup guide returned no message")
    done = data.get("done") in (True, "true") and not ends_with_question(text)
    if not done:
        text = without_closing_remark(text)
    await out.write(text)
    return InitResult(done=done)
