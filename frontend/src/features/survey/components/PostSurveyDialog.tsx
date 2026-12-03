"use client";

import { useEffect, useId, useRef, useState } from "react";
import styled from "styled-components";
import { Button, RatingScale } from "@/common/components";
import { useI18n } from "@/i18n";

const Dialog = styled.dialog`
  box-sizing: border-box;
  width: min(560px, calc(100% - 32px));
  max-height: calc(100dvh - 32px);
  overscroll-behavior: contain;
  padding: 24px;
  border: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
  border-radius: ${({ theme }) => theme.round.md};
  background: ${({ theme }) => theme.colors.WHITE};
  color: ${({ theme }) => theme.colors.GRAY[900]};

  &::backdrop { background: rgb(0 0 0 / 40%); }
  h2 { margin: 0; font-size: 18px; }
`;

const Form = styled.form`
  display: flex;
  flex-direction: column;
  gap: 24px;
  margin-top: 8px;
`;

const Intro = styled.p`
  margin: 0;
  color: ${({ theme }) => theme.colors.GRAY[500]};
  font-size: 14px;
`;

// A free-text answer: the label above its textarea.
const TextAnswer = styled.label`
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 15px;
  font-weight: 600;

  textarea {
    min-height: 80px;
    resize: vertical;
    padding: 10px 12px;
    border: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
    border-radius: ${({ theme }) => theme.round.sm};
    background: ${({ theme }) => theme.colors.WHITE};
    color: ${({ theme }) => theme.colors.GRAY[900]};
    font: inherit;
    font-size: 14px;
    font-weight: 400;
  }
  textarea:focus {
    outline: 2px solid ${({ theme }) => theme.colors.SLATE[600]};
    outline-offset: 1px;
  }
`;

const Actions = styled.div`
  display: flex;
  justify-content: flex-end;
  gap: 8px;
`;

const TEXT_MAX = 2000;

export type PostSurveyAnswers = {
  understanding: number;
  /** The learner's explanation of the topic now, in their own words (optional, may be empty). */
  explanation: string;
  discovered: number;
  reuse: number;
  comment: string;
};

type PostSurveyDialogProps = {
  open: boolean;
  onSubmit: (answers: PostSurveyAnswers) => void;
  onSkip: (via: "button" | "escape") => void;
};

// Shown right after the discussion ends (again after each reopen). Skipping is allowed (and logged).
export function PostSurveyDialog({ open, onSubmit, onSkip }: PostSurveyDialogProps) {
  const { t } = useI18n();
  const titleId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const [understanding, setUnderstanding] = useState<number | null>(null);
  const [explanation, setExplanation] = useState("");
  const [discovered, setDiscovered] = useState<number | null>(null);
  const [reuse, setReuse] = useState<number | null>(null);
  const [comment, setComment] = useState("");

  // Closed again on cleanup: when Next hides the page (the learner went Back) its effects are cleaned up but
  // the element stays, and a modal dialog in a hidden page would still block the page now shown. It reopens
  // when the page is shown again; close() fires "close", not "cancel", so no skip is logged.
  useEffect(() => {
    const element = dialog.current;
    if (!element || !open) return;
    if (!element.open) element.showModal();
    return () => {
      if (element.open) element.close();
    };
  }, [open]);

  const complete = understanding !== null && discovered !== null && reuse !== null;

  return (
    <Dialog
      ref={dialog}
      aria-labelledby={titleId}
      onCancel={(event) => {
        // Escape: a skip. The parent closes the dialog by setting open to false.
        event.preventDefault();
        onSkip("escape");
      }}
    >
      <h2 id={titleId}>{t("surveyPostTitle")}</h2>
      <Form
        onSubmit={(event) => {
          event.preventDefault();
          if (understanding === null || discovered === null || reuse === null) return;
          onSubmit({ understanding, explanation: explanation.trim(), discovered, reuse, comment: comment.trim() });
        }}
      >
        <Intro>{t("surveyPostIntro")}</Intro>
        <RatingScale
          name="post-understanding"
          legend={t("surveyUnderstanding")}
          value={understanding}
          onChange={setUnderstanding}
          lowLabel={t("surveyUnderstandingLow")}
          highLabel={t("surveyUnderstandingHigh")}
        />
        <TextAnswer>
          {t("surveyExplanation")}
          <textarea
            value={explanation}
            maxLength={TEXT_MAX}
            onChange={(event) => setExplanation(event.target.value)}
          />
        </TextAnswer>
        <RatingScale
          name="post-discovered"
          legend={t("surveyDiscovered")}
          value={discovered}
          onChange={setDiscovered}
          lowLabel={t("surveyAgreeLow")}
          highLabel={t("surveyAgreeHigh")}
        />
        <RatingScale
          name="post-reuse"
          legend={t("surveyReuse")}
          value={reuse}
          onChange={setReuse}
          lowLabel={t("surveyAgreeLow")}
          highLabel={t("surveyAgreeHigh")}
        />
        <TextAnswer>
          {t("surveyComment")}
          <textarea
            value={comment}
            maxLength={TEXT_MAX}
            onChange={(event) => setComment(event.target.value)}
          />
        </TextAnswer>
        <Actions>
          <Button variant="ghost" onClick={() => onSkip("button")}>
            {t("surveySkip")}
          </Button>
          <Button type="submit" disabled={!complete}>
            {t("surveySubmit")}
          </Button>
        </Actions>
      </Form>
    </Dialog>
  );
}
