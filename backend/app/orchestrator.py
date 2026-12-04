"""Runs sessions: one asyncio task per session drives the phases
init -> building -> ready -> discussion -> ended and talks to the pipeline.

How a discussion turn works
---------------------------
1. `select_speaker` and `speak` start right away, while the learner is still
   reading the previous message. The text is buffered.
2. The turn becomes visible when the *gate* opens: the reading gap has passed
   (auto pace), or the learner pressed "next" (control.step). From then on the
   text is streamed live.
3. When the utterance is complete the message is committed, `update_states`
   runs, and the next turn starts.

A learner message at any time throws the unfinished turn away (turn.cancelled
if it was already visible), is committed, and the agents respond to it.
Pausing never cuts a visible message short; it only keeps the gate closed.

Usage log
---------
`SessionRunner.track` appends to the usage log of the user study
(docs/USAGE_LOG.md). It only records what happens; nothing in the session
depends on it, and it never raises.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Optional

from pydantic import ValidationError

from .config import Settings
from .pipeline import SESSION_PIPELINES, make_pipeline
from .pipeline.base import Classroom, Pipeline, PipelineError, SpeakerDecision
from .protocol import (
    ActiveTurn,
    Belief,
    Channel,
    ClassroomReady,
    ErrorEvent,
    KnowledgeState,
    Language,
    LogEvent,
    Message,
    MessageCompleted,
    MessageDelta,
    PaceChanged,
    PhaseChanged,
    Phase,
    Role,
    StateChange,
    StateUpdated,
    StateVersion,
    Status,
    StatusChanged,
    TurnCancelled,
    TypingChanged,
    UserInvited,
    UserMessage,
    Wire,
)
from .session import Session, current_session, new_id
from .store import Store

log = logging.getLogger("csl.orchestrator")

GUIDE_NAME = {"ko": "가이드", "en": "Guide"}
USER_NAME = {"ko": "나", "en": "You"}
INTERRUPTING = {"user.message", "session.end"}
# A browser usage event whose payload is larger than this (as JSON) is stored without it.
MAX_USAGE_PAYLOAD_CHARS = 16_000


class Connection:
    """Outbound queue of one WebSocket. `push` never blocks the orchestrator."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[Optional[dict[str, Any]]] = asyncio.Queue(maxsize=2000)
        # WebSocket close code, when the client went away (usage log only).
        self.close_code: Optional[int] = None

    def push(self, envelope: dict[str, Any]) -> bool:
        try:
            self.queue.put_nowait(envelope)
            return True
        except asyncio.QueueFull:
            return False

    def close(self) -> None:
        while True:
            try:
                self.queue.put_nowait(None)
                return
            except asyncio.QueueFull:
                self.queue.get_nowait()


def diff_states(before: KnowledgeState, after: KnowledgeState) -> list[StateChange]:
    changes: list[StateChange] = []
    old = {b.id: b for b in before.beliefs}
    new = {b.id: b for b in after.beliefs}
    for bid, b in new.items():
        if bid not in old:
            changes.append(StateChange(field="beliefs", kind="added", after=b.text, belief_id=bid))
        elif old[bid].text != b.text or old[bid].accuracy != b.accuracy:
            changes.append(
                StateChange(field="beliefs", kind="modified", before=old[bid].text, after=b.text, belief_id=bid)
            )
    for bid, b in old.items():
        if bid not in new:
            changes.append(StateChange(field="beliefs", kind="removed", before=b.text, belief_id=bid))
    if before.explanation != after.explanation or before.explanation_accuracy != after.explanation_accuracy:
        changes.append(
            StateChange(
                field="explanation",
                kind="modified" if before.explanation else "added",
                before=before.explanation or None,
                after=after.explanation or None,
            )
        )
    for q in after.open_questions:
        if q not in before.open_questions:
            changes.append(StateChange(field="openQuestions", kind="added", after=q))
    for q in before.open_questions:
        if q not in after.open_questions:
            changes.append(StateChange(field="openQuestions", kind="removed", before=q))
    return changes


def _normalize_state(state: KnowledgeState) -> KnowledgeState:
    """Give every belief a unique, non-empty id."""
    seen: set[str] = set()
    beliefs: list[Belief] = []
    for i, b in enumerate(state.beliefs):
        bid = b.id if b.id and b.id not in seen else f"b{i + 1}-{new_id()[:6]}"
        seen.add(bid)
        beliefs.append(b if bid == b.id else b.model_copy(update={"id": bid}))
    return state.model_copy(update={"beliefs": beliefs})


class _TurnSink:
    """Collects an utterance. Buffers until opened, then streams deltas."""

    def __init__(self, runner: "SessionRunner", turn: ActiveTurn):
        self.runner = runner
        self.turn = turn
        self.text = ""
        self.opened = False
        # Usage log: when the first text arrived and when the turn became visible.
        self.first_text_at: Optional[float] = None
        self.opened_at: Optional[float] = None

    async def write(self, text: str) -> None:
        if not text:
            return
        if self.first_text_at is None:
            self.first_text_at = time.time()
        self.text += text
        if self.opened:
            self.turn.text = self.text
            self.runner.emit("message.delta", MessageDelta(turn_id=self.turn.turn_id, text=text), persist=False)

    def open(self) -> None:
        if self.opened:
            return
        self.opened = True
        self.opened_at = time.time()
        self.runner.session.active_turn = self.turn
        self.runner.emit("turn.started", self.turn)
        if self.text:
            self.turn.text = self.text
            self.runner.emit(
                "message.delta", MessageDelta(turn_id=self.turn.turn_id, text=self.text), persist=False
            )


class SessionRunner:
    def __init__(self, session: Session, pipeline: Pipeline, store: Store, settings: Settings):
        self.session = session
        self.pipeline = pipeline
        self.store = store
        self.settings = settings
        self.inbox: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self.connections: set[Connection] = set()
        self.last_activity = time.time()
        self.task: Optional[asyncio.Task] = None
        # gate: reading gap of `_gate_base` seconds (at speed 1) counted from `_gate_from`
        self._wake = asyncio.Event()
        self._gate_from = 0.0
        self._gate_base = 0.0
        self._step_credit = False
        self._committing = False
        self._error_hold = False
        self._auto_paused = False
        self._typing_connections: set[Connection] = set()
        # Set when the admin deletes the session: from then on nothing of it is written to the store
        # (a closing WebSocket or a cancelled turn must not re-create the rows just removed).
        self.deleted = False
        session.log = lambda type_, data: self.emit(type_, data, broadcast=False)
        # Usage log (docs/USAGE_LOG.md). The learner's nickname, set by the registry.
        self.nickname: Optional[str] = None
        self._left_task: Optional[asyncio.Task] = None
        self._left_at: Optional[float] = None  # when the logged "left" disconnect happened
        self._gate_opened_at: Optional[float] = None  # wall time the last gate opened
        # Usage log only, never read by the gate itself: the wall time since which the gate has stood open, for
        # turn_generation.gate_open_at (see _note_gate_change). None: it opens when the reading gap runs out.
        self._gate_open_since: Optional[float] = None
        self._step_credit_at: Optional[float] = None
        self._invited_at: Optional[float] = None
        self._paused_at: Optional[float] = None
        self._hold_since: Optional[float] = None  # when the logged typing hold began (_sync_hold_log)
        self._abort_cause: Optional[str] = None  # why the running agent turn is being cancelled (_abort_turn)
        self._stopped = False

    # ------------------------------------------------------------------ lifecycle / io

    def start(self) -> None:
        self.task = asyncio.create_task(self._run(), name=f"session-{self.session.id}")

    async def stop(self) -> None:
        self._stopped = True
        if self._left_task and not self._left_task.done():
            self._left_task.cancel()
            await asyncio.gather(self._left_task, return_exceptions=True)
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass
        for conn in list(self.connections):
            conn.close()
        self.connections.clear()
        self.session.active_turn = None
        self._save()

    def emit(self, type_: str, data: Wire | dict[str, Any], *, persist: bool = True, broadcast: bool = True) -> None:
        s = self.session
        payload = data.wire() if isinstance(data, Wire) else data
        ts = time.time()
        seq: Optional[int] = None
        if persist and not self.deleted:
            s.seq += 1
            seq = s.seq
            self.store.log_event(s.id, seq, ts, type_, payload)
        if broadcast:
            envelope = {"type": type_, "seq": seq, "ts": ts, "data": payload}
            for conn in list(self.connections):
                if not conn.push(envelope):
                    self.connections.discard(conn)
                    conn.close()

    def attach(self, conn: Connection) -> None:
        """Register a WebSocket. It first receives the full snapshot, then live events."""
        conn.push({"type": "session.snapshot", "seq": None, "ts": time.time(), "data": self.session.snapshot().wire()})
        self.connections.add(conn)
        self.last_activity = time.time()
        self.emit("client.connected", {"connections": len(self.connections)}, broadcast=False)
        if self._auto_paused:
            self.inbox.put_nowait(("_auto_resume", None))
        if self._left_task is not None:
            self._left_task.cancel()  # back within the grace period: not "left"
            self._left_task = None
        if self._left_at is not None:
            self.track("session_resumed", {"away_s": round(time.time() - self._left_at, 3), "phase": self.session.phase})
            self._left_at = None

    def detach(self, conn: Connection) -> None:
        self.connections.discard(conn)
        if self.deleted:
            return
        self.last_activity = time.time()
        self.emit("client.disconnected", {"connections": len(self.connections)}, broadcast=False)
        if not self.connections:
            # Nobody is watching: stop spending tokens.
            self.inbox.put_nowait(("_auto_pause", None))
            if (
                not self._stopped
                and self.session.phase != "ended"
                and self._left_task is None
                and self._left_at is None
            ):
                self._left_task = asyncio.create_task(
                    self._log_left(time.time(), self.session.turn_count, conn.close_code),
                    name=f"session-left-{self.session.id}",
                )
        if conn in self._typing_connections:
            self.inbox.put_nowait(("typing.changed", (conn, TypingChanged(active=False), "disconnect")))

    # ------------------------------------------------------------------ usage log

    def track(
        self,
        event_type: str,
        payload: Optional[dict[str, Any]] = None,
        *,
        client_ts: Optional[float] = None,
        turn_index: Optional[int] = None,
    ) -> None:
        """Append one event to the usage log (docs/USAGE_LOG.md). Never raises."""
        if self.deleted:
            return
        try:
            s = self.session
            self.store.log_usage(
                s.id, self.nickname, event_type, payload or {}, client_ts, time.time(),
                s.turn_count if turn_index is None else turn_index,
            )
        except Exception as exc:  # logging must never disturb the session
            log.warning("session %s: usage event %s not logged: %r", self.session.id, event_type, exc)

    def track_client(self, data: Any) -> None:
        """A `log.event` from the browser. Invalid ones are dropped without telling the client."""
        try:
            event = LogEvent.model_validate(data if isinstance(data, dict) else {})
        except ValidationError as exc:
            log.info("session %s: usage event dropped: %s", self.session.id, exc.errors()[:1])
            return
        payload = event.payload
        try:
            if len(json.dumps(payload, ensure_ascii=False, default=str)) > MAX_USAGE_PAYLOAD_CHARS:
                payload = {"truncated": True}
        except Exception:
            payload = {"unserializable": True}
        self.track(event.event_type, payload, client_ts=event.client_ts, turn_index=event.turn_index)

    async def _log_left(self, disconnected_at: float, turn_index: int, close_code: Optional[int]) -> None:
        await asyncio.sleep(self.settings.usage_left_grace_seconds)
        self._left_task = None
        if self.connections or self.session.phase == "ended":
            return
        self._left_at = disconnected_at
        self.track(
            "session_end",
            {
                "reason": "left",
                "end_reason": None,
                "phase": self.session.phase,
                "disconnected_at": disconnected_at,
                "close_code": close_code,
            },
            turn_index=turn_index,
        )

    def submit(self, type_: str, data: Wire, conn: Optional[Connection] = None) -> None:
        """Queue a validated client command."""
        self.last_activity = time.time()
        if isinstance(data, TypingChanged):
            self.inbox.put_nowait((type_, (conn, data, None)))
            return
        self.emit(f"client.{type_}", data, broadcast=False)
        self.inbox.put_nowait((type_, data))
        if conn is not None and isinstance(data, UserMessage) and data.text.strip():
            self.inbox.put_nowait(("typing.changed", (conn, TypingChanged(active=False), "message")))

    def _save(self) -> None:
        if self.deleted:
            return
        s = self.session
        self.store.save_session(s.id, s.topic, s.created_at, s.dump(), s.user_id)

    # ------------------------------------------------------------------ state helpers

    def _set_phase(self, phase: Phase, reason: Optional[str] = None) -> None:
        s = self.session
        before = s.phase
        s.phase = phase
        if phase == "discussion":
            s.status = "running"
            self._open_gate_now()
        if phase == "ended":
            if s.invited_turn_id:
                self._track_invite_skipped("end")  # usage log: the discussion ended while the tutor waited
            s.active_turn = None
            s.invited_turn_id = None
        self.emit(
            "phase.changed",
            PhaseChanged(
                phase=phase, reason=reason, language=s.language, turn_limit=s.turn_limit, reopens=s.reopens
            ),
        )
        if phase == "discussion":
            self.emit("status.changed", StatusChanged(status=s.status))
        self._save()
        self.track(
            "phase_changed",
            {"from": before, "to": phase, "reason": reason, "speed": s.pace.speed, "auto": s.pace.auto},
        )
        if phase == "ended":
            self.track(
                "session_end",
                {
                    "reason": "completed" if reason in ("completed", "turn_limit") else "user_ended",
                    "end_reason": reason,
                    "phase": before,
                },
            )
        self._sync_hold_log("ended")

    def _set_status(self, status: Status, cause: Optional[str] = None) -> None:
        """`cause` is for the usage log only (why the discussion paused or went on)."""
        s = self.session
        if s.status == status:
            return
        before = s.status
        s.status = status
        self.emit("status.changed", StatusChanged(status=status))
        self._wake.set()
        self._save()
        self._note_gate_change(before, s.pace.auto, s.pace.speed)
        now = time.time()
        if status == "paused":
            self._paused_at = now
            self.track("paused", {"cause": cause, "from": before})
        elif before == "paused":
            paused_s = round(now - self._paused_at, 3) if self._paused_at is not None else None
            self._paused_at = None
            self.track("resumed", {"cause": cause, "to": status, "paused_s": paused_s})

    def _gate_deadline(self, status: Status, auto: bool, speed: float, held: bool = False) -> Optional[float]:
        """Loop time from which the gate stands open with this status and pace; None while it cannot open
        (also while the learner is typing: no agent turn starts during a typing hold)."""
        if status != "running" or not auto or held:
            return None
        return self._gate_from + self._gate_base / max(speed, 0.01)

    def _note_gate_change(self, status: Status, auto: bool, speed: float, held: Optional[bool] = None) -> None:
        """Usage log only. The status or pace just changed from (status, auto, speed): keep `_gate_open_since`
        as the time since which the gate has stood open, so that gate_open_at is neither before a change that
        let the gate open (a resume, auto-advance switched on, a faster speed) nor moved by a change while it
        already stood open. Matters when the change lands before the next turn reaches _wait_gate. `held`: whether
        a typing hold was on before the change (default: as it is now)."""
        try:
            if self._step_credit:
                return  # a pending "next" opens the gate whatever the status or pace
            s = self.session
            now_loop = asyncio.get_running_loop().time()
            held_now = bool(self._typing_connections)
            before = self._gate_deadline(status, auto, speed, held_now if held is None else held)
            after = self._gate_deadline(s.status, s.pace.auto, s.pace.speed, held_now)
            was_open = before is not None and before <= now_loop
            is_open = after is not None and after <= now_loop
            if not is_open:
                self._gate_open_since = None
            elif not was_open:
                self._gate_open_since = time.time()  # this change let it open
            elif self._gate_open_since is None and self._gate_from and before is not None:
                self._gate_open_since = time.time() - (now_loop - before)  # open since the gap ran out
        except Exception as exc:  # logging must never disturb the session
            log.warning("session %s: gate time not noted: %r", self.session.id, exc)

    def _open_gate_now(self) -> None:
        """Let the next turn appear without a reading gap."""
        self._gate_from = asyncio.get_running_loop().time()
        self._gate_base = 0.0
        self._gate_open_since = None
        if not self.session.pace.auto:
            self._step_credit = True
            self._step_credit_at = time.time()
        self._wake.set()

    def _error(self, code: str, message: str, *, recoverable: bool = True) -> None:
        self.emit("error", ErrorEvent(code=code, message=message, recoverable=recoverable))
        self.track("error", {"code": code, "message": message, "recoverable": recoverable, "source": "session"})

    def _report_failure(self, exc: BaseException, what: str) -> None:
        log.error("session %s: %s failed: %r", self.session.id, what, exc, exc_info=exc)
        self.session.log("server.error", {"what": what, "detail": repr(exc)})
        code = "timeout" if isinstance(exc, TimeoutError) else "pipeline_error"
        if isinstance(exc, PipelineError) or self.settings.debug:
            detail = str(exc) or type(exc).__name__
        else:
            detail = "The agents could not respond."
        self._error(code, f"{what}: {detail}")

    def _commit_message(
        self,
        *,
        message_id: str,
        channel: Channel,
        role: Role,
        speaker_id: str,
        speaker_name: str,
        text: str,
        peer_index: Optional[int] = None,
        invited: bool = False,
        client_message_id: Optional[str] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> Message:
        s = self.session
        message = Message(
            id=message_id,
            channel=channel,
            role=role,
            speaker_id=speaker_id,
            speaker_name=speaker_name,
            peer_index=peer_index,
            text=text,
            turn_number=s.turn_count + 1 if channel == "discussion" else None,
            invited=invited,
            client_message_id=client_message_id,
            meta=meta or {},
            created_at=time.time(),
        )
        s.messages.append(message)
        if s.active_turn and s.active_turn.turn_id == message_id:
            s.active_turn = None
        self.emit("message.completed", MessageCompleted(message=message))
        if channel == "discussion":
            self.track(
                "turn_displayed",
                {
                    "message_id": message.id,
                    "turn_number": message.turn_number,
                    "speaker_id": speaker_id,
                    "speaker_name": speaker_name,
                    "role": role,
                    "chars": len(text),
                },
                turn_index=message.turn_number,
            )
        return message

    def _discard(self, sink: Optional[_TurnSink], reason: str) -> None:
        s = self.session
        if sink and sink.opened and s.active_turn and s.active_turn.turn_id == sink.turn.turn_id:
            s.active_turn = None
            self.emit("turn.cancelled", TurnCancelled(turn_id=sink.turn.turn_id, reason=reason))  # type: ignore[arg-type]

    async def _apply_state_updates(self, message: Message) -> None:
        s = self.session
        try:
            async with asyncio.timeout(self.settings.turn_timeout_seconds):
                updates = await self.pipeline.update_states(s, message)
        except Exception as exc:  # state tracking must never stall the discussion
            log.error("session %s: update_states failed: %r", s.id, exc, exc_info=exc)
            s.log("server.error", {"what": "update_states", "detail": repr(exc)})
            return
        for update in updates or []:
            versions = s.states.get(update.agent_id)
            if not versions:
                continue
            prev = versions[-1]
            state = _normalize_state(update.state)
            if state == prev.state:
                continue
            changes = update.changes if update.changes is not None else diff_states(prev.state, state)
            version = StateVersion(
                agent_id=update.agent_id,
                version=prev.version + 1,
                turn_id=message.id,
                turn_number=message.turn_number,
                state=state,
                changes=changes,
                created_at=time.time(),
            )
            versions.append(version)
            self.emit("state.updated", StateUpdated(update=version))

    async def _handle_common(self, ctype: str, data: Any) -> None:
        s = self.session
        if ctype == "control.set_pace":
            before = s.pace
            pace = s.pace.model_copy()
            if data.auto is not None:
                pace.auto = data.auto
            if data.speed is not None:
                pace.speed = data.speed
            s.pace = pace
            self.emit("pace.changed", PaceChanged(pace=pace))
            self._wake.set()
            self._save()
            self._note_gate_change(s.status, before.auto, before.speed)
            if pace.speed != before.speed:
                self.track("speed_changed", {"from": before.speed, "to": pace.speed, "auto": pace.auto})
            if pace.auto != before.auto:
                self.track("auto_advance_changed", {"from": before.auto, "to": pace.auto, "speed": pace.speed})
        elif ctype == "session.end":
            if s.phase != "ended":
                self._set_phase("ended", "user")
        elif ctype == "session.reopen":
            # Only a discussion can be reopened: not a session ended (from /dev) before its classroom existed.
            if s.phase == "ended" and s.participants:
                self._reopen()
        elif ctype == "typing.changed":
            self._on_typing(data)  # outside the discussion too: a draft emptied after the end must not hold a reopen
        elif ctype in ("ui.event", "_auto_pause", "_auto_resume"):
            pass  # ui.event is only logged (in submit)
        else:
            self._error("invalid_command", f"'{ctype}' is not valid in phase '{s.phase}'.")

    def _reopen(self) -> None:
        """Open an ended discussion again. It goes on where it stopped, with room for up to MAX_TURNS more
        messages (the limit becomes the current length + MAX_TURNS, never lower). If the agents had ended it
        themselves, they would end it again at once: _agent_turn then holds it (status awaiting_message) until
        the learner writes."""
        s = self.session
        previous_limit = s.turn_limit
        s.reopens += 1
        s.reopened_at_turn = s.turn_count
        s.turn_limit = max(s.turn_limit, s.turn_count + self.settings.max_turns)
        self._error_hold = False
        self._auto_paused = False
        self._step_credit = False
        self._step_credit_at = None
        self.track(
            "session_reopened",
            {"reopens": s.reopens, "turn_limit": s.turn_limit, "previous_turn_limit": previous_limit},
        )
        if s.status == "paused":
            # _set_phase sets the status to running without _set_status: log the end of the pause here.
            paused_s = round(time.time() - self._paused_at, 3) if self._paused_at is not None else None
            self._paused_at = None
            self.track("resumed", {"cause": "reopen", "to": "running", "paused_s": paused_s})
        self._set_phase("discussion", "reopened")

    # ------------------------------------------------------------------ main loop

    async def _run(self) -> None:
        current_session.set(self.session)
        s = self.session
        try:
            while True:
                if s.phase == "init":
                    await self._phase_init()
                elif s.phase == "building":
                    await self._phase_building()
                elif s.phase == "ready":
                    await self._phase_ready()
                elif s.phase == "discussion":
                    await self._phase_discussion()
                else:
                    await self._handle_common(*(await self.inbox.get()))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - a bug in the orchestrator itself
            log.exception("session %s crashed", s.id)
            s.log("server.error", {"what": "orchestrator", "detail": repr(exc)})
            self._error("internal_error", "The session stopped because of a server error.", recoverable=False)

    # ------------------------------------------------------------------ init chat

    async def _phase_init(self) -> None:
        s = self.session
        failed = False
        while s.phase == "init":
            transcript = s.init_transcript
            if not failed and (not transcript or transcript[-1].role == "user"):
                done = await self._init_agent_turn()
                if done is None:
                    failed = True
                elif done:
                    self._set_phase("building")
                continue
            ctype, data = await self.inbox.get()
            if ctype == "init.reply":
                failed = False
                text = data.text.strip()[: self.settings.max_user_message_chars]
                if text:
                    self._commit_message(
                        message_id=new_id(), channel="init", role="user", speaker_id="user",
                        speaker_name=USER_NAME[s.language], text=text,
                    )
                    self._save()
            elif ctype == "control.resume" and failed:
                failed = False
            elif ctype == "init.finish":
                self._set_phase("building")
            else:
                await self._handle_common(ctype, data)

    async def _init_agent_turn(self) -> Optional[bool]:
        """Returns InitResult.done, or None if the pipeline failed."""
        s = self.session
        turn = ActiveTurn(
            turn_id=new_id(), channel="init", role="system", speaker_id="guide", speaker_name=GUIDE_NAME[s.language]
        )
        sink = _TurnSink(self, turn)
        sink.open()
        try:
            async with asyncio.timeout(self.settings.turn_timeout_seconds):
                result = await self.pipeline.init_turn(s, sink)
            text = sink.text.strip()
            if not text:
                raise PipelineError("init_turn wrote no text")
        except asyncio.CancelledError:
            self._discard(sink, "interrupted")
            raise
        except Exception as exc:
            self._discard(sink, "error")
            self._report_failure(exc, "init_turn")
            return None
        self._commit_message(
            message_id=turn.turn_id, channel="init", role="system", speaker_id="guide",
            speaker_name=turn.speaker_name, text=text,
        )
        self._save()
        if getattr(result, "topic_rejected", False):
            replies = [m for m in s.init_transcript if m.role == "user"]
            self.track(
                "topic_rejected",
                {
                    "input": replies[-1].text if replies else s.topic,
                    "guide_message": text,
                    "reply_count": len(replies),
                },
            )
        return bool(result.done)

    # ------------------------------------------------------------------ classroom

    async def _phase_building(self) -> None:
        s = self.session
        try:
            async with asyncio.timeout(self.settings.turn_timeout_seconds):
                classroom = await self.pipeline.build_classroom(s)
            self._install_classroom(classroom)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._report_failure(exc, "build_classroom")
            while s.phase == "building":
                ctype, data = await self.inbox.get()
                if ctype in ("control.resume", "init.finish"):
                    return  # the main loop calls _phase_building again
                await self._handle_common(ctype, data)
            return
        self._set_phase("ready")

    def _install_classroom(self, classroom: Classroom) -> None:
        s = self.session
        participants = []
        ids: set[str] = set()
        peer_index = 0
        for p in classroom.participants:
            if not p.id or p.id in ids or p.id in ("user", "guide"):
                raise PipelineError(f"participant ids must be unique and not reserved: {p.id!r}")
            ids.add(p.id)
            if p.role == "peer":
                p = p.model_copy(update={"peer_index": peer_index})
                peer_index += 1
            participants.append(p)
        if peer_index == 0:
            raise PipelineError("build_classroom returned no peers")
        now = time.time()
        states = {
            p.id: [
                StateVersion(
                    agent_id=p.id,
                    version=0,
                    state=_normalize_state(classroom.states.get(p.id) or KnowledgeState()),
                    created_at=now,
                )
            ]
            for p in participants
            if p.role == "peer"
        }
        s.participants = participants
        s.focus = classroom.focus
        s.states = states
        self.emit(
            "classroom.ready",
            ClassroomReady(participants=participants, focus=s.focus, states={k: v[0] for k, v in states.items()}),
        )

    async def _phase_ready(self) -> None:
        s = self.session
        while s.phase == "ready":
            ctype, data = await self.inbox.get()
            if ctype == "discussion.start":
                if data.language is not None:
                    s.language = data.language
                self._set_phase("discussion")
            else:
                await self._handle_common(ctype, data)

    # ------------------------------------------------------------------ discussion

    async def _phase_discussion(self) -> None:
        s = self.session
        turn_task: Optional[asyncio.Task] = None
        get_task: Optional[asyncio.Task] = None
        try:
            while s.phase == "discussion":
                if s.turn_count >= s.turn_limit:
                    if turn_task is not None:
                        await self._abort_turn(turn_task, "turn_limit")
                        turn_task = None
                    self._set_phase("ended", "turn_limit")
                    break
                if (turn_task is None and not self._typing_connections
                        and s.status not in ("waiting_user", "awaiting_message") and not self._error_hold):
                    turn_task = asyncio.create_task(self._agent_turn())
                if get_task is None:
                    get_task = asyncio.create_task(self.inbox.get())
                waiting = {get_task} if turn_task is None else {get_task, turn_task}
                done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                if turn_task is not None and turn_task in done:
                    turn_task.result()  # _agent_turn reports its own failures
                    turn_task = None
                if get_task in done:
                    ctype, data = get_task.result()
                    get_task = None
                    if ctype in INTERRUPTING and turn_task is not None:
                        await self._abort_turn(turn_task, ctype)
                        turn_task = None
                    await self._handle_discussion_command(ctype, data)
                    # Cancel buffered generation while keeping a visible turn intact.
                    if (ctype == "typing.changed" and self._typing_connections
                            and turn_task is not None and s.active_turn is None and not self._committing):
                        await self._abort_turn(turn_task, "typing")
                        turn_task = None
        finally:
            for task in (turn_task, get_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(*(t for t in (turn_task, get_task) if t is not None), return_exceptions=True)

    async def _abort_turn(self, turn_task: asyncio.Task, cause: str) -> None:
        """`cause` is for the usage log only (turn_generation.cancelled_by)."""
        self._abort_cause = cause
        try:
            if not self._committing:
                turn_task.cancel()
            # If the message is being committed, let it finish: it is already part of the discussion.
            await asyncio.gather(turn_task, return_exceptions=True)
        finally:
            self._abort_cause = None

    async def _handle_discussion_command(self, ctype: str, data: Any) -> None:
        s = self.session
        if s.phase != "discussion":
            await self._handle_common(ctype, data)
        elif ctype == "user.message":
            await self._on_user_message(data)
        elif ctype == "typing.changed":
            self._on_typing(data)
        elif ctype == "control.pause":
            self._auto_paused = False
            self._set_status("paused" if s.status == "running" else s.status, data.cause or "user")
        elif ctype == "_auto_pause":
            # The last client left. Resume by itself when one comes back.
            if not self.connections and s.status == "running":
                self._auto_paused = True
                self._set_status("paused", "disconnect")
        elif ctype == "_auto_resume":
            if self._auto_paused and s.status == "paused":
                self._set_status("running", "reconnect")
            self._auto_paused = False
        elif ctype == "control.resume":
            if s.status == "awaiting_message":
                return  # nothing to resume: the discussion goes on with the learner's message
            if data.cause == "tutorial" and s.status != "paused":
                return  # the guide only undoes its own pause
            self._error_hold = False
            self._auto_paused = False
            if self._step_credit and self._step_credit_at is None:
                self._step_credit_at = time.time()  # usage log: a "next" left over from a failed attempt
            if s.status == "waiting_user":
                self._track_invite_skipped("skip")
                s.invited_turn_id = None
                self._open_gate_now()
            self._set_status("running", data.cause or "user")
            self._wake.set()
        elif ctype == "control.step":
            self._error_hold = False
            self.track("step_requested", {"status": s.status})
            if s.status == "awaiting_message":
                return  # the agents have nothing to add until the learner writes
            if s.status == "waiting_user":
                self._track_invite_skipped("next")
                s.invited_turn_id = None
                self._set_status("running" if s.pace.auto else "paused", "step")
            # Usage log: if the reading gap had already run out, the learner was waiting since then.
            self._note_gate_change(s.status, s.pace.auto, s.pace.speed)
            if not self._step_credit or self._step_credit_at is None:
                self._step_credit_at = time.time()  # usage log: a second press while waiting changes nothing
            self._step_credit = True
            self._wake.set()
        else:
            await self._handle_common(ctype, data)

    def _on_typing(self, data: Any) -> None:
        """The typing hold: while the learner is typing a message (in any connected tab), no agent turn starts
        (_phase_discussion). `via` is for the usage log: None from the browser, "message" when the learner's
        message released it (submit), "disconnect" when the socket closed (detach)."""
        s = self.session
        conn, typing, via = data
        held = bool(self._typing_connections)
        if typing.active and conn in self.connections:
            self._typing_connections.add(conn)
        elif conn in self._typing_connections:
            self._typing_connections.remove(conn)
            if (typing.immediate and not self._typing_connections
                    and s.phase == "discussion" and s.status == "running" and s.pace.auto):
                self._open_gate_now()
        if held == bool(self._typing_connections):
            return
        # Usage log: no gate can open during a hold, so the learner waits for the next message from its end, not
        # from when the reading gap ran out while they typed.
        if not held:
            self._gate_open_since = None
        elif self._gate_open_since is None:  # set: the learner's message released it, the wait counts from that
            self._note_gate_change(s.status, s.pace.auto, s.pace.speed, held=True)
            if self._step_credit and self._step_credit_at is not None:
                self._step_credit_at = time.time()  # "next" pressed while typing: no turn could start before now
        self._sync_hold_log(via or ("continue" if typing.immediate else "cleared"))

    def _sync_hold_log(self, via: str) -> None:
        """Usage log: typing_hold_started / typing_hold_ended. A hold counts while the discussion is on: one still
        on when the discussion ends is logged as ended (via "ended"), and as started again if it is still on
        when the discussion is reopened."""
        s = self.session
        holding = bool(self._typing_connections) and s.phase == "discussion"
        if holding and self._hold_since is None:
            self._hold_since = time.time()
            self.track("typing_hold_started", {"status": s.status, "auto": s.pace.auto, "speed": s.pace.speed})
        elif not holding and self._hold_since is not None:
            held_s = round(time.time() - self._hold_since, 3)
            self._hold_since = None
            self.track("typing_hold_ended", {"via": via, "held_s": held_s})

    def _track_invite_skipped(self, via: str) -> None:
        self.track(
            "tutor_invite_skipped",
            {"turn_id": self.session.invited_turn_id, "via": via, "response_s": self._since_invited()},
        )

    def restored_for_usage_log(self, stored_status: Optional[str]) -> None:
        """Usage log after a restore: what only lived in the old process's memory. Restoring a session that
        was running (the process stopped without the disconnect pause, e.g. a crash) pauses it silently, so
        the pause is logged here; an open invitation counts from its message."""
        s = self.session
        if s.phase != "discussion":
            return
        if stored_status == "running" and s.status == "paused":
            self._paused_at = time.time()
            self.track("paused", {"cause": "restore", "from": "running"})
        if s.invited_turn_id:
            invited = next((m for m in s.messages if m.id == s.invited_turn_id), None)
            if invited is not None:
                self._invited_at = invited.created_at

    def _since_invited(self) -> Optional[float]:
        return round(time.time() - self._invited_at, 3) if self._invited_at is not None else None

    async def _on_user_message(self, data: Any) -> None:
        s = self.session
        text = data.text.strip()[: self.settings.max_user_message_chars]
        if not text:
            return
        received_at = time.time()
        invited = s.status == "waiting_user"
        invited_turn_id = s.invited_turn_id
        previous = s.last_message
        s.invited_turn_id = None
        message = self._commit_message(
            message_id=new_id(), channel="discussion", role="user", speaker_id="user",
            speaker_name=USER_NAME[s.language], text=text, invited=invited,
            client_message_id=data.client_message_id,
        )
        self.track(
            "message_sent",
            {
                "message_id": message.id,
                "turn_number": message.turn_number,
                "text": data.text,
                "chars": len(text),
                "context": "invited" if invited else "free",
                "prev_speaker_id": previous.speaker_id if previous else None,
                "prev_speaker_name": previous.speaker_name if previous else None,
                "prev_role": previous.role if previous else None,
                "prev_turn_index": previous.turn_number if previous else None,
            },
            turn_index=(previous.turn_number or 0) if previous else 0,
        )
        if invited:
            self.track(
                "tutor_invite_accepted",
                {"turn_id": invited_turn_id, "response_s": self._since_invited(), "chars": len(text)},
            )
        self._set_status("running", "message")
        await self._apply_state_updates(message)
        self._error_hold = False
        self._step_credit = False
        self._open_gate_now()  # the agents answer right away
        # Usage log: the learner waits for the reply from the message on, while update_states still ran.
        self._gate_open_since = received_at
        self._save()

    def _gap_for(self, text: str) -> float:
        st = self.settings
        return min(st.pace_base_seconds + len(text) * st.pace_seconds_per_char, st.pace_max_seconds)

    async def _wait_gate(self) -> None:
        s = self.session
        loop = asyncio.get_running_loop()
        while True:
            if self._step_credit:
                self._step_credit = False
                self._gate_opened_at = self._gate_open_since or self._step_credit_at or time.time()
                return
            timeout: Optional[float] = None
            if s.status == "running" and s.pace.auto:
                timeout = self._gate_from + self._gate_base / max(s.pace.speed, 0.01) - loop.time()
                if timeout <= 0:
                    # Usage log: since when the gate has stood open (_note_gate_change), else when the reading gap
                    # ran out. A runner restored from the store has no message shown in this process (_gate_from
                    # is still 0.0 on the loop clock): open now.
                    now = time.time()
                    ran_out = now + timeout if self._gate_from else now
                    self._gate_opened_at = self._gate_open_since if self._gate_open_since is not None else ran_out
                    return
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout)
            except asyncio.TimeoutError:
                pass

    async def _speak(self, decision: SpeakerDecision, sink: _TurnSink) -> None:
        async with asyncio.timeout(self.settings.turn_timeout_seconds):
            await self.pipeline.speak(self.session, decision, sink)

    async def _agent_turn(self) -> None:
        s = self.session
        sink: Optional[_TurnSink] = None
        children: list[asyncio.Task] = []
        # Usage log: when each step of this turn happened (docs/USAGE_LOG.md, turn_generation).
        gen: dict[str, Any] = {"started_at": time.time(), "outcome": "error"}
        try:
            async with asyncio.timeout(self.settings.turn_timeout_seconds):
                decision = await self.pipeline.select_speaker(s)
            gen["speaker_selected_at"] = time.time()
            if decision.end:
                if s.reopened_at_turn is not None and s.turn_count == s.reopened_at_turn:
                    # Reopened after the agents had ended it, and nothing was said since: ending again at once
                    # would undo the reopen. Wait for the learner instead.
                    gen["outcome"] = "held"
                    self._set_status("awaiting_message", "reopened")
                    return
                await self._wait_gate()
                gen["outcome"] = "ended"
                self._set_phase("ended", "completed")
                return
            agent = s.participant(decision.agent_id or "")
            if agent is None:
                raise PipelineError(f"select_speaker returned unknown agent {decision.agent_id!r}")
            turn = ActiveTurn(
                turn_id=new_id(), channel="discussion", role=agent.role, speaker_id=agent.id,
                speaker_name=agent.name, peer_index=agent.peer_index,
            )
            gen.update(turn_id=turn.turn_id, speaker_id=agent.id, speaker_role=agent.role)
            sink = _TurnSink(self, turn)
            speak = asyncio.create_task(self._speak(decision, sink))
            gate = asyncio.create_task(self._wait_gate())
            children += [speak, gate]
            await asyncio.wait({speak, gate}, return_when=asyncio.FIRST_COMPLETED)
            if speak.done():
                speak.result()  # raise early if generation already failed
            await gate
            gen["gate_open_at"] = self._gate_opened_at
            sink.open()
            await speak
            gen["generated_at"] = time.time()
            text = sink.text.strip()
            if not text:
                raise PipelineError("speak wrote no text")

            self._committing = True
            try:
                message = self._commit_message(
                    message_id=turn.turn_id, channel="discussion", role=agent.role, speaker_id=agent.id,
                    speaker_name=agent.name, peer_index=agent.peer_index, text=text, meta=decision.meta,
                )
                gen.update(outcome="committed", committed_at=time.time(), chars=len(text), turn_number=message.turn_number)
                self._gate_from = asyncio.get_running_loop().time()
                self._gate_base = self._gap_for(text)
                self._gate_open_since = None  # usage log: a new reading gap
                if self._step_credit:
                    # Usage log: "next" pressed while this message was coming asks for the one after it, from now.
                    self._step_credit_at = time.time()
                # The visible invitation must already be answerable and skippable while
                # the state tracker is working. A reconnect receives this same wait.
                if decision.invite_user:
                    if self._step_credit:
                        self._step_credit_at = None  # usage log: the invitation holds it; whatever passes it, from then
                    s.invited_turn_id = message.id
                    self._set_status("waiting_user", "invite")
                    self.emit("user.invited", UserInvited(turn_id=message.id))
                    self._invited_at = time.time()
                    self.track("tutor_invite_shown", {"turn_id": message.id, "turn_number": message.turn_number})
                await self._apply_state_updates(message)
                self._save()
            finally:
                self._committing = False
        except asyncio.CancelledError:
            if gen["outcome"] == "error":
                gen["outcome"] = "cancelled"
                gen["cancelled_by"] = self._abort_cause
            self._discard(sink, "interrupted")
            raise
        except Exception as exc:
            self._discard(sink, "error")
            self._report_failure(exc, "agent turn")
            self._error_hold = True  # no automatic retry: wait for resume / step / a learner message
            if s.status == "running":
                self._set_status("paused", "error")
            # Usage log: the retry waits from whatever lets it go on (resume, "next", a message), not from a
            # "next" pressed for this failed attempt and still pending.
            self._gate_open_since = None
            if self._step_credit:
                self._step_credit_at = None
        finally:
            for task in children:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*children, return_exceptions=True)
            if sink is not None:
                gen.update(first_text_at=sink.first_text_at, shown_at=sink.opened_at)
            self._track_generation(gen)

    def _track_generation(self, gen: dict[str, Any]) -> None:
        keys = (
            "turn_id", "speaker_id", "speaker_role", "outcome", "started_at", "speaker_selected_at", "gate_open_at",
            "shown_at", "first_text_at", "generated_at", "committed_at", "chars", "turn_number", "cancelled_by",
        )
        self.track("turn_generation", {key: gen.get(key) for key in keys})


class SessionRegistry:
    """All live sessions of this process. Restores evicted ones from the store."""

    def __init__(self, settings: Settings, store: Store, pipeline: Pipeline):
        self.settings = settings
        self.store = store
        self.pipeline = pipeline
        # Pipelines sessions asked for by name (SESSION_PIPELINES), created on first use.
        self._named: dict[str, Pipeline] = {}
        self.runners: dict[str, SessionRunner] = {}
        self._restore_lock = asyncio.Lock()
        self._janitor: Optional[asyncio.Task] = None

    def start(self) -> None:
        self._janitor = asyncio.create_task(self._evict_idle(), name="session-janitor")

    async def stop(self) -> None:
        if self._janitor:
            self._janitor.cancel()
            await asyncio.gather(self._janitor, return_exceptions=True)
        for runner in list(self.runners.values()):
            await runner.stop()
        self.runners.clear()

    @property
    def has_capacity(self) -> bool:
        return len(self.runners) < self.settings.max_active_sessions

    def knows_pipeline(self, name: str) -> bool:
        return name == self.pipeline.name or name in SESSION_PIPELINES

    def pipeline_for(self, name: Optional[str]) -> Pipeline:
        """The pipeline that runs a session: the server's PIPELINE (no name, or its own name), or the
        entry of SESSION_PIPELINES the session asked for.

        Raises KeyError for a name that is not registered and whatever the import raises for an entry
        that cannot be loaded. One instance per name serves all its sessions.
        """
        if not name or name == self.pipeline.name:
            return self.pipeline
        pipeline = self._named.get(name)
        if pipeline is None:
            if name not in SESSION_PIPELINES:
                raise KeyError(name)
            pipeline = make_pipeline(name)
            if type(pipeline) is type(self.pipeline):
                pipeline = self.pipeline  # the server already runs this class
            elif name == "mock":
                pipeline.delay = self.settings.mock_chunk_delay  # type: ignore[attr-defined]
            self._named[name] = pipeline
        return pipeline

    def create(
        self,
        topic: str,
        language: Language,
        pipeline: Optional[str] = None,
        user_id: Optional[str] = None,
        nickname: Optional[str] = None,
    ) -> SessionRunner:
        chosen = self.pipeline_for(pipeline)
        session = Session(new_id(), topic.strip(), language, self.settings.max_turns)
        session.pipeline = pipeline or self.pipeline.name
        session.user_id = user_id
        runner = SessionRunner(session, chosen, self.store, self.settings)
        runner.nickname = nickname
        self.runners[session.id] = runner
        runner.emit(
            "session.created",
            {"topic": session.topic, "language": language, "pipeline": session.pipeline, "userId": user_id},
            broadcast=False,
        )
        runner.track("session_start", {"topic": session.topic, "language": language, "pipeline": session.pipeline})
        runner._save()
        runner.start()
        return runner

    async def get(self, session_id: str) -> Optional[SessionRunner]:
        runner = self.runners.get(session_id)
        if runner is not None:
            return runner
        async with self._restore_lock:
            runner = self.runners.get(session_id)
            if runner is not None:
                return runner
            raw = await self.store.load_session(session_id)
            if raw is None:
                return None
            session = Session.restore(raw)
            try:
                stored_status = json.loads(raw)["snapshot"].get("status")
            except Exception:
                stored_status = None
            # A session keeps the pipeline it was created with. If that one is gone (not registered
            # any more, fails to load, or stored before per-session pipelines), the server's PIPELINE
            # takes over.
            try:
                chosen = self.pipeline_for(session.pipeline)
            except Exception as exc:
                log.warning("session %s: pipeline %r unavailable (%r), using %s",
                            session_id, session.pipeline, exc, self.pipeline.name)
                chosen, session.pipeline = self.pipeline, ""
            session.pipeline = session.pipeline or self.pipeline.name
            runner = SessionRunner(session, chosen, self.store, self.settings)
            if session.user_id:
                try:
                    user = await self.store.get_user(session.user_id)
                    runner.nickname = user["name"] if user else None
                except Exception as exc:  # the usage log goes without a nickname rather than failing
                    log.warning("session %s: nickname lookup failed: %r", session_id, exc)
            runner.restored_for_usage_log(stored_status)
            self.runners[session_id] = runner
            runner.emit("session.restored", {}, broadcast=False)
            runner.start()
            return runner

    async def delete(self, session_id: str) -> bool:
        """Delete a session for good: stop it if it is live (its WebSockets are closed), then remove
        its row, event log and usage log from the store. False if there was no such session.

        Holds the restore lock, so a client reconnecting meanwhile cannot bring it back.
        """
        async with self._restore_lock:
            runner = self.runners.pop(session_id, None)
            if runner is not None:
                runner.deleted = True
                await runner.stop()
            sessions, events, usage = await self.store.delete_session(session_id)
        if runner is None and not (sessions or events or usage):
            return False
        log.info("session %s deleted (%d events, %d usage events)", session_id, events, usage)
        return True

    async def _evict_idle(self) -> None:
        while True:
            await asyncio.sleep(30)
            now = time.time()
            for sid, runner in list(self.runners.items()):
                if runner.connections:
                    continue
                limit = 300 if runner.session.phase == "ended" else self.settings.session_idle_minutes * 60
                if now - runner.last_activity > limit:
                    self.runners.pop(sid, None)
                    await runner.stop()
