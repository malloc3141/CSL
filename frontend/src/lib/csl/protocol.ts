// AUTO-GENERATED from backend/app/protocol.py by backend/scripts/gen_ts.py. Do not edit.

export const PROTOCOL_VERSION = 1;

export type Phase = "init" | "building" | "ready" | "discussion" | "ended";
export type Status = "running" | "paused" | "waiting_user" | "awaiting_message";
export type Role = "system" | "tutor" | "peer" | "user";
export type Channel = "init" | "discussion";
export type Accuracy = "correct" | "partial" | "incorrect";
export type Language = "ko" | "en";
export type ClientUsageEvent = "tab_hidden" | "tab_visible" | "ks_panel_opened" | "ks_panel_peer_switched" | "ks_panel_closed" | "input_started" | "input_abandoned" | "socket_reconnect" | "pre_survey" | "post_survey" | "post_survey_skipped" | "tutorial_shown" | "tutorial_closed";

export interface SessionSnapshot {
  protocolVersion: number;
  sessionId: string;
  topic: string;
  language: Language;
  pipeline: string;
  userId: string | null;
  phase: Phase;
  status: Status;
  pace: Pace;
  participants: Participant[];
  focus: string | null;
  messages: Message[];
  states: Record<string, StateVersion[]>;
  activeTurn: ActiveTurn | null;
  invitedTurnId: string | null;
  turnLimit: number;
  reopens: number;
  reopenedAtTurn: number | null;
  lastSeq: number;
  createdAt: number;
}

export interface PhaseChanged {
  phase: Phase;
  language: Language | null;
  reason: string | null;
  turnLimit: number | null;
  reopens: number | null;
}

export interface StatusChanged {
  status: Status;
}

export interface PaceChanged {
  pace: Pace;
}

export interface ClassroomReady {
  participants: Participant[];
  focus: string | null;
  states: Record<string, StateVersion>;
}

export interface ActiveTurn {
  turnId: string;
  channel: Channel;
  role: Role;
  speakerId: string;
  speakerName: string;
  peerIndex: number | null;
  text: string;
}

export interface MessageDelta {
  turnId: string;
  text: string;
}

export interface MessageCompleted {
  message: Message;
}

export interface TurnCancelled {
  turnId: string;
  reason: "interrupted" | "error";
}

export interface StateUpdated {
  update: StateVersion;
}

export interface UserInvited {
  turnId: string;
}

export interface ErrorEvent {
  code: string;
  message: string;
  recoverable: boolean;
}

export type Empty = Record<string, never>;

export interface TextInput {
  text: string;
}

export interface StartDiscussion {
  language?: Language | null;
}

export interface UserMessage {
  text: string;
  clientMessageId?: string | null;
}

export interface TypingChanged {
  active: boolean;
  immediate?: boolean;
}

export interface Control {
  cause?: "tutorial" | null;
}

export interface SetPace {
  auto?: boolean | null;
  speed?: number | null;
}

export interface UiEvent {
  name: string;
  data?: Record<string, unknown>;
}

export interface LogEvent {
  eventType: ClientUsageEvent;
  payload?: Record<string, unknown>;
  clientTs?: number | null;
  turnIndex?: number | null;
}

export interface CreateSessionRequest {
  topic: string;
  language?: Language;
  accessCode?: string | null;
  pipeline?: string | null;
  userId?: string | null;
}

export interface CreateSessionResponse {
  sessionId: string;
  snapshot: SessionSnapshot;
}

export interface Health {
  ok: boolean;
  pipeline: string;
  sessionPipelines: string[];
  freePipelines: string[];
  accessCodeRequired: boolean;
  activeSessions: number;
  protocolVersion: number;
}

export interface LoginRequest {
  name: string;
}

export interface LoginResponse {
  user: User;
  created: boolean;
}

export interface SessionSummary {
  sessionId: string;
  topic: string;
  language: Language | null;
  pipeline: string | null;
  phase: Phase | null;
  status: Status | null;
  messageCount: number;
  createdAt: number;
  updatedAt: number;
}

export interface AdminSessionRow {
  sessionId: string;
  topic: string;
  createdAt: number;
  updatedAt: number;
  pipeline: string | null;
  userId: string | null;
  userName: string | null;
  phase: Phase | null;
  messageCount: number;
  eventCount: number;
  llmCalls: number;
  cost: number;
  live: boolean;
}

export interface AdminSessionDetail {
  snapshot: SessionSnapshot;
  scratch: Record<string, unknown>;
  live: boolean;
}

export interface AdminSurveyRow {
  sessionId: string;
  nickname: string | null;
  topic: string | null;
  language: string | null;
  pipeline: string | null;
  startedAt: number;
  endReason: string | null;
  preUnderstanding: number | null;
  postAnswered: boolean;
  postUnderstanding: number | null;
  postDiscovered: number | null;
  postReuse: number | null;
  postExplanation: string;
  postComment: string;
  postAnsweredAt: number | null;
  postRounds: number;
  postSkipped: boolean;
}

export interface UsageReport {
  total: UsageBucket;
  byModel: UsageBucket[];
  byDay: UsageBucket[];
  openrouter: OpenRouterKeyInfo | null;
  openrouterError: string | null;
}

export interface ModelConfig {
  pipeline: string;
  model: string;
  modelFast: string;
  defaultModel: string;
  defaultModelFast: string;
  overridden: boolean;
  apiKeySet: boolean;
}

export interface ModelConfigUpdate {
  model?: string;
  modelFast?: string;
}

export interface ModelInfo {
  id: string;
  name: string;
  promptPrice: number;
  completionPrice: number;
  contextLength: number | null;
}

export interface Pace {
  auto: boolean;
  speed: number;
}

export interface Participant {
  id: string;
  role: "tutor" | "peer";
  name: string;
  peerIndex: number | null;
  origin: string | null;
  description: string | null;
}

export interface Message {
  id: string;
  channel: Channel;
  role: Role;
  speakerId: string;
  speakerName: string;
  peerIndex: number | null;
  text: string;
  turnNumber: number | null;
  invited: boolean;
  clientMessageId: string | null;
  meta: Record<string, unknown>;
  createdAt: number;
}

export interface StateVersion {
  agentId: string;
  version: number;
  turnId: string | null;
  turnNumber: number | null;
  state: KnowledgeState;
  changes: StateChange[];
  createdAt: number;
}

export interface User {
  userId: string;
  name: string;
  createdAt: number;
}

export interface UsageBucket {
  key: string;
  calls: number;
  errors: number;
  promptTokens: number;
  completionTokens: number;
  reasoningTokens: number;
  cachedTokens: number;
  cacheWriteTokens: number;
  cacheMeasuredTokens: number;
  cacheHitRate: number | null;
  cost: number;
  estimated: boolean;
  unpricedCalls: number;
  avgSeconds: number;
}

export interface OpenRouterKeyInfo {
  label: string | null;
  usage: number;
  usageDaily: number | null;
  usageWeekly: number | null;
  usageMonthly: number | null;
  limit: number | null;
  limitRemaining: number | null;
}

export interface KnowledgeState {
  beliefs: Belief[];
  explanation: string;
  explanationAccuracy: Accuracy | null;
  openQuestions: string[];
}

export interface StateChange {
  field: "beliefs" | "explanation" | "openQuestions";
  kind: "added" | "removed" | "modified";
  before: string | null;
  after: string | null;
  beliefId: string | null;
}

export interface Belief {
  id: string;
  text: string;
  accuracy: Accuracy | null;
}

/** Everything the server sends over the WebSocket. `seq` is null for events that are not logged. */
export type ServerEvent =
  | { type: "session.snapshot"; seq: number | null; ts: number; data: SessionSnapshot }
  | { type: "phase.changed"; seq: number | null; ts: number; data: PhaseChanged }
  | { type: "status.changed"; seq: number | null; ts: number; data: StatusChanged }
  | { type: "pace.changed"; seq: number | null; ts: number; data: PaceChanged }
  | { type: "classroom.ready"; seq: number | null; ts: number; data: ClassroomReady }
  | { type: "turn.started"; seq: number | null; ts: number; data: ActiveTurn }
  | { type: "message.delta"; seq: number | null; ts: number; data: MessageDelta }
  | { type: "message.completed"; seq: number | null; ts: number; data: MessageCompleted }
  | { type: "turn.cancelled"; seq: number | null; ts: number; data: TurnCancelled }
  | { type: "state.updated"; seq: number | null; ts: number; data: StateUpdated }
  | { type: "user.invited"; seq: number | null; ts: number; data: UserInvited }
  | { type: "error"; seq: number | null; ts: number; data: ErrorEvent }
  | { type: "pong"; seq: number | null; ts: number; data: Empty };

/** Everything the client may send over the WebSocket. */
export type ClientCommand =
  | { type: "init.reply"; data: TextInput }
  | { type: "init.finish"; data?: Empty }
  | { type: "discussion.start"; data: StartDiscussion }
  | { type: "user.message"; data: UserMessage }
  | { type: "typing.changed"; data: TypingChanged }
  | { type: "control.pause"; data: Control }
  | { type: "control.resume"; data: Control }
  | { type: "control.step"; data?: Empty }
  | { type: "control.set_pace"; data: SetPace }
  | { type: "session.end"; data?: Empty }
  | { type: "session.reopen"; data?: Empty }
  | { type: "ui.event"; data: UiEvent }
  | { type: "log.event"; data: LogEvent }
  | { type: "ping"; data?: Empty };
