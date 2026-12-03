"""Setup chat of the csl-init pipeline (CslInitPipeline): the initialization experiment (Seongho).

Same contract as BaselinePipeline.init_turn (one guide message per call, InitResult(done=True) on the
closing message), with its own prompts and limits so they can be changed freely without touching
csl / csl-shorten. The classroom is csl's, plus STATE_ONLY_RULE. Revisions:

v1 (2026-11-27): one concrete first question instead of "explain what you understand"; may close after the
first reply; a follow-up only asks about what the learner has not said yet.
v2 (2026-11-30): 3 numbered candidate explanations in the first message. Dropped in v3: seeing the options,
a learner can believe they understand more than they do.
v3 (2026-12-03):
- the learner, not the guide, narrows a broad topic: the guide asks what exactly they are curious about and
  offers example questions only when the learner asks for them;
- the understanding question comes once the question is settled (the "scope" part does not count towards
  the understanding limit; scratch["csl_init"]["settled_at"] records where it ended);
- peer knowledge states describe what a student currently believes, never how they will act or answer
  (STATE_ONLY_RULE), so they can still change in the discussion.
"""
from __future__ import annotations

from typing import Any

from ...llm import extract_json, get_llm
from ...session import Session
from ..base import Classroom, InitResult, PipelineError, TextSink
from ..baseline import LANG, ends_with_question, without_closing_remark
from . import knowledge

SETUP_SYSTEM = """You are the setup guide of a learning app. In the app, simulated classmates with incomplete understanding discuss a topic so that the learner notices gaps in their own understanding. You are running a short setup chat before the discussion.
The chat has one job: find out (1) the one concrete why/how question the learner wants to explore, chosen by the learner and never by you, (2) what the learner currently thinks the answer or mechanism is, and (3) which part of their account is thin, vague or missing. As soon as you have all three, close the chat. The learner should feel the chat is quick and easy: never make them repeat themselves, and never ask the same thing twice in other words.
Write in {lang}. Be brief: 1-3 sentences. Never explain the topic, never say whether the learner is right, never hint at the answer, state no fact about the topic, and never offer candidate answers or explanations to choose from.

{stage}"""

_UNDERSTANDING_QUESTION = (
    "ask ONE direct question about what they currently think makes it happen, for example \"What do you think "
    "makes ... happen?\". Do not ask them to explain everything they know. Say in a few words that a guess is fine."
)

_CLOSING = "in one sentence state the specific point the session will be built around (the part of their explanation that most needs examining). Then say you are setting up the classroom. This is the last message of the setup chat and the learner cannot reply to it: do not ask anything, do not invite them to explain more, and do not end with a question."

SETUP_STAGES = {
    "scope": (
        'The learner\'s topic: "{topic}". Decide whether the topic, together with anything the learner has said '
        "in the chat, already names one concrete thing to explain (one why/how question).\n"
        "- If it does: set topic_settled to true. Name that question in a few words, using the learner's words, "
        "and " + _UNDERSTANDING_QUESTION + "\n"
        "- If it does not (a whole field, or a subject with many separate questions in it): set topic_settled to "
        "false. Do not pick a narrower question for them. Ask what exactly they are curious about in it, and say "
        "that if they are not sure, they can ask you for a few examples.\n"
        "- If the learner has just asked for examples: set topic_settled to false. Give 2-3 short example "
        "questions within their topic, each on its own line, as different from each other as possible. They are "
        "questions only, with no answer or explanation. Then say they can pick one, change one, or write their own."
    ),
    "scope_last": (
        'The learner\'s topic: "{topic}". The learner has already spent several messages narrowing the topic, so '
        "settle it now: set topic_settled to true, take the question from what they said, in their own words (the "
        "example they picked or changed, if any; otherwise the most specific thing they mentioned), name it in a "
        "few words, and " + _UNDERSTANDING_QUESTION
    ),
    "decide": (
        'Topic: "{topic}". The question was settled earlier in the chat; set topic_settled to true. First check '
        "the chat for the three things you need. Then write ONE of these two messages, never a mix of both.\n"
        "(a) Only if the learner's account of the mechanism is still unknown, or it is unclear which part of it "
        "is thin: ask one short question about a part they have not addressed yet. Before you write it, compare "
        "it with every question the guide already asked; if it asks for the same thing in other words, write (b) "
        "instead. A guess or \"I don't know\" is a complete answer to that point. Prefer a concrete question (what "
        "they expect in a specific case) over \"what do you mean by ...\". Do not bring in a concept, term or fact "
        "they have not mentioned. End the message with the question.\n"
        "(b) Otherwise, and whenever in doubt, close the setup chat: " + _CLOSING
    ),
    "close": 'Topic: "{topic}". Set topic_settled to true. Close the setup chat: ' + _CLOSING,
}

SETUP_VERDICT = """

Answer with a single JSON object and nothing else, in this order: {"topic_settled": true|false, "done": true|false, "message": "<the message the learner reads>"}
"done" is your decision, and the message has to match it. true: the message closes the setup chat and asks or requests nothing from the learner. false: it asks the learner something, and it says nothing about setting up the classroom. While the topic is being narrowed, "done" is always false."""

# Learner replies spent on narrowing the topic before the guide is told to settle it.
SCOPE_MAX_REPLIES = 3
# Learner replies after the question is settled: the answer to the understanding question, then at most one
# follow-up. From UNDERSTANDING_MAX_REPLIES on the guide is told to close.
UNDERSTANDING_MAX_REPLIES = 2

# Added to csl's classroom rules for csl-init. Peers must be able to change their minds in the discussion,
# so their starting state records understanding only (2026-12-03: some generated states read like stage
# directions, e.g. a peer that "insists" on an answer).
STATE_ONLY_RULE = """- A peer's beliefs, explanation and description record only what the student currently believes and how they think it works: a snapshot that the discussion can change. Never write how the student will or should act, argue or answer, and never a conclusion they are headed for: no "insists", "refuses to accept", "will not change their mind", "must answer", "should argue", "eventually realizes", "is convinced only if", "keeps claiming". A belief is a claim about the topic (with how sure the student is, if that matters), not a rule for the conversation."""


def _scratch(session: Session) -> dict[str, Any]:
    return session.scratch.setdefault("csl_init", {})


def _stage(replies: int, settled_at: int | None) -> str:
    if settled_at is None:
        return "scope" if replies < SCOPE_MAX_REPLIES else "scope_last"
    return "decide" if replies - settled_at < UNDERSTANDING_MAX_REPLIES else "close"


async def init_turn(session: Session, out: TextSink) -> InitResult:
    transcript = session.init_transcript
    replies = sum(1 for m in transcript if m.role == "user")
    scratch = _scratch(session)
    settled_at = scratch.get("settled_at")
    stage = _stage(replies, settled_at)
    system = SETUP_SYSTEM.format(
        lang=LANG[session.language], stage=SETUP_STAGES[stage].format(topic=session.topic)
    ) + SETUP_VERDICT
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
        data = {"message": raw, "done": not ends_with_question(raw), "topic_settled": settled_at is not None}
    text = str(data.get("message") or "").strip()
    if not text:
        raise PipelineError("the setup guide returned no message")
    settled = settled_at is not None or stage == "scope_last" or data.get("topic_settled") in (True, "true")
    if settled and settled_at is None:
        scratch["settled_at"] = replies  # the understanding question is asked in this message
    # Never closes before the learner has answered the understanding question.
    may_close = settled_at is not None
    done = may_close and data.get("done") in (True, "true") and not ends_with_question(text)
    if not done:
        text = without_closing_remark(text)
    await out.write(text)
    # Not settled: this message asks the learner to narrow the topic (or lists examples they asked for).
    return InitResult(done=done, topic_rejected=not settled)


async def build_classroom(session: Session) -> Classroom:
    rules = [knowledge.CLASSROOM_PEER_RULES, knowledge.FOCUS_RULE, STATE_ONLY_RULE]
    return await knowledge._setup.build_classroom(
        session,
        explanation="how this student currently thinks it works, in their own words, in 1-3 sentences",
        peer_rules="\n".join(rules),
    )
