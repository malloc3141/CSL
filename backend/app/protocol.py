"""Wire protocol shared by the backend, the frontend and the pipelines.

Everything that crosses the WebSocket or REST boundary is defined here. Field
names are snake_case in Python and camelCase on the wire. The TypeScript types
in frontend/src/lib/csl/protocol.ts are generated from this file:

    python scripts/gen_ts.py
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

PROTOCOL_VERSION = 1


class Wire(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")

    def wire(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, mode="json")


Phase = Literal["init", "building", "ready", "discussion", "ended"]
# awaiting_message: the discussion was reopened after the agents had ended it (session.reopen); nothing more
# happens until the learner sends a message.
Status = Literal["running", "paused", "waiting_user", "awaiting_message"]
Role = Literal["system", "tutor", "peer", "user"]
Channel = Literal["init", "discussion"]
Accuracy = Literal["correct", "partial", "incorrect"]
Language = Literal["ko", "en"]
# Usage-log events only the browser can see, sent with the "log.event" command. The server logs the
# rest itself. Every event and its payload keys: docs/USAGE_LOG.md.
ClientUsageEvent = Literal[
    "tab_hidden",
    "tab_visible",
    "ks_panel_opened",
    "ks_panel_peer_switched",
    "ks_panel_closed",
    "input_started",
    "input_abandoned",
    "socket_reconnect",
    "pre_survey",
    "post_survey",
    "post_survey_skipped",
    "tutorial_shown",
    "tutorial_closed",
]

# Exported as named TypeScript aliases by scripts/gen_ts.py.
NAMED_TYPES = {
    "Phase": Phase,
    "Status": Status,
    "Role": Role,
    "Channel": Channel,
    "Accuracy": Accuracy,
    "Language": Language,
    "ClientUsageEvent": ClientUsageEvent,
}


# --------------------------------------------------------------------------- domain


class Participant(Wire):
    id: str
    role: Literal["tutor", "peer"]
    name: str
    # 0-based index among peers; the frontend maps it to a colour. None for the tutor.
    peer_index: Optional[int] = None
    # Why this agent exists, shown on the classroom card
    # (e.g. "Generated from your explanation").
    origin: Optional[str] = None
    description: Optional[str] = None


class Belief(Wire):
    id: str
    text: str
    # Optional correctness label. The UI may highlight incorrect items (usability item 4).
    accuracy: Optional[Accuracy] = None


class KnowledgeState(Wire):
    """What the learner sees in the knowledge-state panel for one peer.

    This is a *view*. A pipeline may keep any internal representation (profile
    prompt, belief list, dependency graph) and render it into this shape.
    """

    beliefs: list[Belief] = []
    explanation: str = ""
    explanation_accuracy: Optional[Accuracy] = None
    open_questions: list[str] = []


class StateChange(Wire):
    field: Literal["beliefs", "explanation", "openQuestions"]
    kind: Literal["added", "removed", "modified"]
    before: Optional[str] = None
    after: Optional[str] = None
    belief_id: Optional[str] = None


class StateVersion(Wire):
    agent_id: str
    # 0 is the initial state; each change adds one.
    version: int
    # The message that caused this version (None for the initial state).
    turn_id: Optional[str] = None
    turn_number: Optional[int] = None
    state: KnowledgeState
    changes: list[StateChange] = []
    created_at: float


class Message(Wire):
    # Same id as the turn that produced it (turn.started / message.delta).
    id: str
    channel: Channel
    role: Role
    # Participant id, "user", or "guide" (the initialization agent).
    speaker_id: str
    speaker_name: str
    peer_index: Optional[int] = None
    text: str
    # 1-based position in the discussion; None on the init channel.
    turn_number: Optional[int] = None
    # True when a user message answers the tutor's invitation to explain.
    invited: bool = False
    client_message_id: Optional[str] = None
    # Free-form, pipeline-defined. Forwarded to the frontend untouched.
    meta: dict[str, Any] = {}
    created_at: float


class Pace(Wire):
    # auto=True: the next message appears after a reading gap.
    # auto=False: the next message appears only on control.step.
    auto: bool = True
    # Multiplier on the reading gap. 2.0 is twice as fast.
    speed: float = 1.0


class ActiveTurn(Wire):
    """A message that is being generated right now ("typing…")."""

    turn_id: str
    channel: Channel
    role: Role
    speaker_id: str
    speaker_name: str
    peer_index: Optional[int] = None
    text: str = ""


class SessionSnapshot(Wire):
    protocol_version: int = PROTOCOL_VERSION
    session_id: str
    topic: str
    language: Language
    # Name of the pipeline that runs this session: the server's PIPELINE, or the one the session
    # asked for (CreateSessionRequest.pipeline). "" for sessions stored before this field existed.
    pipeline: str = ""
    # The signed-in learner who created the session (User.user_id); None for a session without a user.
    user_id: Optional[str] = None
    phase: Phase
    status: Status
    pace: Pace
    participants: list[Participant] = []
    # What the session is built around, decided during initialization.
    focus: Optional[str] = None
    messages: list[Message] = []
    # agent id -> every version of its knowledge state, oldest first.
    states: dict[str, list[StateVersion]] = {}
    active_turn: Optional[ActiveTurn] = None
    # Set while the tutor is waiting for the learner's explanation.
    invited_turn_id: Optional[str] = None
    turn_limit: int
    # How many times the ended discussion was opened again (session.reopen); 0 if never. Each end of the
    # discussion is one round of the post-discussion survey: round = reopens at that end.
    reopens: int = 0
    # Number of discussion messages when it was last reopened; None if never.
    reopened_at_turn: Optional[int] = None
    last_seq: int = 0
    created_at: float


# --------------------------------------------------------------------------- server -> client


class PhaseChanged(Wire):
    phase: Phase
    language: Optional[Language] = None
    # "completed" | "turn_limit" | "user" when phase == "ended"; "reopened" when an ended discussion is opened again
    reason: Optional[str] = None
    # Current values, sent with phase == "discussion" (a reopen raises the limit and counts up).
    turn_limit: Optional[int] = None
    reopens: Optional[int] = None


class StatusChanged(Wire):
    status: Status


class PaceChanged(Wire):
    pace: Pace


class ClassroomReady(Wire):
    participants: list[Participant]
    focus: Optional[str] = None
    states: dict[str, StateVersion]


class MessageDelta(Wire):
    turn_id: str
    text: str


class MessageCompleted(Wire):
    message: Message


class TurnCancelled(Wire):
    turn_id: str
    reason: Literal["interrupted", "error"]


class StateUpdated(Wire):
    update: StateVersion


class UserInvited(Wire):
    turn_id: str


class ErrorEvent(Wire):
    code: str
    message: str
    # True: control.resume (or sending another message) retries.
    recoverable: bool = True


class Empty(Wire):
    pass


SERVER_EVENTS: dict[str, type[Wire]] = {
    "session.snapshot": SessionSnapshot,
    "phase.changed": PhaseChanged,
    "status.changed": StatusChanged,
    "pace.changed": PaceChanged,
    "classroom.ready": ClassroomReady,
    "turn.started": ActiveTurn,
    "message.delta": MessageDelta,
    "message.completed": MessageCompleted,
    "turn.cancelled": TurnCancelled,
    "state.updated": StateUpdated,
    "user.invited": UserInvited,
    "error": ErrorEvent,
    "pong": Empty,
}


# --------------------------------------------------------------------------- client -> server


class TextInput(Wire):
    text: str = Field(max_length=8000)


class StartDiscussion(Wire):
    language: Optional[Language] = None


class UserMessage(Wire):
    text: str = Field(max_length=8000)
    client_message_id: Optional[str] = Field(default=None, max_length=64)


class TypingChanged(Wire):
    active: bool
    immediate: bool = False


class Control(Wire):
    """control.pause / control.resume. `cause` is for the usage log only: None when the learner pressed the
    button (or the pause-while-panel-open option); "tutorial" when the classroom guide opened or closed. A
    resume with cause "tutorial" only ends a pause; it never passes on an invitation."""

    cause: Optional[Literal["tutorial"]] = None


class SetPace(Wire):
    auto: Optional[bool] = None
    speed: Optional[float] = Field(default=None, ge=0.25, le=4.0)


class UiEvent(Wire):
    """Logged only. Use it for interactions the server cannot see, such as
    opening a peer's knowledge-state panel."""

    name: str = Field(max_length=64)
    data: dict[str, Any] = {}


class LogEvent(Wire):
    """One usage-log event from the browser (docs/USAGE_LOG.md). Stored in `usage_events` and nothing
    else: it never reaches the session, is never answered, and an invalid one is dropped without an
    error event, so logging can never get in the learner's way."""

    event_type: ClientUsageEvent
    payload: dict[str, Any] = {}
    # Seconds since the epoch on the browser's clock.
    client_ts: Optional[float] = None
    # The latest discussion turn the browser had shown (its message count); None: the server's count.
    turn_index: Optional[int] = Field(default=None, ge=0, le=1_000_000)


CLIENT_COMMANDS: dict[str, type[Wire]] = {
    "init.reply": TextInput,
    "init.finish": Empty,
    "discussion.start": StartDiscussion,
    "user.message": UserMessage,
    "typing.changed": TypingChanged,
    "control.pause": Control,
    "control.resume": Control,
    "control.step": Empty,
    "control.set_pace": SetPace,
    "session.end": Empty,
    # Open an ended discussion again (ignored in any other phase).
    "session.reopen": Empty,
    "ui.event": UiEvent,
    "log.event": LogEvent,
    "ping": Empty,
}


# --------------------------------------------------------------------------- REST


class CreateSessionRequest(Wire):
    topic: str = Field(min_length=1, max_length=300)
    language: Language = "en"
    access_code: Optional[str] = None
    # Run this one session on a named pipeline instead of the server's PIPELINE: a name from
    # Health.session_pipelines (registered in app/pipeline/__init__.py). "mock" is the scripted
    # scenario: no LLM, no cost, no access code needed. None: the server's PIPELINE.
    pipeline: Optional[str] = Field(default=None, max_length=64)
    # The signed-in learner (User.user_id from POST /api/users/login). The session is recorded as
    # theirs and listed by GET /api/users/{userId}/sessions. None: a session without a user.
    user_id: Optional[str] = Field(default=None, max_length=64)


class CreateSessionResponse(Wire):
    session_id: str
    snapshot: SessionSnapshot


class Health(Wire):
    """GET /api/health"""

    ok: bool = True
    # The server's default pipeline (PIPELINE in backend/.env).
    pipeline: str
    # Names a session can ask for with CreateSessionRequest.pipeline.
    session_pipelines: list[str]
    # The ones among them that make no LLM calls and need no access code.
    free_pipelines: list[str]
    # True if creating a session on a pipeline that is not free needs CreateSessionRequest.access_code.
    access_code_required: bool = False
    active_sessions: int
    protocol_version: int = PROTOCOL_VERSION


# --------------------------------------------------------------------------- users (nickname login)
# See app/users.py. A nickname is the whole login: it identifies a learner and finds their sessions
# again. There is no password and this is not access control.


class User(Wire):
    user_id: str
    # As first typed (trimmed). "Minsu" and "minsu" are the same user.
    name: str
    created_at: float


class LoginRequest(Wire):
    name: str = Field(min_length=1, max_length=64)


class LoginResponse(Wire):
    user: User
    # True if the nickname was new and the user was created by this call.
    created: bool


class SessionSummary(Wire):
    """One row of a user's session list (GET /api/users/{userId}/sessions)."""

    session_id: str
    topic: str
    language: Optional[Language] = None
    pipeline: Optional[str] = None
    phase: Optional[Phase] = None
    status: Optional[Status] = None
    message_count: int = 0
    created_at: float
    # Last time the session was saved (any change to it).
    updated_at: float


# --------------------------------------------------------------------------- admin REST
# Everything under /api/admin needs "Authorization: Bearer <ADMIN_TOKEN>".


class AdminSessionRow(Wire):
    session_id: str
    topic: str
    created_at: float
    updated_at: float
    pipeline: Optional[str] = None
    # The learner who created the session, if they were signed in.
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    phase: Optional[Phase] = None
    message_count: int = 0
    event_count: int = 0
    llm_calls: int = 0
    # USD. Reported by OpenRouter where available, otherwise estimated from list prices.
    cost: float = 0.0
    # Loaded in this process right now (a client is connected or was recently).
    live: bool = False


class AdminSessionDetail(Wire):
    snapshot: SessionSnapshot
    # The pipeline's private state (session.scratch).
    scratch: dict[str, Any]
    live: bool


class AdminSurveyRow(Wire):
    """The survey answers of one session of the usage log (docs/USAGE_LOG.md). As in scripts/usage_report.py,
    the last pre survey and the last post survey sent count."""

    session_id: str
    nickname: Optional[str] = None
    topic: Optional[str] = None
    language: Optional[str] = None
    pipeline: Optional[str] = None
    # server time of session_start
    started_at: float
    # reason of the last session_end ("completed", "user_ended", "left"); None if the discussion never ended
    end_reason: Optional[str] = None
    # 1-5; None = not answered (or not a number from 1 to 5)
    pre_understanding: Optional[int] = None
    post_answered: bool = False
    post_understanding: Optional[int] = None
    post_discovered: Optional[int] = None
    post_reuse: Optional[int] = None
    post_explanation: str = ""
    post_comment: str = ""
    # server time of that post survey
    post_answered_at: Optional[float] = None
    # ends of the discussion (rounds) that have an answered post survey
    post_rounds: int = 0
    # the post survey was skipped and never answered
    post_skipped: bool = False


class UsageBucket(Wire):
    """LLM usage summed over a group of `llm.call` events (one model, one day, or all)."""

    key: str
    calls: int = 0
    errors: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    # Prompt cache. cached_tokens: input tokens read from the provider's cache. cache_write_tokens:
    # input tokens written to it. cache_measured_tokens: input tokens of the calls that reported a
    # cache figure at all (calls logged before this was recorded, and providers that do not report
    # it, are left out). cache_hit_rate = cached_tokens / cache_measured_tokens, None if nothing
    # was measured.
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    cache_measured_tokens: int = 0
    cache_hit_rate: Optional[float] = None
    cost: float = 0.0
    # True if part of `cost` is estimated from list prices (the call reported no cost).
    estimated: bool = False
    # Calls with neither a reported cost nor a known price.
    unpriced_calls: int = 0
    avg_seconds: float = 0.0


class OpenRouterKeyInfo(Wire):
    """GET https://openrouter.ai/api/v1/key for the configured key. Amounts in USD."""

    label: Optional[str] = None
    usage: float = 0.0
    usage_daily: Optional[float] = None
    usage_weekly: Optional[float] = None
    usage_monthly: Optional[float] = None
    limit: Optional[float] = None
    limit_remaining: Optional[float] = None


class UsageReport(Wire):
    total: UsageBucket
    by_model: list[UsageBucket]
    # key = YYYY-MM-DD in the client's time zone (?tzOffset=minutes east of UTC), newest first.
    by_day: list[UsageBucket]
    openrouter: Optional[OpenRouterKeyInfo] = None
    openrouter_error: Optional[str] = None


class ModelConfig(Wire):
    pipeline: str
    # Effective model ids. model_fast is "" when the fast calls use `model`.
    model: str
    model_fast: str
    # Values from backend/.env.
    default_model: str
    default_model_fast: str
    # A runtime override (set from the admin page, stored in SQLite) is active.
    overridden: bool
    api_key_set: bool


class ModelConfigUpdate(Wire):
    # "" means: use the value from backend/.env.
    model: str = Field(default="", max_length=200)
    model_fast: str = Field(default="", max_length=200)


class ModelInfo(Wire):
    """One entry of the OpenRouter model list. Prices in USD per million tokens."""

    id: str
    name: str
    prompt_price: float
    completion_price: float
    context_length: Optional[int] = None


REST_MODELS: list[type[Wire]] = [
    CreateSessionRequest,
    CreateSessionResponse,
    Health,
    LoginRequest,
    LoginResponse,
    SessionSummary,
    AdminSessionRow,
    AdminSessionDetail,
    AdminSurveyRow,
    UsageReport,
    ModelConfig,
    ModelConfigUpdate,
    ModelInfo,
]
