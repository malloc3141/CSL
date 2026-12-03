"use client";

import { useI18n } from "@/i18n";
import { errorText } from "@/i18n/errors";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { CSSProperties, KeyboardEvent, PointerEvent } from "react";
import { useRouter } from "next/navigation";
import { CircleHelp } from "lucide-react";
import styled from "styled-components";
import { Button, ButtonLink, Navbar } from "@/common/components";
import {
  lastPostRound, readSurveyRecord, useCslSession, useCurrentSessionId, useTabVisibilityLog, writeSurveyRecord,
} from "@/lib/csl";
import type { SessionSnapshot } from "@/lib/csl";
import { ChatParticipants } from "@/features/chat/components/ChatParticipants";
import { ChatConversation } from "@/features/chat/components/ChatConversation";
import { DiscussionControls } from "@/features/chat/components/DiscussionControls";
import { UnderstandingPanel } from "@/features/chat/components/UnderstandingPanel";
import { ChatEmptyState } from "@/features/chat/components/ChatStyles";
import { ClassroomGuide } from "@/features/chat/components/ClassroomGuide";
import { EndDiscussionButton } from "@/features/chat/components/EndDiscussionButton";
import { useLeaveWarning } from "@/features/chat/useLeaveWarning";
import { PostSurveyDialog } from "@/features/survey/components/PostSurveyDialog";
import type { PostSurveyAnswers } from "@/features/survey/components/PostSurveyDialog";

// The understanding panel can be dragged wider or narrower (its left edge), within these limits.
const PANEL_MIN = 240;
const PANEL_MAX_VW = 60;
const PANEL_STEP = 24;

const Screen = styled.div`
  display: flex;
  flex-direction: column;
  height: 100dvh;
  background: ${({ theme }) => theme.colors.WHITE};
`;

const Classroom = styled.main<{ $panelOpen: boolean }>`
  display: grid;
  /* --panel-width is set once the learner has dragged the panel's edge; until then the defaults apply. */
  grid-template-columns: 150px minmax(0, 1fr) ${({ $panelOpen }) =>
    $panelOpen && `clamp(${PANEL_MIN}px, var(--panel-width, 300px), ${PANEL_MAX_VW}vw)`};
  grid-template-rows: minmax(0, 1fr);
  flex: 1;
  min-height: 0;
  @media (max-width: 1000px) {
    grid-template-columns: 130px minmax(0, 1fr) ${({ $panelOpen }) =>
      $panelOpen && `clamp(${PANEL_MIN}px, var(--panel-width, 240px), ${PANEL_MAX_VW}vw)`};
  }
  @media (max-width: 760px) {
    grid-template-columns: 110px minmax(0, 1fr);
    grid-template-rows: minmax(320px, 1fr) ${({ $panelOpen }) => $panelOpen && "auto"};
    overflow-y: auto;
  }
`;

// The learning goal, in the top bar: one line, the full text in its tooltip. Then the guide and "End discussion".
const Goal = styled.div`
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
  flex: 1;
  padding-left: 16px;
  border-left: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
  & > h1 {
    flex: none;
    margin: 0;
    color: ${({ theme }) => theme.colors.SLATE[600]};
    font-size: 13px;
    font-weight: 600;
  }
  & > p {
    min-width: 0;
    margin: 0;
    overflow: hidden;
    font-size: 15px;
    font-weight: 600;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  /* The buttons only: "End discussion" brings its own dialog and reminder along. */
  & > div {
    display: flex;
    flex: none;
    align-items: center;
    gap: 8px;
    margin-left: auto;
  }
  & > div > button,
  & > div > div > button {
    display: inline-flex;
    align-items: center;
    padding: 6px 12px;
    font-size: 13px;
  }
  & > div > button[aria-label] { padding: 6px 8px; } /* the guide's icon button */
  @media (max-width: 760px) {
    padding-left: 0;
    border-left: 0;
  }
`;

// Sits on the panel's left border, in the same grid cell, so it stays put while the panel scrolls.
const Resizer = styled.div`
  grid-column: 3;
  grid-row: 1;
  justify-self: start;
  z-index: 1;
  width: 11px;
  margin-left: -5px;
  cursor: col-resize;
  touch-action: none;
  &::after {
    content: "";
    display: block;
    width: 3px;
    height: 100%;
    margin: 0 auto;
    background: transparent;
    transition: background 0.15s;
  }
  &:hover::after,
  &:focus-visible::after,
  &[data-dragging="true"]::after {
    background: ${({ theme }) => theme.colors.SLATE[600]};
  }
  &:focus-visible { outline: none; }
  @media (max-width: 760px) { display: none; }
`;

const Fallback = styled.main`
  display: flex;
  flex: 1;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  padding: 24px;
`;

// What this browser remembers about how the learner likes to read the classroom.
type Prefs = { showAccuracy: boolean; pauseOnPanel: boolean; panelWidth: number | null };
const PREFS_KEY = "csl.classroomPrefs";
const DEFAULT_PREFS: Prefs = { showAccuracy: true, pauseOnPanel: false, panelWidth: null };

function readPrefs(): Prefs {
  try {
    return { ...DEFAULT_PREFS, ...(JSON.parse(localStorage.getItem(PREFS_KEY) ?? "{}") as Partial<Prefs>) };
  } catch {
    return DEFAULT_PREFS; // no storage (or the server render): the defaults
  }
}

// Set once this browser has shown the classroom guide: it opens by itself only the first time.
const GUIDE_KEY = "csl.classroomGuideSeen";

function guideSeen(): boolean {
  try {
    return localStorage.getItem(GUIDE_KEY) !== null;
  } catch {
    return true; // no storage: do not show it on every visit
  }
}

function markGuideSeen() {
  try {
    localStorage.setItem(GUIDE_KEY, "1");
  } catch {
    // no storage
  }
}

function latestVersions(snapshot: SessionSnapshot): Record<string, number> {
  return Object.fromEntries(
    Object.entries(snapshot.states).map(([id, versions]) => [id, versions[versions.length - 1]?.version ?? 0]),
  );
}

const noSubscription = () => () => {};
// False on the server and while hydrating: what depends on this browser's storage waits for it.
function useHydrated() {
  return useSyncExternalStore(noSubscription, () => true, () => false);
}

// The classroom runs on the session named in the URL (?session=<id>). Leaving the page pauses the
// discussion on the server; opening the same link (or "Continue" on My page) picks it up again.
export default function ChatPage() {
  const { t } = useI18n();
  const router = useRouter();
  const sessionId = useCurrentSessionId();
  const { snapshot, connection, error, actions, typingHeld } = useCslSession(sessionId ?? null);
  const { t: discussionT } = useI18n(snapshot?.language);
  const [draft, setDraft] = useState("");
  const composing = useRef(false);
  const continueWhileEditing = useRef(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [panelOpen, setPanelOpen] = useState(true);
  const [prefs, setPrefs] = useState<Prefs>(readPrefs);
  // The panel width while its edge is being dragged; it becomes a preference when the drag ends.
  const [dragWidth, setDragWidth] = useState<number | null>(null);
  const hydrated = useHydrated();
  const classroom = useRef<HTMLElement>(null);
  const panel = useRef<HTMLElement>(null);
  // The state version of each participant the learner has looked at; a newer one shows a dot in the list.
  const [seen, setSeen] = useState<Record<string, number> | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  // Usage log (backend/docs/USAGE_LOG.md): when the understanding panel was opened, and the message being typed.
  const panelOpenedAt = useRef<number | null>(null);
  const typing = useRef<{ context: "invited" | "free"; maxChars: number } | null>(null);
  // The post-discussion survey: asked when this page saw the session's discussion, or for a session whose
  // pre-discussion survey this browser answered; again after each reopen (one round per end). Kept per session
  // id (and round): Next keeps this page's state when it hides the route, so the next session in the same tab
  // reuses it.
  const [sawDiscussionIn, setSawDiscussionIn] = useState<string | null>(null);
  const [surveyClosedFor, setSurveyClosedFor] = useState<string | null>(null);
  useTabVisibilityLog(actions.log, "chat", Boolean(sessionId));

  // Usage log: the panel and an unsent draft go out of view with the page. When the page unloads (reload, tab
  // closed) or Next hides it (another page, or this tab's next session), an open panel is logged as closed
  // and a draft as abandoned (via "page_left"); when it is shown again with either still there, they are
  // logged as opened / started again (via "page_shown").
  const pageState = useRef({ selected, draft, snapshot, log: actions.log, actions });
  useEffect(() => {
    pageState.current = { selected, draft, snapshot, log: actions.log, actions };
  });
  useEffect(() => {
    if (!sessionId) return;
    let shown = false;
    const enter = () => {
      if (shown) return;
      shown = true;
      const { selected: id, draft: text, snapshot: shot, log } = pageState.current;
      if (id !== null) {
        const who = shot?.participants.find((participant) => participant.id === id);
        panelOpenedAt.current = Date.now();
        log("ks_panel_opened", {
          peer_id: id,
          peer_name: who?.name ?? null,
          role: who?.role ?? null,
          peer_index: who?.peerIndex ?? null,
          from: "page_shown",
          auto_paused: false,
        });
      }
      if (text.length > 0) {
        const context = shot?.status === "waiting_user" ? "invited" : "free";
        typing.current = { context, maxChars: text.length };
        log("input_started", { context, via: "page_shown" });
      }
    };
    const leave = () => {
      if (!shown) return;
      shown = false;
      const { selected: id, log } = pageState.current;
      const openedAt = panelOpenedAt.current;
      if (id !== null) {
        log("ks_panel_closed", {
          peer_id: id,
          open_s: openedAt === null ? null : (Date.now() - openedAt) / 1000,
          via: "page_left",
        });
      }
      panelOpenedAt.current = null;
      const current = typing.current;
      if (current) log("input_abandoned", { context: current.context, max_chars: current.maxChars, via: "page_left" });
      typing.current = null;
    };
    const onPageShow = (event: PageTransitionEvent) => {
      if (event.persisted) enter(); // back from the browser's page cache with the same state
    };
    enter();
    window.addEventListener("pagehide", leave);
    window.addEventListener("pageshow", onPageShow);
    return () => {
      window.removeEventListener("pagehide", leave);
      window.removeEventListener("pageshow", onPageShow);
      leave();
    };
  }, [sessionId]);

  const phase = snapshot?.phase ?? null;
  const status = snapshot?.status ?? null;
  // The server names the tutor "Tutor" in every language: show it in the discussion's language.
  const tutorName = discussionT("tutor");
  const messages = snapshot
    ? snapshot.messages
        .filter((message) => message.channel === "discussion")
        .map((message) => (message.role === "tutor" ? { ...message, speakerName: tutorName } : message))
    : [];
  const activeTurn = snapshot?.activeTurn?.channel === "discussion" ? snapshot.activeTurn : null;
  const active = activeTurn?.role === "tutor" ? { ...activeTurn, speakerName: tutorName } : activeTurn;
  const messageCount = messages.length;
  const activeText = active?.text ?? null;

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "nearest" });
  }, [messageCount, activeText]);

  // A session that is still being set up belongs on the start page.
  useEffect(() => {
    if (sessionId && (phase === "init" || phase === "building" || phase === "ready")) {
      router.replace(`/?session=${encodeURIComponent(sessionId)}`);
    }
  }, [phase, sessionId, router]);

  // The classroom guide: opens by itself in the first discussion this browser shows, and from its "?" button.
  // The discussion is paused while it is open (usage log: paused / resumed with cause "tutorial"): as soon as
  // it runs, since a page that was just opened may still be in the pause of the previous page's disconnect.
  const [guide, setGuide] = useState<{ first: boolean } | null>(null);
  const [guideChecked, setGuideChecked] = useState(false);
  const guideHandled = useRef<typeof guide>(null);
  const guideShownAt = useRef<number | null>(null);
  const guidePaused = useRef(false);
  useEffect(() => {
    if (!guide || guideHandled.current === guide) return; // also when Next shows the hidden page again
    guideHandled.current = guide;
    guideShownAt.current = Date.now();
    guidePaused.current = false;
    markGuideSeen();
    pageState.current.log("tutorial_shown", { first: guide.first });
  }, [guide]);
  useEffect(() => {
    if (!guide || guidePaused.current || status !== "running" || connection !== "open") return;
    guidePaused.current = true;
    pageState.current.actions.pause("tutorial");
  }, [guide, status, connection]);

  // Leaving without "End discussion": ask first, then point at the button.
  const [endReminder, setEndReminder] = useState<number | null>(null);
  useLeaveWarning(phase === "discussion", t("leaveConfirm"), () => setEndReminder((n) => (n ?? 0) + 1));
  useEffect(() => {
    if (endReminder === null) return;
    const timer = window.setTimeout(() => setEndReminder(null), 8000);
    return () => window.clearTimeout(timer);
  }, [endReminder]);

  // Whatever had already changed when the page opened is not news.
  if (snapshot && seen === null) setSeen(latestVersions(snapshot));
  if (phase === "discussion" && sessionId && sawDiscussionIn !== sessionId) setSawDiscussionIn(sessionId);
  if (!guideChecked && hydrated && phase === "discussion") {
    setGuideChecked(true);
    if (!guideSeen()) setGuide({ first: true });
  }

  if (sessionId === null || (sessionId && !snapshot && connection === "closed")) {
    return (
      <Screen>
        <Navbar />
        <Fallback>
          <ChatEmptyState>
            {sessionId === null ? t("noSession") : t("openError")}
          </ChatEmptyState>
          <ButtonLink href="/">{t("startLearningLink")}</ButtonLink>
        </Fallback>
      </Screen>
    );
  }

  const participants = (snapshot?.participants ?? []).map((participant) =>
    participant.role === "tutor" ? { ...participant, name: tutorName } : participant,
  );
  const person = participants.find((participant) => participant.id === selected) ?? null;
  const versions = person && snapshot ? snapshot.states[person.id] : undefined;
  const pace = snapshot?.pace ?? null;

  const ended = phase === "ended";
  const waiting = status === "waiting_user";
  const awaiting = phase === "discussion" && status === "awaiting_message";
  const running = phase === "discussion" && status === "running" && connection === "open";
  const goal = snapshot?.focus ?? snapshot?.topic ?? "…";

  const canHoldForTyping = running && pace?.auto === true;

  function updateTyping(value: string) {
    if (composing.current || value.trim()) {
      if (canHoldForTyping && !continueWhileEditing.current) actions.setTyping(true);
    } else {
      continueWhileEditing.current = false;
      if (typingHeld) actions.setTyping(false);
    }
  }

  const versionOf = (id: string) => {
    const all = snapshot?.states[id];
    return all?.[all.length - 1]?.version ?? 0;
  };

  const setPref = (change: Partial<Prefs>) => {
    const next = { ...prefs, ...change };
    setPrefs(next);
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify(next));
    } catch {
      // storage unavailable: the choice lasts until the page is closed
    }
    actions.track("prefs.change", change);
  };

  const openPanel = (id: string, from: "list" | "message") => {
    setSeen({ ...(seen ?? {}), ...(selected ? { [selected]: versionOf(selected) } : {}), [id]: versionOf(id) });
    const shown = snapshot?.participants.find((participant) => participant.id === id); // the server's name, for the log
    const about = {
      peer_id: id,
      peer_name: shown?.name ?? null,
      role: shown?.role ?? null,
      peer_index: shown?.peerIndex ?? null,
      from,
    };
    if (selected === null) {
      panelOpenedAt.current = Date.now();
      actions.log("ks_panel_opened", { ...about, auto_paused: prefs.pauseOnPanel && running });
    } else if (selected !== id) {
      actions.log("ks_panel_peer_switched", { from_peer_id: selected, ...about });
    }
    setSelected(id);
    setPanelOpen(true);
    actions.track("panel.open", { agentId: id, from });
    if (prefs.pauseOnPanel && running) actions.pause();
  };

  const closePanel = () => {
    if (selected) {
      setSeen((previous) => ({ ...previous, [selected]: versionOf(selected) }));
      const openedAt = panelOpenedAt.current;
      actions.log("ks_panel_closed", { peer_id: selected, open_s: openedAt === null ? null : (Date.now() - openedAt) / 1000 });
    }
    panelOpenedAt.current = null;
    setSelected(null);
    setPanelOpen(false);
  };

  // input_started when the message box gets its first character, input_abandoned when it is emptied
  // without sending. Sending is not abandoning: onSubmit forgets the draft first.
  const changeDraft = (next: string) => {
    const current = typing.current;
    if (!current && next.length > 0) {
      const context = waiting ? "invited" : "free";
      typing.current = { context, maxChars: next.length };
      actions.log("input_started", { context });
    } else if (current) {
      current.maxChars = Math.max(current.maxChars, next.length);
      if (next.length === 0) {
        actions.log("input_abandoned", { context: current.context, max_chars: current.maxChars });
        typing.current = null;
      }
    }
    setDraft(next);
  };

  const record = hydrated && sessionId ? readSurveyRecord(sessionId) : {};
  const round = snapshot?.reopens ?? 0;
  const surveyKey = sessionId ? `${sessionId}#${round}` : null;
  const askSurvey =
    ended &&
    surveyClosedFor !== surveyKey &&
    lastPostRound(record) < round &&
    (sawDiscussionIn === sessionId || record.pre !== undefined);
  const finishSurvey = (post: "answered" | "skipped") => {
    if (sessionId) writeSurveyRecord(sessionId, { post, postRound: round });
    setSurveyClosedFor(surveyKey);
  };
  const submitSurvey = (answers: PostSurveyAnswers) => {
    actions.log("post_survey", { ...answers, round });
    finishSurvey("answered");
  };
  const skipSurvey = (via: "button" | "escape") => {
    actions.log("post_survey_skipped", { via, round });
    finishSurvey("skipped");
  };

  // The panel is the rightmost column: its width is the distance from the pointer to the classroom's right edge.
  const panelWidth = hydrated ? (dragWidth ?? prefs.panelWidth) : null;
  const limitWidth = (width: number) =>
    Math.round(Math.min(Math.max(width, PANEL_MIN), (window.innerWidth * PANEL_MAX_VW) / 100));
  const widthAt = (clientX: number) =>
    limitWidth((classroom.current?.getBoundingClientRect().right ?? window.innerWidth) - clientX);
  const startDrag = (event: PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    setDragWidth(widthAt(event.clientX));
  };
  const drag = (event: PointerEvent<HTMLDivElement>) => {
    if (dragWidth !== null) setDragWidth(widthAt(event.clientX));
  };
  const endDrag = () => {
    if (dragWidth === null) return;
    setPref({ panelWidth: dragWidth });
    setDragWidth(null);
  };
  const nudgePanel = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const width = panel.current?.getBoundingClientRect().width ?? 300;
    setPref({ panelWidth: limitWidth(width + (event.key === "ArrowLeft" ? PANEL_STEP : -PANEL_STEP)) });
  };

  const openGuide = () => setGuide({ first: false });
  // "resume": the guide's own "Resume discussion", which starts the discussion whoever paused it. Otherwise the
  // discussion goes on only if the guide paused it.
  const closeGuide = (via: "resume" | "escape" | "click") => {
    if (!guide) return;
    const shownAt = guideShownAt.current;
    const paused = guidePaused.current;
    actions.log("tutorial_closed", {
      via, shown_s: shownAt === null ? null : (Date.now() - shownAt) / 1000, paused,
    });
    if (via === "resume") actions.resume(paused ? "tutorial" : undefined);
    else if (paused && status === "paused") actions.resume("tutorial");
    guidePaused.current = false;
    setGuide(null);
  };

  // "Updated after turn N" in the panel leads to the message that caused the change.
  const jumpTo = (turnId: string | null) => {
    if (!turnId) return;
    document.getElementById(`turn-${turnId}`)?.scrollIntoView({ block: "center", behavior: "smooth" });
    setFlash(turnId);
    window.setTimeout(() => setFlash((shown) => (shown === turnId ? null : shown)), 2500);
    actions.track("state.jump", { turnId });
  };

  return (
    <Screen>
      <Navbar compact>
        <Goal>
          <h1>{t("learningGoal")}</h1>
          <p title={goal}>{goal}</p>
          {snapshot && (
            <div>
              <Button
                variant="ghost"
                aria-haspopup="dialog"
                aria-label={t("guideOpen")}
                title={t("guideOpen")}
                onClick={openGuide}
              >
                <CircleHelp size={16} aria-hidden="true" />
              </Button>
              {phase === "discussion" ? (
                <EndDiscussionButton disabled={connection !== "open"} onEnd={actions.end} reminder={endReminder} />
              ) : null}
            </div>
          )}
        </Goal>
      </Navbar>
      <ClassroomGuide open={guide !== null} first={guide?.first ?? false} onClose={closeGuide} />
      <Classroom
        ref={classroom}
        $panelOpen={panelOpen}
        style={panelWidth ? ({ "--panel-width": `${panelWidth}px` } as CSSProperties) : undefined}
      >
        <ChatParticipants
          participants={participants}
          selected={selected}
          seen={seen}
          versionOf={versionOf}
          onSelect={(id) => openPanel(id, "list")}
        />
        <ChatConversation
          messages={messages}
          active={active}
          snapshot={snapshot}
          flash={flash}
          bottom={bottom}
          errorMessage={error ? errorText(error, t) : undefined}
          draft={draft}
          waiting={waiting}
          canSend={Boolean(snapshot) && !ended && connection === "open"}
          onOpenUnderstanding={(id) => openPanel(id, "message")}
          typingHeld={typingHeld}
          onContinue={() => {
            if (actions.setTyping(false, true)) continueWhileEditing.current = true;
          }}
          onDraftChange={(value) => {
            changeDraft(value);
            updateTyping(value);
          }}
          onCompositionStart={() => {
            composing.current = true;
            updateTyping(draft);
          }}
          onCompositionEnd={(value) => {
            composing.current = false;
            updateTyping(value);
          }}
          onSubmit={() => {
            if (composing.current || !draft.trim()) return;
            if (actions.say(draft.trim())) {
              typing.current = null;
              continueWhileEditing.current = false;
              setDraft("");
            }
          }}
        >
          <DiscussionControls
            phase={phase}
            pace={pace}
            connection={connection}
            hasSnapshot={Boolean(snapshot)}
            hasActiveTurn={Boolean(active)}
            ended={ended}
            waiting={waiting}
            awaiting={awaiting}
            running={running}
            onSetPace={actions.setPace}
            onStep={actions.step}
            onPause={actions.pause}
            onResume={actions.resume}
            onReopen={actions.reopen}
          />
        </ChatConversation>
        {panelOpen ? (
          <Resizer
            role="separator"
            aria-orientation="vertical"
            aria-label={t("resizePanel")}
            title={t("resizePanel")}
            tabIndex={0}
            data-dragging={dragWidth !== null}
            onPointerDown={startDrag}
            onPointerMove={drag}
            onPointerUp={endDrag}
            onPointerCancel={endDrag}
            onDoubleClick={() => setPref({ panelWidth: null })}
            onKeyDown={nudgePanel}
          />
        ) : null}
        <UnderstandingPanel
          panelRef={panel}
          open={panelOpen}
          person={person}
          discussionLanguage={snapshot?.language}
          versions={versions}
          showAccuracy={prefs.showAccuracy}
          pauseOnPanel={prefs.pauseOnPanel}
          onClose={closePanel}
          onJumpTo={jumpTo}
          onShowAccuracyChange={(showAccuracy) => setPref({ showAccuracy })}
          onPauseOnPanelChange={(pauseOnPanel) => setPref({ pauseOnPanel })}
        />
      </Classroom>
      {/* Keyed by round: a reopened and ended again discussion gets an empty form. */}
      <PostSurveyDialog key={surveyKey} open={askSurvey} onSubmit={submitSurvey} onSkip={skipSurvey} />
    </Screen>
  );
}
