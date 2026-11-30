"""Setup chat of the csl-init pipeline (CslInitPipeline): the initialization experiment (Seongho).

Same contract as BaselinePipeline.init_turn (one guide message per call, InitResult(done=True) on the
closing message), with its own prompts and reply limits so they can be changed freely without touching
csl / csl-shorten. Revisions are logged at the top of this file.

v1 (2026-11-27), from trying csl's setup chat:
- the first question is a concrete one the learner can answer from what they think, not "explain what you
  understand about it";
- the guide may close after the first reply (INIT_MIN_REPLIES 2 -> 1, INIT_MAX_REPLIES 4 -> 3);
- a follow-up asks only about something the learner has not said yet.

v2 (2026-11-30), from trying v1 on antibiotic resistance: the follow-ups still felt like the same question
again.
- the first message offers 3 numbered candidate explanations and asks which is closest to what the learner
  thinks and why, or for their own idea;
- before asking a follow-up the guide compares it with every question it already asked; one that asks the
  same thing in other words is not asked, and the chat closes instead;
- a follow-up (if any) is about a different point, and may again offer 2-3 short options for a concrete case.
"""
from __future__ import annotations

from ...llm import extract_json, get_llm
from ...session import Session
from ..base import InitResult, PipelineError, TextSink
from ..baseline import LANG, ends_with_question, without_closing_remark

# What the classroom builder needs from this chat (build_classroom reads the whole chat): one concrete
# question, the learner's own account of the mechanism, and the part of it that is weakest or missing.
SETUP_SYSTEM = """You are the setup guide of a learning app. In the app, simulated classmates with incomplete understanding discuss a topic so that the learner notices gaps in their own understanding. You are running a short setup chat before the discussion.
The chat has one job: find out (1) the one concrete why/how question the session is about, (2) what the learner thinks the mechanism is, and (3) which part of their account is thin, vague or missing. As soon as you have all three, close the chat. The learner should feel the chat is quick and easy: never make them repeat themselves, and never ask the same thing twice in other words.
Write in {lang}. Be brief. Never explain the topic, never say whether the learner or any option is right, never hint at the answer. State no fact about the topic beyond what an option says.

{stage}"""

_CLOSING = "in one sentence state the specific point the session will be built around (the part of their explanation that most needs examining). Then say you are setting up the classroom. This is the last message of the setup chat and the learner cannot reply to it: do not ask anything, do not invite them to explain more, and do not end with a question."

SETUP_STAGES = {
    "ask": (
        'The learner entered this topic: "{topic}". Write the first message in this shape:\n'
        "- One short sentence that narrows the topic to one concrete why/how question (if it is broad) and asks it.\n"
        "- Then exactly 3 candidate explanations, each on its own line, numbered \"1)\", \"2)\", \"3)\". Each is how "
        "a student might honestly explain it, in everyday words, at most about 15 words. They must clearly differ "
        "from each other in the mechanism, not just in wording. Most of them should be common misconceptions; at "
        "most one is the accepted explanation, stated just as plainly as the others, and not always in the same "
        "position. Do not mark or hint which one is right.\n"
        "- Then one short line asking which one is closest to what they think and why, in a few words, or to "
        "write their own idea if none fits. Say that a mix, a guess or \"not sure\" is fine.\n"
        "Put a line break between the parts. No other text."
    ),
    "decide": (
        'Topic: "{topic}". First check the chat for the three things you need. A chosen option with a reason, '
        "a mix of options, or the learner's own idea all count as their account of the mechanism; the link they "
        "left unexplained is the thin part. Then write ONE of these two messages, never a mix of both.\n"
        "(a) Only if their account is still unclear (for example they answered \"not sure\" to everything, or "
        "picked options that contradict each other): ask one question about a point not asked about before. "
        "Before you write it, compare it with every question the guide already asked in the chat; if it asks for "
        "the same thing in other words, do not ask it and write (b) instead. You may make it concrete with 2-3 "
        "short numbered options about one specific case (\"in this case, what would happen?\"), each on its own "
        "line. Do not bring in a concept the learner has not met in the chat. End the message with the question.\n"
        "(b) Otherwise, and whenever in doubt, close the setup chat: " + _CLOSING
    ),
    "close": 'Topic: "{topic}". Close the setup chat: ' + _CLOSING,
}

# ask (with options) -> (a follow-up only while the learner's account is unclear) -> closing message.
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
    else:
        stage = "decide" if replies < INIT_MAX_REPLIES else "close"
    may_close = replies >= INIT_MIN_REPLIES
    system = SETUP_SYSTEM.format(
        lang=LANG[session.language], stage=SETUP_STAGES[stage].format(topic=session.topic)
    ) + (SETUP_VERDICT if may_close else "")
    if not may_close:  # the first question: always answered by the learner
        messages = [{"role": "system", "content": system}, {"role": "user", "content": session.topic}]
        async for chunk in get_llm().stream(messages, temperature=0.5, max_tokens=400):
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
