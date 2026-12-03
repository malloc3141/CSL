"use client";

// Pre and post survey answers of the user study, one row per session of the usage log
// (GET /api/admin/surveys; the full per-session report is backend/scripts/usage_report.py).

import { useCallback } from "react";
import styled from "styled-components";
import { Button } from "@/common/components";
import { useI18n } from "@/i18n";
import { adminApi } from "@/lib/csl";
import type { AdminSurveyRow } from "@/lib/csl";
import { Card, ErrorText, Grid, Heading, Meta, Row, Stat, Table, TableWrap, dateTime, useAdminLoad } from "./ui";

const TextCell = styled.td<{ $min?: number }>`
  min-width: ${({ $min }) => $min ?? 220}px;
  max-width: 420px;
  white-space: pre-wrap !important;
  word-break: break-word;
`;

function average(values: (number | null)[]): string {
  const found = values.filter((v): v is number => v != null);
  return found.length ? (found.reduce((sum, v) => sum + v, 0) / found.length).toFixed(2) : "–";
}

const score = (value: number | null) => (value == null ? "–" : String(value));

export function SurveysTab({ token }: { token: string }) {
  const { t } = useI18n();
  const fetcher = useCallback(() => adminApi.surveys(token), [token]);
  const { data, error, loading, reload } = useAdminLoad(fetcher);
  const rows: AdminSurveyRow[] = data ?? [];

  const pre = rows.filter((r) => r.preUnderstanding != null);
  const post = rows.filter((r) => r.postAnswered);
  const both = post.filter((r) => r.preUnderstanding != null && r.postUnderstanding != null);
  const skipped = rows.filter((r) => r.postSkipped).length;

  const status = (row: AdminSurveyRow) => {
    if (row.postAnswered) return row.postRounds > 1 ? t("surveyAnsweredTimes", { count: row.postRounds }) : t("surveyAnswered");
    if (row.postSkipped) return t("surveySkipped");
    return row.endReason ? t("surveyNotAnswered") : t("surveyNotEnded");
  };

  return (
    <>
      <Row>
        <Button variant="ghost" onClick={reload} disabled={loading}>
          {loading ? t("loading") : t("refresh")}
        </Button>
        {error ? <ErrorText>{error}</ErrorText> : null}
      </Row>

      <Card>
        <Heading>{t("surveySummary")}</Heading>
        <Grid>
          <Stat label={t("sessions")} value={String(rows.length)} />
          <Stat label={t("surveyPreAnswered")} value={String(pre.length)} />
          <Stat
            label={t("surveyPostAnswered")}
            value={String(post.length)}
            hint={skipped ? t("surveySkippedCount", { count: skipped }) : undefined}
          />
          <Stat
            label={t("surveyUnderstandingChange")}
            value={`${average(both.map((r) => r.preUnderstanding))} → ${average(both.map((r) => r.postUnderstanding))}`}
            hint={t("surveyBothCount", { count: both.length })}
          />
          <Stat label={t("surveyDiscoveredShort")} value={average(post.map((r) => r.postDiscovered))} />
          <Stat label={t("surveyReuseShort")} value={average(post.map((r) => r.postReuse))} />
        </Grid>
        <Meta>{t("surveyAdminNote")}</Meta>
      </Card>

      <Card>
        <Heading>{t("surveyAnswers")}</Heading>
        {rows.length === 0 ? (
          <Meta>{loading ? t("loading") : t("noSurveys")}</Meta>
        ) : (
          <TableWrap>
            <Table>
              <thead>
                <tr>
                  <th>{t("started")}</th>
                  <th>{t("user")}</th>
                  <th>{t("topic")}</th>
                  <th>{t("pipeline")}</th>
                  <th className="num">{t("surveyBefore")}</th>
                  <th className="num">{t("surveyAfter")}</th>
                  <th className="num">{t("surveyDiscoveredShort")}</th>
                  <th className="num">{t("surveyReuseShort")}</th>
                  <th>{t("surveyPostColumn")}</th>
                  <th>{t("surveyExplanationShort")}</th>
                  <th>{t("surveyCommentShort")}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.sessionId}>
                    <td title={row.sessionId}>{dateTime(row.startedAt)}</td>
                    <td>{row.nickname ?? "–"}</td>
                    <TextCell $min={160}>{row.topic ?? "–"}</TextCell>
                    <td>{row.pipeline ?? "–"}</td>
                    <td className="num">{score(row.preUnderstanding)}</td>
                    <td className="num">{score(row.postUnderstanding)}</td>
                    <td className="num">{score(row.postDiscovered)}</td>
                    <td className="num">{score(row.postReuse)}</td>
                    <td>{status(row)}</td>
                    <TextCell>{row.postExplanation || "–"}</TextCell>
                    <TextCell>{row.postComment || "–"}</TextCell>
                  </tr>
                ))}
              </tbody>
            </Table>
          </TableWrap>
        )}
      </Card>
    </>
  );
}
