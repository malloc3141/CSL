"use client";

import { useRef } from "react";
import { Flag, Pause, Play, SkipForward } from "lucide-react";
import styled, { css, keyframes } from "styled-components";
import { Button, ButtonLink } from "@/common/components";
import { useI18n } from "@/i18n";
import type { ConnectionState, Pace, Phase, SetPace } from "@/lib/csl";
import { ChatCheckbox } from "./ChatStyles";
import { EndDiscussionDialog } from "./EndDiscussionDialog";

const Controls = styled.div`
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px 16px;
  button { display: inline-flex; align-items: center; gap: 8px; }
`;

const ControlGroup = styled.div<{ $end?: boolean }>`
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-left: ${({ $end }) => $end ? "auto" : "0"};
  font-size: 13px;
`;

const Speed = styled.button<{ $on: boolean }>`
  padding: 6px 8px;
  border: 1px solid ${({ theme, $on }) => $on ? theme.colors.SLATE[600] : theme.colors.GRAY[200]};
  border-radius: ${({ theme }) => theme.round.sm};
  background: ${({ theme, $on }) => $on ? theme.colors.SLATE[600] : theme.colors.WHITE};
  color: ${({ theme, $on }) => $on ? theme.colors.WHITE : theme.colors.GRAY[900]};
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  &:disabled { cursor: not-allowed; opacity: 0.5; }
`;

const Status = styled.span<{ $paused: boolean }>`
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: ${({ theme, $paused }) => $paused ? theme.colors.GRAY[500] : theme.colors.GREEN[700]};
  font-size: 13px;
  font-weight: 600;
  &::before {
    content: "";
    width: 9px;
    height: 9px;
    border-radius: 50%;
    background: currentColor;
  }
`;

// A light accent, so that ending is not mistaken for pause or resume.
const pulse = keyframes`
  0% { box-shadow: 0 0 0 0 rgb(159 18 57 / 45%); }
  100% { box-shadow: 0 0 0 10px rgb(159 18 57 / 0%); }
`;

const EndButton = styled(Button)<{ $remind: boolean }>`
  && {
    border-color: ${({ theme }) => theme.colors.ROSE[200]};
    background: ${({ theme }) => theme.colors.ROSE[50]};
    color: ${({ theme }) => theme.colors.ROSE[900]};
  }
  &&:hover:not(:disabled) { background: ${({ theme }) => theme.colors.ROSE[100]}; }
  ${({ $remind }) => $remind && css`animation: ${pulse} 1s ease-out 3;`}
`;

const Reminder = styled.p`
  flex-basis: 100%;
  margin: 0;
  color: ${({ theme }) => theme.colors.ROSE[900]};
  font-size: 13px;
  font-weight: 600;
  text-align: right;
`;

const SPEEDS = [0.5, 1, 1.5, 2];

type DiscussionControlsProps = {
  phase: Phase | null;
  pace: Pace | null;
  connection: ConnectionState;
  hasSnapshot: boolean;
  hasActiveTurn: boolean;
  ended: boolean;
  waiting: boolean;
  /** Reopened after the agents had ended it: it goes on when the learner sends a message. */
  awaiting: boolean;
  running: boolean;
  onSetPace: (pace: SetPace) => void;
  onStep: () => void;
  onPause: () => void;
  onResume: () => void;
  onEnd: () => void;
  onReopen: () => void;
  /** Set (a new value each time) when the learner tried to leave without ending: point at the end button. */
  endReminder: number | null;
};

export function DiscussionControls({
  phase, pace, connection, hasSnapshot, hasActiveTurn, ended, waiting, awaiting, running,
  onSetPace, onStep, onPause, onResume, onEnd, onReopen, endReminder,
}: DiscussionControlsProps) {
  const { t } = useI18n();
  const endDialog = useRef<HTMLDialogElement>(null);
  const statusLabel = !hasSnapshot
    ? t("opening")
    : ended
      ? t("finished")
      : connection !== "open"
        ? t("reconnecting")
        : awaiting
          ? t("sendToContinue")
          : waiting
            ? t("waitingExplanation")
            : running
              ? pace && !pace.auto && !hasActiveTurn
                ? t("nextToContinue")
                : t("inProgress")
              : phase === "ready"
                ? t("starting")
                : t("paused");

  return (
    <Controls>
      {phase === "discussion" && pace ? (
        <ControlGroup role="group" aria-label={t("pace")} data-guide="controls">
          <ChatCheckbox title={t("autoAdvanceHint")}>
            <input
              type="checkbox"
              checked={pace.auto}
              onChange={(event) => onSetPace({ auto: event.target.checked })}
            />
            {t("autoAdvance")}
          </ChatCheckbox>
          {SPEEDS.map((speed) => (
            <Speed
              key={speed}
              type="button"
              $on={pace.speed === speed}
              aria-pressed={pace.speed === speed}
              disabled={!pace.auto}
              title={t("speedHint")}
              onClick={() => onSetPace({ speed })}
            >
              {speed}×
            </Speed>
          ))}
          <Button variant="ghost" disabled={connection !== "open" || awaiting} onClick={onStep}>
            {t("nextMessage")}
            <SkipForward size={16} aria-hidden="true" />
          </Button>
        </ControlGroup>
      ) : null}
      <ControlGroup $end>
        <Status $paused={!running} role="status">
          {statusLabel}
        </Status>
        {ended ? (
          <>
            <Button variant="ghost" disabled={connection !== "open"} onClick={onReopen}>
              {t("continueDiscussion")}
              <Play size={16} aria-hidden="true" />
            </Button>
            <ButtonLink variant="ghost" href="/">
              {t("newSession")}
            </ButtonLink>
          </>
        ) : awaiting ? null : running ? (
          <Button variant="ghost" data-guide="controls" onClick={onPause}>
            {t("pauseDiscussion")}
            <Pause size={16} aria-hidden="true" />
          </Button>
        ) : (
          <Button
            variant="ghost"
            data-guide="controls"
            disabled={!hasSnapshot || connection !== "open"}
            onClick={onResume}
          >
            {waiting ? t("skipForNow") : t("resumeDiscussion")}
            {waiting ? <SkipForward size={16} aria-hidden="true" /> : <Play size={16} aria-hidden="true" />}
          </Button>
        )}
        {phase === "discussion" ? (
          <EndButton
            key={endReminder ?? "end"}
            data-guide="end"
            variant="ghost"
            aria-haspopup="dialog"
            disabled={connection !== "open"}
            $remind={endReminder !== null}
            onClick={() => endDialog.current?.showModal()}
          >
            {t("endDiscussion")}
            <Flag size={16} aria-hidden="true" />
          </EndButton>
        ) : null}
      </ControlGroup>
      {phase === "discussion" && endReminder !== null ? <Reminder role="status">{t("endReminder")}</Reminder> : null}
      <EndDiscussionDialog dialogRef={endDialog} onConfirm={onEnd} />
    </Controls>
  );
}
