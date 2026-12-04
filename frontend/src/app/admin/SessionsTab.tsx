"use client";

import { useI18n } from "@/i18n";
import { useCallback, useMemo, useState } from "react";
import styled from "styled-components";
import { Button } from "@/common/components";
import { adminApi } from "@/lib/csl";
import type { Accuracy, AdminEvent, AdminSessionDetail, AdminSessionRow, Message, StateVersion } from "@/lib/csl";
import {
  Card,
  ErrorText,
  Heading,
  Input,
  Meta,
  Pre,
  Row,
  Table,
  TableWrap,
  dateTime,
  errorMessage,
  usd,
  useAdminLoad,
} from "./ui";

const Split = styled.div`
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;

  @media (min-width: 1100px) {
    grid-template-columns: minmax(0, 5fr) minmax(0, 7fr);
    align-items: start;
  }
`;

// One line per session in the list: a long topic is cut with "…" (the whole topic is in the tooltip and in
// the session view), so that every row keeps the same height.
const TopicLine = styled.div`
  display: flex;
  align-items: baseline;
  gap: 4px;
  max-width: 360px;

  & > span:first-child {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  & > span + span {
    flex-shrink: 0;
  }
`;

const Transcript = styled.ol`
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 0;
  padding: 0;
  list-style: none;
`;

const Line = styled.li<{ $role: Message["role"] }>`
  padding: 10px 12px;
  border-radius: ${({ theme }) => theme.round.sm};
  background: ${({ theme, $role }) =>
    $role === "user"
      ? theme.colors.GREEN[50]
      : $role === "tutor"
        ? theme.colors.BLUE[50]
        : $role === "peer"
          ? theme.colors.GRAY[100]
          : theme.colors.YELLOW[50]};
  font-size: 14px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
`;

const Speaker = styled.div`
  margin-bottom: 4px;
  color: ${({ theme }) => theme.colors.GRAY[500]};
  font-size: 12px;
`;

const Details = styled.details`
  font-size: 13px;

  summary {
    cursor: pointer;
    font-weight: 600;
  }
  ul {
    margin: 6px 0;
    padding-left: 18px;
  }
`;

const MARK: Record<Accuracy, string> = { correct: "○", partial: "△", incorrect: "✕" };
const mark = (accuracy: Accuracy | null) => (accuracy ? `${MARK[accuracy]} ` : "");

function StateHistory({ name, versions }: { name: string; versions: StateVersion[] }) {
  const { t } = useI18n();
  return (
    <Details>
      <summary>
        {name} · {t("versionCount", { count: versions.length })}
      </summary>
      {[...versions].reverse().map((v) => (
        <div key={v.version}>
          <Meta>
            v{v.version}
            {v.turnNumber ? ` · ${t("changedTurn", { turn: v.turnNumber })}` : ` · ${t("initialState")}`} · {dateTime(v.createdAt)}
          </Meta>
          <ul>
            {v.state.beliefs.map((b) => (
              <li key={b.id}>
                {mark(b.accuracy)}
                {b.text}
              </li>
            ))}
            <li>
              {t("explanationLabel")} {mark(v.state.explanationAccuracy)}
              {v.state.explanation}
            </li>
            {v.state.openQuestions.map((q) => (
              <li key={q}>{t("questionLabel")} {q}</li>
            ))}
          </ul>
          {v.changes.length ? (
            <Meta>
              {t("changesLabel")}{" "}
              {v.changes.map((c) => `${c.field} ${c.kind}${c.after ? ` → ${c.after}` : ""}`).join(" / ")}
            </Meta>
          ) : null}
        </div>
      ))}
    </Details>
  );
}

function download(name: string, data: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

function EventLog({ token, sessionId }: { token: string; sessionId: string }) {
  const { t } = useI18n();
  const [events, setEvents] = useState<AdminEvent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [type, setType] = useState("");

  const load = async () => {
    setError(null);
    try {
      setEvents(await adminApi.events(token, sessionId));
    } catch (cause) {
      setError(errorMessage(cause));
    }
  };

  const types = useMemo(() => [...new Set((events ?? []).map((e) => e.type))].sort(), [events]);
  const shown = (events ?? []).filter((e) => !type || e.type === type);

  return (
    <Card>
      <Row>
        <Heading>{t("eventLog")}</Heading>
        <Button variant="ghost" onClick={load}>
          {events ? t("reload") : t("load")}
        </Button>
        {events ? (
          <>
            <select value={type} onChange={(event) => setType(event.target.value)} aria-label={t("eventType")}>
              <option value="">{t("allEvents", { count: events.length })}</option>
              {types.map((t) => (
                <option key={t} value={t}>
                  {t} ({events.filter((e) => e.type === t).length})
                </option>
              ))}
            </select>
            <Button variant="ghost" onClick={() => download(`csl-${sessionId}-events.json`, events)}>
              {t("downloadJson")}
            </Button>
          </>
        ) : null}
      </Row>
      {error ? <ErrorText>{error}</ErrorText> : null}
      {events ? (
        <TableWrap>
          <Table>
            <thead>
              <tr>
                <th className="num">{t("sequence")}</th>
                <th>{t("time")}</th>
                <th>{t("type")}</th>
                <th>{t("data")}</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((e) => (
                <tr key={e.seq}>
                  <td className="num">{e.seq}</td>
                  <td>{dateTime(e.ts)}</td>
                  <td>{e.type}</td>
                  <td className="wrap">
                    <code>{JSON.stringify(e.data)}</code>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        </TableWrap>
      ) : null}
    </Card>
  );
}

function SessionView({
  token,
  sessionId,
  onDeleted,
}: {
  token: string;
  sessionId: string;
  onDeleted: () => void;
}) {
  const { t } = useI18n();
  const fetcher = useCallback(() => adminApi.session(token, sessionId), [token, sessionId]);
  const { data: detail, error, reload: load } = useAdminLoad<AdminSessionDetail>(fetcher);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const remove = async () => {
    if (!detail) return;
    if (!window.confirm(t("confirmDeleteSession", { topic: detail.snapshot.topic }))) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      await adminApi.deleteSession(token, sessionId);
      onDeleted();
    } catch (cause) {
      setDeleteError(errorMessage(cause));
      setDeleting(false);
    }
  };

  if (error) return <ErrorText>{error}</ErrorText>;
  if (!detail) return <Meta>{t("loading")}</Meta>;

  const s = detail.snapshot;
  const peers = s.participants.filter((p) => p.role === "peer");
  const sections: { title: string; messages: Message[] }[] = [
    { title: t("setupChat"), messages: s.messages.filter((m) => m.channel === "init") },
    { title: t("discussion"), messages: s.messages.filter((m) => m.channel === "discussion") },
  ];

  return (
    <>
      <Card>
        <Row>
          <Heading>{s.topic}</Heading>
          <Button variant="ghost" onClick={load}>
            {t("refresh")}
          </Button>
          <Button variant="ghost" onClick={() => download(`csl-${s.sessionId}.json`, detail)}>
            {t("downloadJson")}
          </Button>
          <Button variant="ghost" onClick={remove} disabled={deleting}>
            {deleting ? t("deletingSession") : t("deleteSession")}
          </Button>
        </Row>
        {deleteError ? <ErrorText>{deleteError}</ErrorText> : null}
        <Meta>
          {s.sessionId} · {s.pipeline || "?"} · {s.phase} / {s.status} · {s.language} {t("startedAt", { date: dateTime(s.createdAt) })} ·{" "}
          {detail.live ? t("inMemoryCopy") : t("storedCopy")}
        </Meta>
        {s.focus ? <Meta>{t("focusLabel")} {s.focus}</Meta> : null}
        {s.participants.length ? (
          <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13 }}>
            {s.participants.map((p) => (
              <li key={p.id}>
                <b>{p.name}</b> ({p.role}) {p.origin ? `— ${p.origin}` : ""} {p.description ? `/ ${p.description}` : ""}
              </li>
            ))}
          </ul>
        ) : null}
      </Card>

      {sections.map(({ title, messages }) =>
        messages.length ? (
          <Card key={title}>
            <Heading>
              {title} ({messages.length})
            </Heading>
            <Transcript>
              {messages.map((m) => (
                <Line key={m.id} $role={m.role}>
                  <Speaker>
                    {m.turnNumber ? `${m.turnNumber}. ` : ""}
                    {m.speakerName} · {dateTime(m.createdAt)}
                    {m.invited ? ` · ${t("invitedExplanation")}` : ""}
                  </Speaker>
                  {m.text}
                </Line>
              ))}
            </Transcript>
          </Card>
        ) : null,
      )}

      {peers.length ? (
        <Card>
          <Heading>{t("stateHistory")}</Heading>
          {peers.map((p) =>
            s.states[p.id] ? <StateHistory key={p.id} name={p.name} versions={s.states[p.id]} /> : null,
          )}
        </Card>
      ) : null}

      <Card>
        <Details>
          <summary>{t("pipelineScratch")}</summary>
          <Pre>{JSON.stringify(detail.scratch, null, 2)}</Pre>
        </Details>
      </Card>

      <EventLog key={sessionId} token={token} sessionId={sessionId} />
    </>
  );
}

export function SessionsTab({ token }: { token: string }) {
  const { t } = useI18n();
  const fetcher = useCallback(() => adminApi.sessions(token), [token]);
  const { data: rows, error, reload: load } = useAdminLoad<AdminSessionRow[]>(fetcher);
  const [selected, setSelected] = useState<string | null>(null);
  const [query, setQuery] = useState("");

  const q = query.trim().toLowerCase();
  const shown = (rows ?? []).filter((r) => !q || r.topic.toLowerCase().includes(q) || r.sessionId.startsWith(q));

  return (
    <Split>
      <Card>
        <Row>
          <Heading>{t("sessions")} {rows ? `(${rows.length})` : ""}</Heading>
          <Button variant="ghost" onClick={load}>
            {t("refresh")}
          </Button>
        </Row>
        <Input value={query} onChange={(event) => setQuery(event.target.value)} placeholder={t("searchSessions")} />
        {error ? <ErrorText>{error}</ErrorText> : null}
        {rows && !rows.length ? <Meta>{t("noAdminSessions")}</Meta> : null}
        {shown.length ? (
          <TableWrap>
            <Table>
              <thead>
                <tr>
                  <th>{t("started")}</th>
                  <th>{t("topic")}</th>
                  <th>{t("phase")}</th>
                  <th>{t("user")}</th>
                  <th>{t("pipeline")}</th>
                  <th className="num">{t("messages")}</th>
                  <th className="num">LLM</th>
                  <th className="num">{t("cost")}</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((r) => (
                  <tr
                    key={r.sessionId}
                    className={`clickable${selected === r.sessionId ? " selected" : ""}`}
                    onClick={() => setSelected(r.sessionId)}
                  >
                    <td>{dateTime(r.createdAt)}</td>
                    <td>
                      <TopicLine title={r.topic}>
                        <span>{r.topic}</span>
                        {r.live ? <span>●</span> : null}
                      </TopicLine>
                    </td>
                    <td>{r.phase ?? "?"}</td>
                    <td>{r.userName ?? "–"}</td>
                    <td>{r.pipeline ?? "–"}</td>
                    <td className="num">{r.messageCount}</td>
                    <td className="num">{r.llmCalls || "–"}</td>
                    <td className="num">{r.llmCalls ? usd(r.cost) : "–"}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </TableWrap>
        ) : null}
        <Meta>{t("inMemory")}</Meta>
      </Card>

      <div style={{ display: "flex", flexDirection: "column", gap: 16, minWidth: 0 }}>
        {selected ? (
          <SessionView
            key={selected}
            token={token}
            sessionId={selected}
            onDeleted={() => {
              setSelected(null);
              load();
            }}
          />
        ) : (
          <Card>
            <Meta>{t("pickSession")}</Meta>
          </Card>
        )}
      </div>
    </Split>
  );
}
