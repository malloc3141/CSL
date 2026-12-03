"use client";

import { useRef } from "react";
import { Flag } from "lucide-react";
import styled, { css, keyframes } from "styled-components";
import { Button } from "@/common/components";
import { useI18n } from "@/i18n";
import { EndDiscussionDialog } from "./EndDiscussionDialog";

// "End discussion", in the classroom's top bar. A light rose accent, so that ending is not mistaken for pause or
// resume. When the learner tried to leave without ending, it pulses and says so in a bubble underneath.

const pulse = keyframes`
  0% { box-shadow: 0 0 0 0 rgb(159 18 57 / 45%); }
  100% { box-shadow: 0 0 0 10px rgb(159 18 57 / 0%); }
`;

const Wrap = styled.div`
  position: relative;
  display: inline-flex;
`;

const EndButton = styled(Button)<{ $remind: boolean }>`
  && {
    gap: 6px;
    border-color: ${({ theme }) => theme.colors.ROSE[200]};
    background: ${({ theme }) => theme.colors.ROSE[50]};
    color: ${({ theme }) => theme.colors.ROSE[900]};
  }
  &&:hover:not(:disabled) { background: ${({ theme }) => theme.colors.ROSE[100]}; }
  ${({ $remind }) => $remind && css`animation: ${pulse} 1s ease-out 3;`}
`;

const Reminder = styled.p`
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  z-index: 2;
  width: max-content;
  max-width: min(320px, calc(100vw - 32px));
  margin: 0;
  padding: 8px 12px;
  border: 1px solid ${({ theme }) => theme.colors.ROSE[200]};
  border-radius: ${({ theme }) => theme.round.sm};
  background: ${({ theme }) => theme.colors.ROSE[50]};
  box-shadow: 0 4px 16px rgb(0 0 0 / 12%);
  color: ${({ theme }) => theme.colors.ROSE[900]};
  font-size: 13px;
  font-weight: 600;
`;

type EndDiscussionButtonProps = {
  disabled: boolean;
  onEnd: () => void;
  /** Set (a new value each time) when the learner tried to leave without ending: point at the button. */
  reminder: number | null;
};

export function EndDiscussionButton({ disabled, onEnd, reminder }: EndDiscussionButtonProps) {
  const { t } = useI18n();
  const dialog = useRef<HTMLDialogElement>(null);
  return (
    <Wrap>
      <EndButton
        key={reminder ?? "end"}
        variant="ghost"
        data-guide="end"
        aria-haspopup="dialog"
        disabled={disabled}
        $remind={reminder !== null}
        onClick={() => dialog.current?.showModal()}
      >
        {t("endDiscussion")}
        <Flag size={16} aria-hidden="true" />
      </EndButton>
      {reminder !== null ? <Reminder role="status">{t("endReminder")}</Reminder> : null}
      <EndDiscussionDialog dialogRef={dialog} onConfirm={onEnd} />
    </Wrap>
  );
}
