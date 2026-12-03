"use client";

import styled from "styled-components";
import { RatingScale } from "@/common/components";
import { useI18n } from "@/i18n";

const Card = styled.section`
  display: flex;
  flex-direction: column;
  gap: 16px;
  margin-top: 24px;
  padding: 20px;
  border: 1px solid ${({ theme }) => theme.colors.GRAY[200]};
  border-radius: ${({ theme }) => theme.round.md};
  background: ${({ theme }) => theme.colors.WHITE};

  h2 {
    margin: 0;
    font-size: 16px;
  }
`;

const Note = styled.p`
  margin: 0;
  color: ${({ theme }) => theme.colors.GRAY[500]};
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
`;

type PreSurveyProps = {
  topic: string;
  /** The classroom's learning direction, once it is built (in csl-init, the question the setup chat settled on). */
  focus: string | null;
  value: number | null;
  onChange: (value: number) => void;
  /** The answer was confirmed and can no longer be changed (the classroom overview has been shown). */
  locked: boolean;
  /** Say that "Next" confirms the answer (the classroom is ready). */
  confirmHint: boolean;
};

// Asked once the topic is settled (the setup chat is over), before the discussion starts. Required: the
// start button waits for it. The answer can be changed until "Next" confirms it once the classroom is ready;
// only then is the classroom overview (the peers' first ideas) shown. The usage-log notice belongs here.
export function PreSurvey({ topic, focus, value, onChange, locked, confirmHint }: PreSurveyProps) {
  const { t } = useI18n();
  return (
    <Card aria-label={t("surveyPreTitle")}>
      <h2>{t("surveyPreTitle")}</h2>
      {topic ? <Note>{t("surveyTopic", { topic })}</Note> : null}
      {focus ? <Note>{t("learningDirection")}: {focus}</Note> : null}
      <RatingScale
        name="pre-understanding"
        legend={t("surveyUnderstanding")}
        value={value}
        onChange={onChange}
        lowLabel={t("surveyUnderstandingLow")}
        highLabel={t("surveyUnderstandingHigh")}
        disabled={locked}
      />
      <Note>
        {value === null
          ? `${t("surveyAnswerToStart")} `
          : locked
            ? `${t("surveyPreLocked")} `
            : confirmHint
              ? `${t("surveyPreConfirm")} `
              : ""}
        {t("surveyUsageNotice")}
      </Note>
    </Card>
  );
}
