"use client";

// Browser side of the usage log (backend/docs/USAGE_LOG.md): which surveys this browser already answered,
// and tab visibility. The events themselves go through useCslSession's actions.log().

import { useEffect, useRef } from "react";
import type { ClientUsageEvent } from "./protocol";

type Log = (eventType: ClientUsageEvent, payload?: Record<string, unknown>) => void;

export interface SurveyRecord {
  /** The pre-discussion understanding rating (1-5), once answered. */
  pre?: number;
  /** The pre rating was confirmed ("Next" once the classroom is ready) and logged; it is fixed from then on. */
  preConfirmed?: boolean;
  /** The post-discussion survey was answered or skipped: the last time, and for which end of the discussion. */
  post?: "answered" | "skipped";
  /**
   * The round of that survey: snapshot.reopens when the discussion ended (0 the first time). A reopened and
   * ended again discussion asks again. Missing with post set: round 0 (records from before rounds existed).
   */
  postRound?: number;
}

/** The last survey round this browser answered or skipped for the session; -1 if none. */
export function lastPostRound(record: SurveyRecord): number {
  return record.postRound ?? (record.post !== undefined ? 0 : -1);
}

const SURVEY_KEY = "csl.survey.";

/** What this browser remembers about a session's surveys ({} if nothing, or no storage). */
export function readSurveyRecord(sessionId: string): SurveyRecord {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(SURVEY_KEY + sessionId) ?? "{}");
    return parsed && typeof parsed === "object" ? (parsed as SurveyRecord) : {};
  } catch {
    return {};
  }
}

export function writeSurveyRecord(sessionId: string, change: SurveyRecord): void {
  try {
    localStorage.setItem(SURVEY_KEY + sessionId, JSON.stringify({ ...readSurveyRecord(sessionId), ...change }));
  } catch {
    // storage unavailable: the page keeps the answer in its own state until it is closed
  }
}

/**
 * Logs tab_hidden / tab_visible while `active` (the page has a session), plus the state once when the page
 * mounts (`initial: true`): a reload or a return to the session starts a new page, and without that first event
 * a tab_hidden logged by the page that unloaded would never be closed.
 */
export function useTabVisibilityLog(log: Log, page: "start" | "chat", active: boolean): void {
  const logRef = useRef(log);
  useEffect(() => {
    logRef.current = log;
  }, [log]);
  useEffect(() => {
    if (!active) return;
    const current = () => (document.visibilityState === "hidden" ? "tab_hidden" : "tab_visible");
    logRef.current(current(), { page, initial: true });
    const onChange = () => logRef.current(current(), { page });
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, [page, active]);
}
