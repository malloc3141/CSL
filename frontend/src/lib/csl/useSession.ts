"use client";

import { useEffect, useMemo, useSyncExternalStore } from "react";
import { IDLE_STATE, SessionClient } from "./client";
import type { SessionClientState } from "./client";
import type { ClientUsageEvent, Language, SetPace } from "./protocol";

const subscribeNothing = () => () => {};
const getIdleState = (): SessionClientState => IDLE_STATE;

/**
 * Live state of one session plus the commands the learner can send.
 *
 *   const { snapshot, connection, error, actions } = useCslSession(sessionId);
 *   snapshot.messages / snapshot.activeTurn / snapshot.states / snapshot.status ...
 *   actions.say("..."), actions.pause(), actions.setPace({ speed: 2 }) ...
 */
export function useCslSession(sessionId: string | null) {
  const client = useMemo(() => (sessionId ? new SessionClient(sessionId) : null), [sessionId]);

  useEffect(() => {
    client?.connect();
    return () => client?.close();
  }, [client]);

  const state = useSyncExternalStore(
    client ? client.subscribe : subscribeNothing,
    client ? client.getState : getIdleState,
    getIdleState,
  );

  const actions = useMemo(
    () => ({
      /** Initialization chat: answer the guide. */
      replyInit: (text: string) => client?.send({ type: "init.reply", data: { text } }),
      /** Skip the rest of the initialization chat and build the classroom. */
      finishInit: () => client?.send({ type: "init.finish" }),
      startDiscussion: (language?: Language) => client?.send({ type: "discussion.start", data: { language } }),
      /** Say something in the discussion. Allowed at any time; interrupts the agents. */
      say: (text: string, clientMessageId?: string) =>
        client?.send({ type: "user.message", data: { text, clientMessageId } }),
      setTyping: (active: boolean, immediate = false) =>
        client?.send({ type: "typing.changed", data: { active, immediate } }),
      /** `cause` "tutorial": the classroom guide paused it (usage log). Safe as an onClick handler. */
      pause: (cause?: unknown) =>
        client?.send({ type: "control.pause", data: { cause: cause === "tutorial" ? cause : null } }),
      /**
       * Continue after a pause or an error, or pass on the tutor's invitation. With cause "tutorial" it only
       * ends a pause.
       */
      resume: (cause?: unknown) =>
        client?.send({ type: "control.resume", data: { cause: cause === "tutorial" ? cause : null } }),
      /** Show the next message now (the only way forward when pace.auto is false). */
      step: () => client?.send({ type: "control.step" }),
      setPace: (pace: SetPace) => client?.send({ type: "control.set_pace", data: pace }),
      end: () => client?.send({ type: "session.end" }),
      /** Open an ended discussion again; it goes on where it stopped. */
      reopen: () => client?.send({ type: "session.reopen" }),
      /** Log a UI interaction the server cannot see, e.g. track("panel.open", { agentId }). */
      track: (name: string, data: Record<string, unknown> = {}) =>
        client?.send({ type: "ui.event", data: { name, data } }),
      /**
       * Usage log of the user study (backend/docs/USAGE_LOG.md), e.g. log("tab_hidden", { page: "chat" }).
       * Queued while the socket is down; never throws.
       */
      log: (eventType: ClientUsageEvent, payload: Record<string, unknown> = {}) => client?.log(eventType, payload),
      clearError: () => client?.clearError(),
    }),
    [client],
  );

  return { ...state, actions };
}
