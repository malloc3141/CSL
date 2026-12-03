"""Discussion dynamics: who speaks next (select_speaker) and what they say (speak).

Turn allocation follows the pilot's choice (researches/turn_allocation: centralized selection, S03): a
hidden moderator picks the next speaker from the public discussion. The pilot's weakness of S03 was that
questions went unanswered, so the moderator also names the open question the chosen speaker should take
up (`respond_to`) and says when it has done its job (`wrap_up`). It still only points; it never says
what anyone should believe or answer.

The tutor is not a speaker candidate, as in the pilot: the moderator picks among the students and,
separately, judges whether the tutor has a reason to step in (`tutor`: off_topic / stagnation /
missing_information, or none). A wrong answer, a productive disagreement or a question the students have
not had a chance to answer is not a reason. PEERS_BETWEEN_TUTOR is only a lower bound, not a trigger.

All of this is read fresh from the full transcript on every call, so nothing has to be stored between
turns: neither method may change anything (base.py), because the server may throw a prepared turn away.
Rule-based shortcuts handle the learner's messages and the closing, as before.

The original CSL discussion uses a neutral reader before a peer speaks. In csl-init, a student opens
from their view of the shared question. Subsequent speakers read the public exchange directly. The
moderator chooses a peer, the tutor, a learner invitation or a close. All roles receive the full
transcript through prompting.build_messages.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from ...llm import extract_json, get_llm, sonnet_token_limit
from ...protocol import KnowledgeState, Message
from ...session import Session
from ..base import PipelineError, SpeakerDecision, TextSink
from ..baseline import ends_with_question
from . import knowledge, setup
from ._peer_speech import PeerSpeechSink
from .prompting import LANG, USER_LABEL, build_messages, session_block

log = logging.getLogger("csl.discussion")

# ---------------------------------------------------------------- role blocks (static per session)

MODERATOR_ROLE = """ROLE: hidden moderator. You only decide who speaks next; nobody sees your output.

Key points the discussion should eventually reach (do not reveal them): {key_points}

1. speaker: the student who speaks next (never the tutor, never the one who spoke last).
- Students carry the discussion: they question and build on each other. If the last message asked a specific student something, pick that student.
- Keep track of questions. A question is open until someone has actually answered it with a reason (agreeing, repeating it or saying "good question" is not an answer). Prefer the student an open question was addressed to, or one who can take up an open question nobody was asked by name.
- Prefer a student whose view has not been examined yet over one who just repeated themselves.

2. respond_to: the turn number of the open question that student should answer first, or null. Only a question addressed to that student or to everyone, not yet answered, and not already taken up by someone else.

3. tutor: whether the tutor, who is watching, should step in now instead. Usually "none": the tutor is a supporter, not a competitor for turns.
- "off_topic": the discussion has drifted away from the focus.
- "stagnation": for several turns the students have repeated the same point or question without new reasons.
- "missing_information": the students need a fact they cannot work out from what they know or what was said.
- Not a reason on its own: the last answer was wrong, the students disagree productively, or a question has not yet had a chance to be answered by the students. Let them work.
- The instruction below says whether the tutor may step in right now; if not, tutor must be "none".

4. invite_user: true only if the students have reached the edge of a key idea but cannot make the connection, so the tutor will ask the learner to explain it. The instruction below says whether an invitation is allowed right now.

5. wrap_up: true only if the students have between them reached the key points and the learner has had a chance to explain, so the tutor can close the discussion.

Output a single JSON object and nothing else:
{{"speaker": "<student id>", "respond_to": <turn number or null>, "tutor": "none"|"off_topic"|"stagnation"|"missing_information", "invite_user": true|false, "wrap_up": true|false}}"""

PEER_ROLE = """ROLE: one of the students. The instruction after the discussion says which student you are and gives that student's current understanding.

Use only your assigned understanding and the public discussion as factual premises. You can work out a prediction from them. An outside fact, date, or measurement you happen to know is unavailable to this student unless a premise supplies it.
You are a student discussing the case. People mentioned in the topic are people you are reasoning about. You took part in an event only if your assigned understanding or the public discussion explicitly says you did. When a belief has no stated source, give your own judgment in the first person singular: "I think that applies here." If challenged, "That was my assumption. What makes you doubt it?" You may be wrong without knowing it.
Treat a group's habits, a previous decision, and a firsthand observation as distinct factual claims. Only mention one when you can point to where that history was supplied, with the original speaker correctly attributed. Framing an invented account as an assumption still invents an account.
Your beliefs and your current explanation together describe what you think. A condition stated only in the explanation still applies when answering a classmate. If it says something starts, stops, or applies only in a particular case, keep that limit in your answer. You can acknowledge what someone observed, predict what you expect, or ask how the two fit together. Only give a different explanation as your own when your supplied understanding supports it.
If someone asked you something and it has not been answered yet, answer it first, or say why you cannot answer it yet.
If you are still stuck on a question that was already asked, say exactly what information is missing.

Write only your next message: 1-3 sentences, in the discussion language, conversational, no lists. Start directly with what you say: no name, no "[T..]" label, no "Name:" prefix (those labels only mark messages in the record above)."""

# The csl-shorten pipeline (CslShortenPipeline) replaces the role above with this one: the student holds
# their explanation until a fact or reason is given against it, does not repeat themselves or close on what
# they are unsure about, and keeps to about 60 words.
PEER_ROLE_SHORTEN = """ROLE: one of the students. The instruction after the discussion says which student you are and gives that student's current understanding.

Use only your assigned understanding and the public discussion as factual premises. You can work out a prediction from them. An outside fact, date, or measurement you happen to know is unavailable to this student unless a premise supplies it.
You are a student discussing the case. People mentioned in the topic are people you are reasoning about. You took part in an event only if your assigned understanding or the public discussion explicitly says you did. When a belief has no stated source, give your own judgment in the first person singular: "I think that applies here." If challenged, "That was my assumption. What makes you doubt it?" You may be wrong without knowing it.
Treat a group's habits, a previous decision, and a firsthand observation as distinct factual claims. Only mention one when you can point to where that history was supplied, with the original speaker correctly attributed. Framing an invented account as an assumption still invents an account.
Your beliefs and your current explanation together describe what you think. A condition stated only in the explanation still applies when answering a classmate. If it says something starts, stops, or applies only in a particular case, keep that limit in your answer. You can acknowledge what someone observed, predict what you expect, or ask how the two fit together. Only give a different explanation as your own when your supplied understanding supports it.
If someone asked you something and it has not been answered yet, answer it first, or say why you cannot answer it yet.
If you are still stuck on a question that was already asked, say exactly what information is missing, once; do not bring the same gap up again in later messages.
You hold your current explanation with the confidence of someone who has not been shown otherwise. A question from the tutor or a classmate is not evidence against it; keep it until someone gives a fact, an observation or a reason it cannot account for, and say so plainly when that happens. Do not argue against your own explanation or supply the fact that would undermine it yourself: that has to come from someone else.
Changing your mind takes more than one message. When a classmate offers a competing explanation, first say what in it does not fit what you believe, or ask the question your own explanation makes you ask. Concede only the specific point that a stated fact or example forces, and keep the rest of your view. You know no more than your beliefs and explanation say: do not work out the textbook answer on your own.
Every message moves the discussion: give a reason, an example, a consequence of your view, or a specific disagreement. Do not repeat what you or the previous speaker already said, and do not round off a message with a list of what you are unsure about.

Write only your next message: 1-3 sentences and at most about 60 words, in the discussion language, conversational, no lists. Start directly with what you say: no name, no "[T..]" label, no "Name:" prefix (those labels only mark messages in the record above)."""

TUTOR_ROLE = """ROLE: the tutor.

Reference explanation (for your eyes only, never recite it):
{reference}
Key points: {key_points}

You listen while the students make progress. When you step in, address one specific error or contradiction with a single fact or a small thought experiment, then hand the question back to the students. Ask the learner something only when your instruction below says so. Never give the full explanation.

Write only your next message: 2-4 sentences, in the discussion language, no lists. Start directly with what you say: no name, no "[T..]" label, no "Name:" prefix."""

TUTOR_DIRECTIVES = {
    "open": "Open the discussion with one focused question about the focus.",
    "invite": "The students are close. Say in one sentence what they have worked out, without explaining the missing connection yourself. Then turn to the learner who has been watching and ask them to explain that connection to the students. The question is for the learner only: do not name or address any student in it, and make it clear that you are now asking the one who has been listening (in Korean, e.g. \"지금까지 들으신 걸 바탕으로 직접 설명해 주실래요?\"). Add that a complete or correct answer is not expected.",
    "feedback": "The learner has just explained their understanding. Say specifically which part is right, and which connection is missing or wrong and why, without supplying the full answer. Then invite them to refine it or let the students pick it up.",
    "answer": "The learner has just said something. If it is a question, answer it briefly and accurately and hand back to the students. If they want to move on or change direction, steer the discussion that way.",
    "refocus": "The discussion has drifted from the focus. In one sentence connect what was just said back to the focus, then ask one concrete question that brings the students back to it, addressed to one student by name.",
    "inform": "The students need a fact they cannot work out themselves. Give exactly that one fact or clue, as briefly as possible and without explaining what follows from it, then ask one student by name what it changes in their thinking.",
    "unstick": "The discussion is going in circles. Name the point the students keep returning to in one short phrase, then move them forward with one new fact or a small thought experiment that bears on exactly that point, or turn them to a key point nobody has examined yet. End with a question to one student by name.",
    "close": "Close the discussion. In 2-3 sentences, say what the students worked out together, and leave the learner one open question worth thinking about on their own. Do not recite the full explanation. Thank everyone in a few words.",
}
# csl-shorten: the opening question gives nothing away.
TUTOR_OPEN_SHORTEN = "Open the discussion with one focused question about the focus: ask the students what they think happens and why. The students hold different, partly wrong explanations, and they should bring those out themselves, so your question gives nothing away: state no fact from your reference, do not describe the case in a way that already settles a point a student might get wrong, and offer no candidate answers to choose from. Name the situation in the words of the focus and add no detail about how the thing works (for example that an amount is fixed, that something stays the same, or what a part does). 1-2 sentences."
# csl-shorten: a peer's first message is where its own (partly wrong) model has to come out as it stands.
PEER_FIRST_MESSAGE = (
    "This is your first message in the discussion. Give your current explanation as your answer, exactly as "
    "you believe it, including the parts a teacher would call wrong: every belief listed below is something "
    "you are sure of. Do not soften it, do not add a caveat against it, and use no fact that is not in your "
    "beliefs or explanation. If a classmate has already said something different, say that you see it "
    "differently and give your own account."
)
# How a peer's instruction ends: csl, then csl-shorten.
PEER_TAIL = (
    "If your understanding leaves part of the question open, say what you cannot tell yet. "
    "Speak only the reply."
)
PEER_TAIL_SHORTEN = (
    "If you already gave this explanation in an earlier message, do not say it again in full: point to "
    "it in a few words and add ONE new thing (a concrete case, or a consequence, or exactly what you "
    "accept or reject in a classmate's point). "
    "Mention something you cannot tell only if you were asked for it directly and your understanding "
    "cannot answer it, in a few words, and not if you or the previous speaker already said it. "
    "End on your point: the last sentence is not about what you are unsure of or cannot tell. "
    "Speak in the first person and never refer to yourself by name. "
    "Keep it short, like a spoken turn in a seminar: 2 or 3 sentences, 50 words at most. Speak only the reply."
)
PEER_DIRECTIVES = {
    "react": "The learner has just spoken: respond to them directly from your own understanding (restate what you took from it, or question an assumption or a missing step).",
}

INVITE_MIN_TURN = 6
INVITE_GAP = 8
# The moderator may ask to close only after this many discussion messages.
WRAP_UP_MIN_TURN = 16
# After the tutor speaks, at least this many student messages come before the tutor may step in again
# (the pilot's rule). A lower bound only: whether the tutor steps in is the moderator's judgment.
# The learner rules (feedback / answer) and closing are exempt.
PEERS_BETWEEN_TUTOR = 2
# The moderator's reasons for the tutor to step in, and the tutor's instruction for each.
INTERVENTIONS = {"off_topic": "refocus", "stagnation": "unstick", "missing_information": "inform"}

DISCUSSION_MODERATOR = """Choose who should reply to the latest turn. Give a question to someone who can answer it. If classmates keep making the same point, bring in the tutor to move the discussion forward or close if the exchange has run its course. Invite the learner when their view would help. Close when the learner wants to finish.
Return JSON with action from the available choices. For a peer, set speaker to one of the eligible student IDs. Return only action and speaker."""

DISCUSSION_PEER = """Talk like a classmate. Respond to the point they're making. A sentence or two is usually enough, and a brief agreement is fine."""

DISCUSSION_TUTOR = "Speak directly to the group as their tutor."
DISCUSSION_TUTOR_ACTIONS = {
    "open": "Ask one concrete question about the focus to get people talking.",
    "reply": (
        "Answer the last speaker's question or respond to their point. If the group is repeating itself, offer a "
        "concrete way to settle the point. Keep it to one short paragraph of a few plain sentences, without lists or "
        "headings."
    ),
    "invite": "Ask the learner one concrete question about the students' discussion. Leave the answer to them.",
    "close": "Wrap up in a sentence or two using what people actually said. Leave a real disagreement visible.",
}


# ---------------------------------------------------------------- helpers

def tutor_notes(session: Session) -> dict[str, Any]:
    """The tutor's hidden notes written by build_classroom (knowledge side).

    Contract with knowledge.py: {"reference": str, "key_points": [str]} under scratch["baseline"]["tutor"]
    for now (the baseline's key). Change both sides together.
    """
    notes = (session.scratch.get("baseline") or {}).get("tutor")
    return notes if isinstance(notes, dict) else {}


def last_invite(session: Session) -> int:
    return int((session.scratch.get("baseline") or {}).get("last_invite") or 0)


def _key_points(session: Session) -> str:
    return json.dumps(tutor_notes(session).get("key_points") or [], ensure_ascii=False)


def _session_block(session: Session) -> str:
    return session_block(session.topic, session.focus, session.language, session.participants)


def _state_text(state: KnowledgeState) -> str:
    beliefs = "\n".join(f"- {b.text}" for b in state.beliefs) or "- (none)"
    questions = f"Questions you have: {'; '.join(state.open_questions)}\n" if state.open_questions else ""
    return f"{questions}Beliefs:\n{beliefs}\nCurrent explanation: {state.explanation or '(none yet)'}"


def rotate(session: Session, exclude: Optional[str]) -> str:
    """Fallback: the peer who has been silent the longest."""
    spoken = [m.speaker_id for m in session.transcript]
    peers = [p.id for p in session.peers if p.id != exclude] or [p.id for p in session.peers]
    return min(peers, key=lambda pid: max((i for i, s in enumerate(spoken) if s == pid), default=-1))


def _by_turn(session: Session, turn: Any) -> Optional[Message]:
    if isinstance(turn, bool) or not isinstance(turn, int):
        return None
    return next((m for m in session.transcript if m.turn_number == turn), None)


def _flag(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


# ---------------------------------------------------------------- requests (pure: also used by tests)

def moderator_request(session: Session, can_invite: bool, tutor_allowed: bool = True) -> list[dict[str, Any]]:
    transcript = session.transcript
    counts = {p.id: sum(1 for m in transcript if m.speaker_id == p.id) for p in session.participants}
    tail = (
        f"Messages so far per participant: {json.dumps(counts, ensure_ascii=False)}\n"
        f"Last speaker (cannot be picked): {transcript[-1].speaker_id if transcript else 'none'}\n"
        f"Tutor may step in now: {'yes' if tutor_allowed else 'no, tutor must be none'}\n"
        f"Invitation allowed now: {'yes' if can_invite else 'no, invite_user must be false'}\n"
        f"Closing allowed now: {'yes' if len(transcript) >= WRAP_UP_MIN_TURN else 'no, wrap_up must be false'}\n"
        "Who speaks next? Output the JSON object only."
    )
    role = MODERATOR_ROLE.format(key_points=_key_points(session))
    return build_messages(_session_block(session), role, transcript, session.language, tail)


def _respond_to_text(session: Session, decision: SpeakerDecision) -> str:
    target = _by_turn(session, decision.meta.get("respondTo"))
    if target is None:
        return ""
    who = USER_LABEL.get(session.language, "Learner") if target.role == "user" else target.speaker_name
    return (
        f"Before anything else, take up the open question in [T{target.turn_number}] from {who}: answer it from "
        "your own understanding, or say honestly why you cannot answer it yet."
    )


def _discussion_speech(session: Session, decision: SpeakerDecision) -> list[dict[str, Any]]:
    agent = session.participant(decision.agent_id or "")
    if agent is None:
        raise ValueError(f"unknown speaker {decision.agent_id!r}")
    history = session.transcript
    if agent.role == "tutor":
        action = decision.directive or "reply"
        role = DISCUSSION_TUTOR
        if action == "reply" and (reference := tutor_notes(session).get("reference")):
            role += f"\nReference for checking a factual answer: {reference}"
        tail = DISCUSSION_TUTOR_ACTIONS[action]
    else:
        role = DISCUSSION_PEER
        state = session.state_of(agent.id) or KnowledgeState()
        view = setup.spoken_view(state.explanation) or " ".join(b.text for b in state.beliefs)
        tail = f"You are {agent.name}."
        if view:
            tail += f" Your current view: {view}"
        if history and history[-1].meta.get("invite"):
            # After a pass there are no new learner words to answer.
            history = history[:-1]
    room = (f"Discussion in {LANG[session.language]}: {session.focus or session.topic}\n"
            "Write only the words your speaker says aloud, without a speaker label.")
    return build_messages(room, role, history, session.language, tail, numbered=False)


def speak_request(
    session: Session, decision: SpeakerDecision, *, peer_context: str | None = None, shorten: bool = False,
    learner_led: bool = False,
) -> list[dict[str, Any]]:
    if learner_led:
        return _discussion_speech(session, decision)
    agent = session.participant(decision.agent_id or "")
    if agent is None:
        raise ValueError(f"unknown speaker {decision.agent_id!r}")
    lang = LANG[session.language]
    respond = _respond_to_text(session, decision)
    if agent.role == "tutor":
        notes = tutor_notes(session)
        role = TUTOR_ROLE.format(
            reference=notes.get("reference") or "(use your own knowledge of the topic)",
            key_points=_key_points(session),
        )
        directive = TUTOR_DIRECTIVES.get(decision.directive or "", "")
        if shorten and decision.directive == "open":
            directive = TUTOR_OPEN_SHORTEN
        lines = [directive, respond]
        tail = "\n".join(x for x in lines if x) + f"\nWrite the tutor's next message, in {lang}."
        tail = tail.lstrip()
    else:
        role = PEER_ROLE_SHORTEN if shorten else PEER_ROLE
        if peer_context is None:
            peer_context = _state_text(session.state_of(agent.id) or KnowledgeState())
        first = shorten and not any(m.speaker_id == agent.id for m in session.transcript)
        lines = [
            f"You are {agent.name} ({agent.id}).",
            PEER_DIRECTIVES.get(decision.directive or "", ""),
            respond,
            PEER_FIRST_MESSAGE if first else "",
            peer_context,
            f"Write {agent.name}'s reply in {lang}. Read both your beliefs and your current explanation. "
            "Choose the part that directly bears on the question. In your first sentence, use that idea "
            "to answer in your own words, keeping exactly when, why and whether you think it holds. "
            + (PEER_TAIL_SHORTEN if shorten else PEER_TAIL),
        ]
        tail = "\n".join(line for line in lines if line)
    return build_messages(_session_block(session), role, session.transcript, session.language, tail)


# ---------------------------------------------------------------- output clean-up

class _PrefixStripper:
    """Drops a leading "[T12] Name:" / "Name:" the model sometimes copies from the transcript format.

    Streams everything else unchanged: it holds back only the first few characters until it can tell.
    """

    def __init__(self, out: TextSink, names: list[str]):
        self.out = out
        self.names = sorted({n for n in names if n}, key=len, reverse=True)
        alternatives = "|".join(re.escape(n) for n in self.names)
        self.pattern = re.compile(rf"^\s*(?:\[T\d+\]\s*)?(?:{alternatives})\s*[:：]\s*") if alternatives else None
        self.limit = max((len(n) for n in names), default=0) + 12
        self.buffer = ""
        self.done = self.pattern is None
        self.skip_space = False

    async def write(self, chunk: str) -> None:
        if self.done:
            if self.skip_space:  # the label ended a chunk: drop the space that follows it
                chunk = chunk.lstrip()
                self.skip_space = not chunk
            if chunk:
                await self.out.write(chunk)
            return
        self.buffer += chunk
        match = self.pattern.match(self.buffer)  # type: ignore[union-attr]
        if match:
            rest = self.buffer[match.end():]
            self.done = True
            self.skip_space = not rest
            if rest:
                await self.out.write(rest)
            return
        if len(self.buffer) >= self.limit or not self._could_still_match():
            await self.flush()

    def _could_still_match(self) -> bool:
        """False as soon as the held-back text can no longer become "[Tn] Name:"."""
        head = re.sub(r"^\[T\d+\]\s*", "", self.buffer.lstrip())
        if re.fullmatch(r"\[T?\d*", head):
            return True  # still inside a "[T12]" label
        head = head.rstrip()
        # "Name" may still be arriving ("Mar"), or be complete and followed by spaces before the colon.
        return any(n.startswith(head) or head == n for n in self.names)

    async def flush(self) -> None:
        if not self.done:
            self.done = True
            if self.buffer:
                await self.out.write(self.buffer)


class _SingleSpeakerSink:
    """Stream one speaker's turn, stopping at an explicit transcript heading for another turn."""

    def __init__(self, out: TextSink, names: list[str], participants: list[str]):
        self.out = out
        self.names = {name.casefold() for name in names}
        labels = sorted(set(filter(None, participants)), key=len, reverse=True)
        choices = "|".join(re.escape(label) for label in labels)
        # Plain "Name:", Markdown "**Name**:" and bracketed "[Name]" are common transcript labels.
        self.heading = re.compile(
            rf"^[ \t]*(?:\[T\d+\][ \t]*)?(?:\*\*)?\[?({choices})"
            r"(?:\](?:[ \t]*[:：])?|(?:\*\*)?[ \t]*[:：])(?:\*\*)?[ \t]*",
            re.IGNORECASE,
        )
        self.initials = {"[", "*", *(label[0].casefold() for label in labels)}
        self.limit = len(labels[0]) + 20
        self.pending = ""
        self.line_start = True
        self.stopped = self.spoken = False

    async def write(self, chunk: str) -> None:
        for part in chunk.splitlines(keepends=True):
            if self.stopped:
                return
            ends_line = part.endswith(("\n", "\r"))
            if self.line_start:
                self.pending += part
                head = self.pending.lstrip()
                possible_label = not head or head[0].casefold() in self.initials
                if possible_label and not ends_line and len(self.pending) < self.limit:
                    continue
                await self._release_start()
            else:
                await self._emit(part)
            self.line_start = ends_line

    async def _release_start(self) -> None:
        text, self.pending = self.pending, ""
        label = self.heading.match(text)
        if label:
            if self.spoken or label[1].casefold() not in self.names:
                self.stopped = True
                return
            text = text[label.end():]
        await self._emit(text)

    async def _emit(self, text: str) -> None:
        if not self.spoken:
            text = text.lstrip()
        if text:
            await self.out.write(text)
            self.spoken = True

    async def flush(self) -> None:
        if self.pending:
            await self._release_start()


# ---------------------------------------------------------------- pipeline methods

async def _moderate(request: list[dict[str, Any]], *, learner_led: bool = False) -> dict[str, Any]:
    try:
        client = get_llm()
        limit = sonnet_token_limit(client, 150, 1200, fast=True) if learner_led else 150
        text = await client.complete(
            request, fast=True, temperature=0.2, max_tokens=limit, json_mode=learner_led,
        )
        return extract_json(text)
    except Exception as exc:
        log.warning("moderator failed, rotating: %r", exc)
        return {}


def _addressee(session: Session, text: str) -> str | None:
    """Only force an unambiguous vocative. Leave ordinary mentions to the moderator."""
    mentioned = set()
    addressed = None
    for person in session.participants:
        names = [person.name] + (["튜터", "선생님"] if person.role == "tutor" else [])
        for name in names:
            address = re.escape(name)
            # Another named person may be the addressee of a later clause. Leave that
            # distinction to the moderator, including names with attached Korean particles.
            if not re.search(rf"(?<!\w){address}(?![a-z0-9_])", text, re.IGNORECASE):
                continue
            mentioned.add(person.id)
            if len(mentioned) > 1:
                return None
            vocative = (
                rf"^@{address}\b"                                # @Maya
                rf"|^(?:hey\s+)?{address}\s*[,，:]"             # Maya, ...
                rf"|^{address}\s*(?:님|씨|아|야)(?:\s|[,，:!?]|$)"  # 민준아 ...
                rf"|[,，]\s*{address}[?!？]?$"                   # ..., Maya?
            )
            if re.search(vocative, text.strip(), re.IGNORECASE):
                addressed = person.id
    return addressed


async def _learner_led_speaker(session: Session, transcript: list[Message]) -> SpeakerDecision:
    last = transcript[-1]
    question = not last.meta.get("invite") and ends_with_question(last.text)
    explicit = _addressee(session, last.text)
    responding = {"respondTo": last.turn_number} if question or last.role == "user" else {}
    if question and explicit and explicit != last.speaker_id:
        return SpeakerDecision(agent_id=explicit, directive="reply" if explicit == "tutor" else None, meta=responding)
    if len(transcript) >= session.turn_limit - 1 and not question:
        return SpeakerDecision(agent_id="tutor", directive="close", meta={"closing": True})
    if len(transcript) == 1 and last.role == "peer" and len(session.peers) > 1:
        return SpeakerDecision(agent_id=rotate(session, last.speaker_id), meta=responding)

    invited = any(m.meta.get("invite") for m in transcript)
    allowed = ["peer"]
    if last.role != "tutor":
        allowed.append("tutor")
    if last.role == "peer" and not (question or invited):
        allowed.append("invite")
    if not question and (invited or any(m.role == "user" for m in transcript)):
        allowed.append("close")
    eligible = [p for p in session.peers if p.id != last.speaker_id] or session.peers
    room = f"Discussion: {session.focus or session.topic}"
    choices = ", ".join(f"{p.id} ({p.name})" for p in eligible)
    tail = f"Available actions: {', '.join(allowed)}. Eligible student IDs: {choices}."
    request = build_messages(room, DISCUSSION_MODERATOR, transcript, session.language, tail)
    data = await _moderate(request, learner_led=True)
    action = data.get("action")
    if action == "close" and "close" in allowed:
        return SpeakerDecision(agent_id="tutor", directive="close", meta={"closing": True})
    if last.role == "user" and explicit:
        return SpeakerDecision(agent_id=explicit, directive="reply" if explicit == "tutor" else None, meta=responding)
    if action in ("invite", "close") and "invite" in allowed:
        return SpeakerDecision(agent_id="tutor", directive="invite", invite_user=True, meta={"invite": True})
    if action == "tutor" and "tutor" in allowed:
        return SpeakerDecision(agent_id="tutor", directive="reply", meta=responding)
    if action == "close" and question and last.role == "user":
        return SpeakerDecision(agent_id="tutor", directive="reply", meta=responding)
    choice = data.get("speaker")
    speaker = next((p.id for p in eligible if p.id == choice), None)
    if speaker is None and isinstance(choice, str):
        named = [p.id for p in session.peers if p.name.casefold() == choice.strip().casefold()]
        if len(named) == 1 and any(p.id == named[0] for p in eligible):
            speaker = named[0]
    if speaker is None:
        speaker = rotate(session, last.speaker_id)
    return SpeakerDecision(agent_id=speaker, meta=responding)


def _opening_view(session: Session, peer_id: str) -> str:
    """A new room's spoken starting view applies only before anyone takes the floor."""
    if session.transcript or session.scratch.get("csl_init", {}).get("opening_language") != session.language:
        return ""
    state = session.state_of(peer_id)
    return setup.spoken_view(state.explanation) if state else ""


async def select_speaker(session: Session, *, learner_led: bool = False) -> SpeakerDecision:
    transcript = session.transcript
    if not transcript:
        if learner_led:
            for peer in session.peers:
                if _opening_view(session, peer.id):
                    return SpeakerDecision(agent_id=peer.id, directive="open")
        return SpeakerDecision(agent_id="tutor", directive="open")
    last = transcript[-1]
    if last.role == "tutor" and last.meta.get("closing"):
        # The tutor closed the discussion and the learner did not add anything: end it.
        return SpeakerDecision(end=True)
    if learner_led:
        return await _learner_led_speaker(session, transcript)
    if last.role == "user":
        # A peer reacts to the learner first, then the tutor responds.
        return SpeakerDecision(agent_id=rotate(session, None), directive="react")
    if len(transcript) >= 2 and transcript[-2].role == "user" and last.role == "peer":
        return SpeakerDecision(agent_id="tutor", directive="feedback" if transcript[-2].invited else "answer")

    turn = len(transcript)
    if turn >= session.turn_limit - 1:
        # One message left before the server stops the session: let the tutor close it properly.
        return SpeakerDecision(agent_id="tutor", directive="close", meta={"closing": True})

    tutor_allowed = _peers_since_tutor(transcript) >= PEERS_BETWEEN_TUTOR
    can_invite = tutor_allowed and turn >= INVITE_MIN_TURN and turn - last_invite(session) >= INVITE_GAP
    data = await _moderate(moderator_request(session, can_invite, tutor_allowed))

    if _flag(data.get("wrap_up")) and turn >= WRAP_UP_MIN_TURN and last.role != "tutor":
        return SpeakerDecision(agent_id="tutor", directive="close", meta={"closing": True})

    speaker = data.get("speaker")
    agent = session.participant(speaker or "")
    if agent is None or agent.role != "peer" or speaker == last.speaker_id:
        speaker = rotate(session, last.speaker_id)

    invite = _flag(data.get("invite_user")) and can_invite
    reason = data.get("tutor") if tutor_allowed else None
    directive: Optional[str] = None
    meta: dict[str, Any] = {}
    if invite:
        speaker, directive, meta = "tutor", "invite", {"invite": True}
    elif reason in INTERVENTIONS:
        speaker, directive = "tutor", INTERVENTIONS[reason]
        meta["intervention"] = reason  # visible in the event log: why the tutor stepped in

    target = _by_turn(session, data.get("respond_to"))
    if (
        target is not None
        and target.speaker_id != speaker
        and directive in (None, "invite")
        and not _already_taken_up(transcript, target.turn_number)
    ):
        meta["respondTo"] = target.turn_number
    return SpeakerDecision(agent_id=speaker, invite_user=invite, directive=directive, meta=meta)


def _peers_since_tutor(transcript: list[Message]) -> int:
    """Peer messages since the tutor last spoke (all of them if the tutor never did)."""
    count = 0
    for m in reversed(transcript):
        if m.role == "tutor":
            return count
        count += m.role == "peer"
    return count


def _already_taken_up(transcript: list[Message], turn: Optional[int]) -> bool:
    """True when a later message was already pointed at this question.

    Without this the moderator sends every student in turn to the same tutor question and they
    give near-identical answers (live session, 2026-11-18: T10-T12 all answered T9).
    """
    return any((m.meta or {}).get("respondTo") == turn for m in transcript)


async def speak(
    session: Session, decision: SpeakerDecision, out: TextSink, *, shorten: bool = False, learner_led: bool = False
) -> None:
    agent = session.participant(decision.agent_id or "")
    if agent is None:
        raise ValueError(f"unknown speaker {decision.agent_id!r}")
    peer_context = None
    if agent.role == "peer" and not learner_led:
        peer_context = await knowledge.prepare_peer_context(
            session, agent.id, respond_to=decision.meta.get("respondTo")
        )
    request = speak_request(session, decision, peer_context=peer_context, shorten=shorten, learner_led=learner_led)
    names = [agent.name, agent.id]
    if not learner_led:
        peer_sink = PeerSpeechSink(session, agent.id, out) if agent.role == "peer" else None
        sink = _PrefixStripper(peer_sink or out, names)
        await _stream_speech(request, sink)
        await sink.flush()
        if peer_sink:
            await peer_sink.flush(attempt=1, allow_fallback=True)
        return

    labels = [label for p in session.participants for label in (p.name, p.id)]
    labels.extend([USER_LABEL[session.language], "You", "user"])
    opening = _opening_view(session, agent.id) if decision.directive == "open" and agent.role == "peer" else ""
    for attempt in (1, 2):
        peer_sink = PeerSpeechSink(session, agent.id, out) if agent.role == "peer" else None
        turn = _SingleSpeakerSink(peer_sink or out, names, labels)
        if attempt == 1 and opening:
            await turn.write(opening)
        else:
            await _stream_speech(request, turn, learner_led=True, tutor=agent.role == "tutor")
        await turn.flush()
        delivered = turn.spoken
        if peer_sink:
            await peer_sink.flush(attempt=attempt, allow_fallback=False)
            delivered = peer_sink.spoken
        if delivered:
            return
        if attempt == 1:
            # Retry only when no speech reached the learner. Keep the original exchange and state.
            instruction = f"Try again. Give only {agent.name}'s own next words."
            if peer_sink and peer_sink.suppressed:
                instruction += " Omit unsupported personal or group history."
            repair = {"type": "text", "text": instruction}
            request = [*request[:-1], {**request[-1], "content": [*request[-1]["content"], repair]}]

    if session.language == "ko":
        raise PipelineError("답변을 생성하지 못했어요. 계속하기를 눌러 다시 시도해 주세요.")
    raise PipelineError("The speaker could not produce a reply. Resume to try this turn again.")


# Reply budget of a learner-led tutor turn: a one-paragraph answer in Korean (about 0.9 characters per
# token) was measured at up to 529 tokens, and at 400 it was cut mid-sentence in front of the learner.
LEARNER_LED_TUTOR_MAX_TOKENS = 700


async def _stream_speech(
    request: list[dict[str, Any]], out: TextSink, *, learner_led: bool = False, tutor: bool = False,
) -> None:
    client = get_llm()
    base = LEARNER_LED_TUTOR_MAX_TOKENS if learner_led and tutor else 400
    limit = sonnet_token_limit(client, base, 1200) if learner_led else base
    async for chunk in client.stream(request, temperature=0.8, max_tokens=limit):
        await out.write(chunk)


__all__ = ["select_speaker", "speak", "moderator_request", "speak_request", "rotate", "USER_LABEL"]
