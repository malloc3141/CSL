"""One CSV row per session from the usage log, for the user-study report.

The log is the table `usage_events` (event catalogue: docs/USAGE_LOG.md). This script only reads it.

    uv run python scripts/usage_report.py --db data/csl.db --exclude 팀원1 팀원2 -o usage.csv
    uv run python scripts/usage_report.py --db copy.db --exclude-file team.txt --skip-anonymous \\
        --since 2026-12-01 --until 2026-12-14 -o usage.csv

Options
    --db PATH            the SQLite file, opened read-only (default data/csl.db). On the live server, copy the
                         database first (docs/USAGE_LOG.md) and run the script on the copy.
    --exclude NICK ...   nicknames to leave out, e.g. team members' test sessions (the flag can be repeated)
    --exclude-file FILE  more nicknames, one per line (blank lines and lines starting with # are ignored).
                         UTF-8 (with or without a BOM) or UTF-16 with a BOM; a file in neither is read as cp949
                         (Korean Windows "ANSI", e.g. old Notepad), with a note on stderr.
    --skip-anonymous     leave out sessions without a nickname (created without signing in)
    --since / --until    YYYY-MM-DD, inclusive, compared with the local date of the session_start event
    --raw-text           write the free-text cells exactly as recorded. By default a nickname, topic, focus,
                         post_explanation, post_comment or panel_views_by_name that starts with = + - @ (or a
                         tab or carriage return) gets a leading ' so that Excel shows it as text instead of
                         reading it as a formula ("- 좋았던 점", "+1", "-40도와 ..."). Ids and numbers are never
                         changed. Pass --raw-text when the CSV is read by pandas or R rather than opened in Excel.
    -o FILE              where to write the CSV (stdout if omitted)

Nicknames are compared the way app/users.py compares them: Unicode NFKC, inner whitespace collapsed, case
ignored ("ＭｉｎＳｕ  KIM" excludes "minsu kim"). "Local" means the time zone of the machine that runs the
script; on a server in UTC, prefix the command with TZ=Asia/Seoul. The CSV is UTF-8 with a BOM so that Excel
shows Korean correctly. A one-line summary (sessions written, sessions excluded) goes to stderr.

Reading the database. A copy in WAL mode that nobody has open (no -wal or -shm file next to it, as after
`sqlite3 csl.db ".backup copy.db"`) is opened as immutable, so nothing is written next to it and a read-only
directory works. Otherwise it is opened with mode=ro, which reads committed data still in the -wal file but,
for a WAL database, needs to write the -shm file; if that fails, the script stops with a hint to make a copy.

A session is reported only if it has a session_start event: sessions from before the usage log have none.
Rows are ordered by start time. If one session cannot be summarized, a warning goes to stderr and the other
sessions are still written. Text that is not valid UTF-8 in the database is read with U+FFFD in place of the
bad bytes; a lone surrogate in a payload (only possible if another tool wrote the row) is written as "?".

Conventions
-----------
- Times are in seconds; numbers are rounded to 3 decimals. An empty cell means "cannot be computed" (no data
  for it). Counts are never empty: 0 means none.
- Events are sorted by (server_ts, id). Exact duplicates are dropped: a browser event with the same type,
  client_ts, turn_index and payload as an earlier one (a resend after a reconnect), or a server event with the
  same type, server_ts, turn_index and payload. An event whose payload is not a JSON object is skipped. A
  missing or null payload key only leaves out that event from the measures that need the key; so does an id
  (message_id, turn_id) that is not a non-empty string.
- Clocks. server_ts and the *_at payload fields are on the server clock. Browser events (client_ts set) are on
  the browser's clock. OFFSET = median(server_ts - client_ts) over the session's browser events; a browser time
  t is t + OFFSET on the server clock. A duration between two browser events uses client_ts directly.
- Ends. A session_end with reason "completed" (the agents or the turn limit) or "user_ended" (the learner's
  "end discussion" button; rows from before that reason existed say "left" with end_reason "user") ended the
  discussion in the app; one with reason "left" is a leave. An ended discussion can be opened again
  (session_reopened), so a session can end more than once. ENDED TIME: every span from such an end to the next
  session_reopened; the learner was answering the survey or away, not in the discussion.
- END, the session end time: server_ts of the last end in the app with no session_reopened after it; else, if
  the last session_end is a leave with neither a session_reopened nor a session_resumed (the learner came back)
  after it, its payload.disconnected_at (its server_ts if disconnected_at is missing); else the latest server_ts
  in the session. Intervals still open at END (pause, hidden tab, open panel) are closed at END, and every
  interval is cut at END.
- During the session: an event at most END_GRACE_S (2 s, for clock-offset noise) after END; a browser event is
  placed by its client time on the server clock. Counts of the learner's behaviour (tab_hidden_count,
  input_abandoned_count, error_count, reconnect_count) only take events during the session: a tab left open
  on a finished session keeps logging. The surveys come after END and are always taken.
- Page events. The classroom page logs ks_panel_closed and input_abandoned with via "page_left" when it
  unloads or is left with the panel open or a draft unsent, and ks_panel_opened (from "page_shown") and
  input_started (via "page_shown") when it is shown again with them. These keep the panel time right but are
  not the learner's actions: they are left out of panel_open_count, the panel_views_* counts,
  messages_within_30s_of_panel_close and input_abandoned_count.
- DISCUSSION START: server_ts of the first phase_changed with to = "discussion".
- Turns are the turn_displayed events (one per message_id), numbered by payload.turn_number (the turn_index
  column if that is missing). An agent turn has role != "user" (tutor or peer). commit_N is the server_ts of
  the turn_displayed of turn N.
- Pause intervals: from a paused event to the next resumed event (server_ts), any cause, but cut short when
  the learner pressed "next message" during the pause, or the discussion ended: they end at the first
  step_requested after the paused event or at an end in the app, whichever comes first (a reopen goes on
  running), and a paused with cause "step" ends where it starts (length 0). "Next" works while paused and leaves
  the status paused (in manual mode, passing on an invitation with "next" pauses until resume, a message or
  the next invitation), so the learner is stepping through turns, not holding the discussion, from then on.
  A paused event while already paused does not start another one. A paused with cause "restore" is logged
  when the session is restored after the server stopped, so it starts earlier: when the browser's socket
  dropped (client_ts - offline_s of the first socket_reconnect at most 120 s after it, on the server clock),
  or, without one, at the session's previous event (a lower bound of the stop).
- Typing holds: from typing_hold_started to the next typing_hold_ended (server_ts). While the learner types a
  message (auto-advance on), no agent message starts; the server logs the hold as ended when the discussion
  ends and as started again if it is still on at a reopen. A typing_hold_started while one is open does not
  start another; one still open at END is closed at END.
- Hidden intervals: from tab_hidden to the next tab_visible, taken in client_ts order. A tab_hidden while
  already hidden does not start another one. Every page logs its visibility once when it mounts (payload
  initial: true), so a tab_hidden logged by a page that was reloaded or left is closed when the next page
  opens.

Columns
-------
session_id                  the session.
nickname                    the signed-in learner's nickname as typed (first non-empty in the session); empty
                            for a session without a user.
topic                       session_start.topic (as the learner typed it).
focus                       focus of the last pre_survey: the classroom's learning direction, shown with the
                            question when the learner confirmed the rating (in csl-init, the question the setup
                            chat settled on); empty if none.
pipeline                    session_start.pipeline (mock, baseline, csl, csl-shorten, csl-init, ...).
language                    session_start.language.
started_at                  session_start server_ts as local time "YYYY-MM-DD HH:MM:SS".
session_duration_s          END - session_start server_ts.
discussion_duration_s       END - DISCUSSION START, minus the ended time in between; empty if the discussion never
                            started.
total_turns                 highest turn_number among the turns (agent and learner messages); 0 if none.
agent_turns                 number of turns with role != "user".
user_turns                  number of turns with role "user" (the learner's messages).
completed                   1 if END is an end in the app (the agents, the turn limit or the learner's end
                            button; see Conventions), else 0 (the learner left, possibly after a reopen).
end_reason                  for a completed session, end_reason of that session_end: completed (the agents
                            closed it), turn_limit, or user (the end button); "completed" if it is null. Else
                            "left" if END is a leave; else "left_unlogged": the learner went away without a
                            logged leave (the server restarted within the 20 s grace period, or the tab was
                            closed while the server was down; docs/USAGE_LOG.md).
left_turn                   if completed is 0: for "left", the turn_index of that session_end (number of
                            discussion messages shown when the learner left); for "left_unlogged",
                            total_turns. Empty for a completed session.
left_count                  number of leaves (session_end that is not an end in the app; leaving, coming back
                            and leaving again counts 2).
reopen_count                session_reopened events (the ended discussion was opened again).
ended_count                 ends in the app (session_end completed or user_ended). completed describes how the
                            session finished; ended_count > 0 says the learner got to an end at least once, also
                            when they reopened afterwards and then left (completed 0, end_reason left).
avg_dwell_s                 average dwell time per turn (턴당 평균 체류 시간): the mean dwell over the reading
                            intervals. A reading interval is a pair of consecutive turns N, N+1 (turn_number
                            differs by exactly 1) that are both agent turns, where turn N did not invite the
                            learner (no tutor_invite_shown whose turn_id is the message_id of N). Its span is
                            [commit_N, commit_N+1]. Dwell = length of the span minus the length of the UNION of
                            these intervals inside it: (a) the wait for the model, [gate_open_at, committed_at]
                            of the committed turn_generation of N+1 (turn_id = message_id of N+1), when both are
                            set; (b) every pause interval, any cause (cut at the first "next message" during it,
                            see Conventions); (c) every hidden interval (on the server clock); (d) every
                            attempt that did not commit, [gate_open_at, server_ts] of each turn_generation with
                            another outcome and gate_open_at set (the typing indicator showed until it failed);
                            (e) every absence, [server_ts - away_s, server_ts] of each session_resumed (away
                            for longer than the 20 s grace period; a shorter absence while already paused, e.g.
                            a reload after "next", is not subtracted); (f) every socket outage, [t - offline_s, t]
                            of each socket_reconnect with t its client_ts on the server clock (a network drop or
                            a server restart; when the status was running these are also pauses); (g) the ended
                            time (a pair of turns on both sides of an end and its reopen); (h) every typing hold
                            (the learner was writing a message and no agent message could start). Overlaps are
                            subtracted once. Dwell is clamped at >= 0. Empty if there is no reading interval.
dwell_intervals             number of reading intervals.
avg_dwell_per_char_s        mean of dwell_N / chars_N over the reading intervals, chars_N from the
                            turn_displayed of N (intervals with chars missing or 0 are skipped).
dwell_per_char_late_early_ratio
                            the per-char values above in turn order, n of them: mean of the last n//2 divided
                            by the mean of the first n//2 (the middle value is dropped when n is odd). Above 1:
                            the learner spent longer per character later in the discussion. Empty if n < 2 or
                            the first mean is 0.
avg_llm_wait_s              mean over committed turn_generation events of max(0, first_text_at - gate_open_at),
                            where both are set: how long the learner waited for text once the reading gap ran
                            out or "next message" was pressed. Committed turns only: the wait for an attempt
                            that failed is left out here (and out of dwell, see (d)).
share_speed_0.5             fraction of the discussion time (DISCUSSION START to END) with auto-advance on at
share_speed_1               speed 0.5x / 1x / 1.5x / 2x. The pace starts from the phase_changed to=discussion
share_speed_1.5             payload (speed, auto) and changes with speed_changed (to = new speed, auto) and
share_speed_2               auto_advance_changed (to = new auto flag, speed), in time order.
share_speed_other           fraction with auto-advance on at another speed, or with the pace unknown.
share_manual                fraction with auto-advance off. The six shares sum to 1. The ended time is left out of
                            the discussion time here. All seven speed columns are empty if the discussion never
                            started or lasted 0 s.
avg_speed                   time-weighted mean speed over the discussion time with auto-advance on (manual time
                            left out); empty if there is none.
pause_count                 pauses with cause "user" (pause button, or the pause-while-panel-open option).
pause_total_s               their total length (each to the next resumed, the first "next message" pressed
                            during it, an end of the discussion, or END, whichever comes first).
auto_pause_count            pauses with any other cause (disconnect, error, step, restore, tutorial: the classroom
                            guide was open).
typing_hold_count           typing holds that began during the session (the learner started writing a message
                            while auto-advance was on, so the next agent message waited).
typing_hold_s               their total length (cut at END).
tab_hidden_count            hidden intervals (the browser tab was in the background) that began during the
                            session.
tab_hidden_s                their total length (browser clock, cut at END).
panel_open_count            number of ks_panel_opened events (a participant picked while none was shown), not
                            counting from "page_shown".
panel_view_s                total time the understanding panel showed a participant: from ks_panel_opened to the
                            next ks_panel_closed (switching participants keeps it open), browser clock, cut at
                            END. A reload or leaving the page closes the panel without a ks_panel_closed. So
                            when a page mounts (a tab_hidden/tab_visible with initial: true) while the panel is
                            open, the interval ends at the last browser event before the mount (the old page's
                            last sign of life); when a ks_panel_opened comes while it is open (only logged with
                            nothing shown, so a close was lost), it ends at the last tab_hidden since it opened,
                            else at the last browser event before the new open. Those intervals are lower
                            bounds.
panel_views_peer0           number of ks_panel_opened (not "page_shown") + ks_panel_peer_switched events with
                            role "peer" and
 .. panel_views_peer3       payload.peer_index 0 / 1 / 2 / 3 (the peer's position in the classroom).
panel_views_tutor           the same count for role "tutor".
panel_views_by_name         "name=count; name=count" for peers, by peer_index.
invite_count                tutor_invite_shown events (the tutor asked the learner to explain).
invite_accepted             tutor_invite_accepted events (the learner answered).
invite_skipped              tutor_invite_skipped events ("skip for now" or "next message").
invite_avg_response_s       mean response_s over the accepted and skipped invitations.
message_count               message_sent events (the learner's discussion messages).
free_message_count          those with context "free" (not invited).
invited_message_count       those with context "invited".
message_avg_chars           mean chars of the learner's messages.
messages_within_30s_of_panel_close
                            message_sent events sent 0 to 30 s after some ks_panel_closed by the learner (not
                            via "page_left"; its client time converted to the server clock); each message
                            counted once.
input_abandoned_count       input_abandoned events during the session where the learner emptied the message
                            box without sending (not via "page_left": a draft left unsent with the page).
topic_rejected_count        topic_rejected events (csl-init's setup chat asked to narrow the topic).
error_count                 error events during the session (errors shown to the learner).
reconnect_count             socket_reconnect events during the session.
pre_understanding           understanding (1-5) of the last pre_survey.
post_understanding          understanding (1-5) of the last post_survey.
understanding_change        post_understanding - pre_understanding; empty if either is missing.
post_explanation            explanation of the last post_survey: the learner's own explanation of the topic after
                            the discussion (optional in the form, so it may be ""); empty if it has none.
post_discovered             discovered (1-5) of the last post_survey.
post_reuse                  reuse (1-5) of the last post_survey.
post_comment                comment of the last post_survey.
post_survey_count           post surveys answered: distinct payload.round values among post_survey events (one
                            round per end of the discussion; a missing round is 0).
post_survey_skipped         1 if a post_survey_skipped exists and there is no post_survey, else 0.

"Last" survey: the one with the latest client_ts, so after a reopen the survey of the last end counts (and if a
survey was sent twice, the second one).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import sqlite3
import statistics
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Optional

SPEED_COLUMNS = (
    (0.5, "share_speed_0.5"),
    (1.0, "share_speed_1"),
    (1.5, "share_speed_1.5"),
    (2.0, "share_speed_2"),
)
PANEL_PEERS = 4
PANEL_CLOSE_WINDOW_S = 30.0
END_GRACE_S = 2.0

COLUMNS = [
    "session_id",
    "nickname",
    "topic",
    "focus",
    "pipeline",
    "language",
    "started_at",
    "session_duration_s",
    "discussion_duration_s",
    "total_turns",
    "agent_turns",
    "user_turns",
    "completed",
    "end_reason",
    "left_turn",
    "left_count",
    "reopen_count",
    "ended_count",
    "avg_dwell_s",
    "dwell_intervals",
    "avg_dwell_per_char_s",
    "dwell_per_char_late_early_ratio",
    "avg_llm_wait_s",
    *(name for _, name in SPEED_COLUMNS),
    "share_speed_other",
    "share_manual",
    "avg_speed",
    "pause_count",
    "pause_total_s",
    "auto_pause_count",
    "typing_hold_count",
    "typing_hold_s",
    "tab_hidden_count",
    "tab_hidden_s",
    "panel_open_count",
    "panel_view_s",
    *(f"panel_views_peer{i}" for i in range(PANEL_PEERS)),
    "panel_views_tutor",
    "panel_views_by_name",
    "invite_count",
    "invite_accepted",
    "invite_skipped",
    "invite_avg_response_s",
    "message_count",
    "free_message_count",
    "invited_message_count",
    "message_avg_chars",
    "messages_within_30s_of_panel_close",
    "input_abandoned_count",
    "topic_rejected_count",
    "error_count",
    "reconnect_count",
    "pre_understanding",
    "post_understanding",
    "understanding_change",
    "post_explanation",
    "post_discovered",
    "post_reuse",
    "post_comment",
    "post_survey_count",
    "post_survey_skipped",
]

Event = dict[str, Any]
Interval = tuple[float, float]


# ---------------------------------------------------------------- small helpers


def name_key(name: str) -> str:
    """What makes two nicknames the same one (app/users.py: clean_name, then name_key)."""
    return " ".join(unicodedata.normalize("NFKC", name).split()).casefold()


def _num(x: Any) -> Optional[float]:
    """A finite number, or None (bools, non-numeric strings and null are not numbers)."""
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        v = float(x)
    elif isinstance(x, str):
        try:
            v = float(x.strip())
        except ValueError:
            return None
    else:
        return None
    return v if math.isfinite(v) else None


def _int(x: Any) -> Optional[int]:
    v = _num(x)
    return int(v) if v is not None and v.is_integer() else None


def _id(x: Any) -> Optional[str]:
    """A message or turn id: a non-empty string, else None (a list or dict there must not break set lookups)."""
    return x if isinstance(x, str) and x else None


def _text(x: Any) -> Any:
    """A TEXT column value as str: a BLOB (bytes) is decoded, invalid UTF-8 replaced."""
    return x.decode("utf-8", "replace") if isinstance(x, (bytes, bytearray)) else x


def _score(x: Any) -> Optional[float | int]:
    v = _num(x)
    if v is None:
        return None
    return int(v) if v.is_integer() else v


def _mean(values: list[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def _covered(intervals: Iterable[Interval], lo: float, hi: float) -> float:
    """Length of the union of `intervals` inside [lo, hi]."""
    segs = sorted((max(a, lo), min(b, hi)) for a, b in intervals if min(b, hi) > max(a, lo))
    total = 0.0
    cur: Optional[list[float]] = None
    for a, b in segs:
        if cur is None or a > cur[1]:
            if cur is not None:
                total += cur[1] - cur[0]
            cur = [a, b]
        else:
            cur[1] = max(cur[1], b)
    if cur is not None:
        total += cur[1] - cur[0]
    return total


def _ended_in_app(e: Event) -> bool:
    """A session_end where the discussion ended in the app (the agents, the turn limit or the learner's end
    button), not a leave. Before user_ended existed, the end button was logged as reason "left" with
    end_reason "user"."""
    p = _p(e)
    return p.get("reason") in ("completed", "user_ended") or p.get("end_reason") == "user"


def _p(e: Event) -> dict[str, Any]:
    return e["payload"]


# ---------------------------------------------------------------- loading


def load_events(db_path: str | Path) -> dict[str, list[Event]]:
    """All usage events by session id, each list sorted by (server_ts, id).

    An event is a dict with the table's columns; `payload` is parsed into a dict. Rows whose payload is not a
    JSON object, or that have no session id, event type or server_ts, are skipped (counted on stderr).
    The database is opened read-only (see "Reading the database" in the module docstring).
    """
    path = Path(db_path).resolve()
    wal_files = [Path(f"{path}-wal"), Path(f"{path}-shm")]
    if is_wal(path) and not any(p.exists() for p in wal_files):
        # A WAL copy that nobody has open: mode=ro would create -wal and -shm next to it (and fail in a
        # read-only directory). With no -wal file there is nothing outside the main file to miss.
        rows = _select(path.as_uri() + "?mode=ro&immutable=1")
    else:
        rows = _select(path.as_uri() + "?mode=ro")
    out: dict[str, list[Event]] = {}
    bad = 0
    for id_, session_id, nickname, event_type, payload, client_ts, server_ts, turn_index in rows:
        session_id, nickname, event_type, payload = (_text(v) for v in (session_id, nickname, event_type, payload))
        try:
            data = json.loads(payload) if payload else {}
        except (TypeError, ValueError):
            data = None
        if (
            not isinstance(data, dict)
            or not isinstance(session_id, str)
            or not session_id
            or not isinstance(event_type, str)
            or not event_type
            or _num(server_ts) is None
        ):
            bad += 1
            continue
        out.setdefault(session_id, []).append(
            {
                "id": id_,
                "session_id": session_id,
                "nickname": nickname if isinstance(nickname, str) else None,
                "event_type": event_type,
                "payload": data,
                "client_ts": client_ts,
                "server_ts": server_ts,
                "turn_index": turn_index,
            }
        )
    if bad:
        print(f"usage_report: skipped {bad} unreadable event(s)", file=sys.stderr)
    return out


def is_wal(path: str | Path) -> bool:
    """True if the file is an SQLite database in WAL mode (header bytes 18-19 are 2)."""
    try:
        with open(path, "rb") as f:
            header = f.read(20)
    except OSError:
        return False
    return len(header) == 20 and header.startswith(b"SQLite format 3\x00") and 2 in (header[18], header[19])


def _select(uri: str) -> list[tuple]:
    conn = sqlite3.connect(uri, uri=True)
    # A TEXT cell that is not valid UTF-8 (written by another tool) must not abort the whole read.
    conn.text_factory = lambda b: b.decode("utf-8", "replace")
    try:
        return conn.execute(
            "SELECT id, session_id, nickname, event_type, payload, client_ts, server_ts, turn_index "
            "FROM usage_events ORDER BY server_ts, id"
        ).fetchall()
    finally:
        conn.close()


RECONNECT_WINDOW_S = 120.0


def _server_stopped_at(before: float, restored: float, browser: list[Event], offset: float) -> float:
    """When the server stopped, for a pause with cause "restore" logged at `restored`: when the browser's socket
    dropped (its next socket_reconnect: client_ts - offline_s, on the server clock), if that is known and
    plausible; else the session's last event before the restore (`before`), a lower bound."""
    for e in browser:
        if e["event_type"] != "socket_reconnect" or not restored <= e["server_ts"] <= restored + RECONNECT_WINDOW_S:
            continue
        offline_s = _num(_p(e).get("offline_s"))
        if offline_s is not None:
            dropped = e["client_ts"] + offset - offline_s
            if dropped <= restored:
                return max(before, dropped)
        break
    return min(before, restored)


def _prepare(events: Iterable[Event]) -> list[Event]:
    """Valid events, sorted by (server_ts, id), exact duplicates dropped (see the module docstring)."""
    good: list[Event] = []
    for e in events:
        if not isinstance(e, dict) or not e.get("event_type"):
            continue
        server_ts = _num(e.get("server_ts"))
        payload = e.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = None
        if server_ts is None or not isinstance(payload, dict):
            continue
        good.append({**e, "server_ts": server_ts, "client_ts": _num(e.get("client_ts")), "payload": payload})
    good.sort(key=lambda e: (e["server_ts"], _num(e.get("id")) or 0.0))
    seen: set[tuple] = set()
    out: list[Event] = []
    for e in good:
        stamp = ("client", e["client_ts"]) if e["client_ts"] is not None else ("server", e["server_ts"])
        key = (e["event_type"], stamp, e.get("turn_index"), json.dumps(e["payload"], sort_keys=True, default=str))
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def session_info(events: Iterable[Event]) -> Optional[tuple[float, Optional[str]]]:
    """(session_start server_ts, nickname) or None if the session has no session_start."""
    evs = _prepare(events)
    start = next((e for e in evs if e["event_type"] == "session_start"), None)
    if start is None:
        return None
    return start["server_ts"], _nickname(start, evs)


def _nickname(start: Event, evs: list[Event]) -> Optional[str]:
    if isinstance(start.get("nickname"), str) and start["nickname"].strip():
        return start["nickname"]
    return next((e["nickname"] for e in evs if isinstance(e.get("nickname"), str) and e["nickname"].strip()), None)


# ---------------------------------------------------------------- one session


def summarize(events: Iterable[Event]) -> Optional[dict[str, Any]]:
    """One report row (keys = COLUMNS, None = empty cell) for one session's events, or None without a
    session_start. The events may be unsorted and contain duplicates."""
    evs = _prepare(events)
    start = next((e for e in evs if e["event_type"] == "session_start"), None)
    if start is None:
        return None
    start_ts = start["server_ts"]
    by_type: dict[str, list[Event]] = defaultdict(list)
    for e in evs:
        by_type[e["event_type"]].append(e)
    browser = sorted(
        (e for e in evs if e["client_ts"] is not None),
        key=lambda e: (e["client_ts"], e["server_ts"], _num(e.get("id")) or 0.0),
    )
    offset = statistics.median(e["server_ts"] - e["client_ts"] for e in browser) if browser else 0.0

    row: dict[str, Any] = {c: None for c in COLUMNS}
    p0 = _p(start)
    row.update(
        session_id=start.get("session_id"),
        nickname=_nickname(start, evs),
        topic=p0.get("topic"),
        pipeline=p0.get("pipeline"),
        language=p0.get("language"),
        started_at=datetime.fromtimestamp(start_ts).strftime("%Y-%m-%d %H:%M:%S"),
    )

    # End of the session: the last end that was not followed by a reopen (or by a return, for a leave).
    final: Optional[tuple[str, Event]] = None  # ("ended" | "left", its session_end), None while it goes on
    ended_spans: list[Interval] = []  # from an end of the discussion to its reopen
    ended_since: Optional[float] = None
    for e in evs:
        t = e["event_type"]
        if t == "session_end" and _ended_in_app(e):
            final = ("ended", e)
            if ended_since is None:
                ended_since = e["server_ts"]
        elif t == "session_end" and (final is None or final[0] != "ended"):
            final = ("left", e)
        elif t == "session_reopened":
            if ended_since is not None:
                ended_spans.append((ended_since, e["server_ts"]))
                ended_since = None
            final = None
        elif t == "session_resumed" and final is not None and final[0] == "left":
            final = None  # the learner came back after it
    if final is not None and final[0] == "ended":
        end = final[1]["server_ts"]
    elif final is not None:
        disconnected_at = _num(_p(final[1]).get("disconnected_at"))
        end = disconnected_at if disconnected_at is not None else final[1]["server_ts"]
    else:
        end = max(e["server_ts"] for e in evs)
    end = max(end, start_ts)
    end_client = end - offset
    row["session_duration_s"] = end - start_ts
    row["completed"] = 1 if final is not None and final[0] == "ended" else 0
    if final is not None and final[0] == "ended":
        row["end_reason"] = _p(final[1]).get("end_reason") or "completed"
    else:
        row["end_reason"] = "left" if final is not None else "left_unlogged"
    last_left = final[1] if final is not None and final[0] == "left" else None
    row["left_count"] = sum(1 for e in by_type["session_end"] if not _ended_in_app(e))
    row["reopen_count"] = len(by_type["session_reopened"])
    row["ended_count"] = sum(1 for e in by_type["session_end"] if _ended_in_app(e))

    def during(e: Event) -> bool:
        t = e["client_ts"] + offset if e["client_ts"] is not None else e["server_ts"]
        return t <= end + END_GRACE_S

    disc = next(
        (e for e in by_type["phase_changed"] if _p(e).get("to") == "discussion"),
        None,
    )
    disc_start = disc["server_ts"] if disc is not None else None
    if disc_start is not None:
        row["discussion_duration_s"] = max(0.0, end - disc_start - _covered(ended_spans, disc_start, end))

    # Turns.
    turns: dict[int, Event] = {}
    seen_messages: set[str] = set()
    for e in by_type["turn_displayed"]:
        n = _int(_p(e).get("turn_number"))
        if n is None:
            n = _int(e.get("turn_index"))
        mid = _id(_p(e).get("message_id"))
        if n is None or n in turns or (mid is not None and mid in seen_messages):
            continue
        turns[n] = e
        if mid is not None:
            seen_messages.add(mid)
    row["total_turns"] = max(turns) if turns else 0
    if not row["completed"]:
        row["left_turn"] = _int(last_left.get("turn_index")) if last_left is not None else row["total_turns"]
    row["user_turns"] = sum(1 for e in turns.values() if _p(e).get("role") == "user")
    row["agent_turns"] = len(turns) - row["user_turns"]

    # Pause and hidden intervals. A pause ends at resumed, or earlier at the first "next message" during it.
    pauses: list[tuple[float, float, Any]] = []
    open_pause: Optional[list[Any]] = None  # [start, cause, cut] while the status is paused
    for i, e in enumerate(evs):
        if e["event_type"] == "paused" and open_pause is None:
            cause = _p(e).get("cause")
            begin = e["server_ts"]
            if cause == "restore":
                begin = _server_stopped_at(evs[i - 1]["server_ts"] if i else begin, begin, browser, offset)
            open_pause = [begin, cause, e["server_ts"] if cause == "step" else None]
        elif e["event_type"] == "step_requested" and open_pause is not None and open_pause[2] is None:
            open_pause[2] = e["server_ts"]
        elif (
            e["event_type"] == "resumed" or (e["event_type"] == "session_end" and _ended_in_app(e))
        ) and open_pause is not None:
            # A pause also ends with the discussion (a reopen goes on running).
            stop = open_pause[2] if open_pause[2] is not None else e["server_ts"]
            pauses.append((open_pause[0], stop, open_pause[1]))
            open_pause = None
    if open_pause is not None:
        stop = open_pause[2] if open_pause[2] is not None else end
        pauses.append((open_pause[0], max(stop, open_pause[0]), open_pause[1]))
    user_pauses = [p for p in pauses if p[2] == "user"]
    row["pause_count"] = len(user_pauses)
    row["pause_total_s"] = sum((max(0.0, min(b, end) - a) for a, b, _ in user_pauses), 0.0)
    row["auto_pause_count"] = len(pauses) - len(user_pauses)

    holds: list[Interval] = []  # typing holds: no agent message could start
    hold_since: Optional[float] = None
    for e in evs:
        if e["event_type"] == "typing_hold_started" and hold_since is None:
            hold_since = e["server_ts"]
        elif e["event_type"] == "typing_hold_ended" and hold_since is not None:
            holds.append((hold_since, e["server_ts"]))
            hold_since = None
    if hold_since is not None:
        holds.append((hold_since, max(end, hold_since)))
    row["typing_hold_count"] = sum(1 for a, _ in holds if a <= end + END_GRACE_S)
    row["typing_hold_s"] = sum((max(0.0, min(b, end) - a) for a, b in holds), 0.0)

    hidden: list[Interval] = []  # browser clock
    hidden_since: Optional[float] = None
    for e in browser:
        if e["event_type"] == "tab_hidden" and hidden_since is None:
            hidden_since = e["client_ts"]
        elif e["event_type"] == "tab_visible" and hidden_since is not None:
            hidden.append((hidden_since, e["client_ts"]))
            hidden_since = None
    if hidden_since is not None:
        hidden.append((hidden_since, max(end_client, hidden_since)))
    row["tab_hidden_count"] = sum(1 for a, _ in hidden if a <= end_client + END_GRACE_S)
    row["tab_hidden_s"] = sum((max(0.0, min(b, end_client) - a) for a, b in hidden), 0.0)

    # Dwell per turn.
    model_waits: dict[Any, list[Interval]] = defaultdict(list)
    failed_waits: list[Interval] = []  # attempts that never committed, from their gate to their end
    llm_waits: list[float] = []
    for e in by_type["turn_generation"]:
        p = _p(e)
        gate, committed, first_text = _num(p.get("gate_open_at")), _num(p.get("committed_at")), _num(p.get("first_text_at"))
        if p.get("outcome") != "committed":
            if gate is not None:
                failed_waits.append((gate, max(gate, e["server_ts"])))
            continue
        turn_id = _id(p.get("turn_id"))
        if gate is not None and committed is not None and turn_id is not None:
            model_waits[turn_id].append((gate, committed))
        if gate is not None and first_text is not None:
            llm_waits.append(max(0.0, first_text - gate))
    row["avg_llm_wait_s"] = _mean(llm_waits)

    invited_ids: set[str] = set()
    invited_numbers: set[int] = set()
    for e in by_type["tutor_invite_shown"]:
        p = _p(e)
        if _id(p.get("turn_id")) is not None:
            invited_ids.add(p["turn_id"])
        elif _int(p.get("turn_number")) is not None:
            invited_numbers.add(_int(p.get("turn_number")))

    away: list[Interval] = []  # gone from the session: from the leave to the return (session_resumed)
    for e in by_type["session_resumed"]:
        away_s = _num(_p(e).get("away_s"))
        if away_s is not None and away_s > 0:
            away.append((e["server_ts"] - away_s, e["server_ts"]))
    for e in browser:  # the socket was down (network or server): nothing new could appear
        offline_s = _num(_p(e).get("offline_s")) if e["event_type"] == "socket_reconnect" else None
        if offline_s is not None and offline_s > 0:
            back = e["client_ts"] + offset
            away.append((back - offline_s, back))
    always_excluded = (
        [(a, b) for a, b, _ in pauses]
        + [(a + offset, b + offset) for a, b in hidden]
        + failed_waits
        + away
        + ended_spans
        + holds
    )
    dwells: list[float] = []
    per_char: list[float] = []
    for n in sorted(turns):
        cur, nxt = turns[n], turns.get(n + 1)
        if nxt is None or _p(cur).get("role") == "user" or _p(nxt).get("role") == "user":
            continue
        if _id(_p(cur).get("message_id")) in invited_ids or n in invited_numbers:
            continue
        lo, hi = cur["server_ts"], nxt["server_ts"]
        excluded = always_excluded + model_waits.get(_id(_p(nxt).get("message_id")), [])
        dwell = max(0.0, (hi - lo) - _covered(excluded, lo, hi))
        dwells.append(dwell)
        chars = _num(_p(cur).get("chars"))
        if chars:
            per_char.append(dwell / chars)
    row["avg_dwell_s"] = _mean(dwells)
    row["dwell_intervals"] = len(dwells)
    row["avg_dwell_per_char_s"] = _mean(per_char)
    half = len(per_char) // 2
    if half:
        early, late = _mean(per_char[:half]), _mean(per_char[-half:])
        row["dwell_per_char_late_early_ratio"] = late / early if early else None

    # Speed.
    if disc is not None and end > disc_start:
        _pace_shares(row, evs, disc, end, ended_spans)

    # Understanding panel.
    panel_open = 0.0
    open_since: Optional[float] = None
    peer_views = [0] * PANEL_PEERS
    tutor_views = 0
    by_name: dict[str, list] = {}  # name -> [peer_index sort key, first seen, count]
    last_c: Optional[float] = None  # client time of the previous browser event
    hidden_while_open: Optional[float] = None  # the last tab_hidden since the panel opened
    for e in browser:
        t, p, c = e["event_type"], _p(e), e["client_ts"]
        if open_since is not None:
            # The page that showed the panel went away without logging ks_panel_closed (see panel_view_s).
            if t in ("tab_hidden", "tab_visible") and p.get("initial") is True:
                stop = last_c
            elif t == "ks_panel_opened":
                stop = hidden_while_open if hidden_while_open is not None else last_c
            else:
                stop = None
            if stop is not None:
                panel_open += max(0.0, min(stop, end_client) - open_since)
                open_since = None
        last_c = c
        if t == "tab_hidden" and open_since is not None:
            hidden_while_open = c
        if t in ("ks_panel_opened", "ks_panel_peer_switched"):
            if open_since is None:
                open_since = c
                hidden_while_open = None
            if p.get("from") == "page_shown":
                continue  # the page came back with the panel open: not a pick by the learner
            if p.get("role") == "peer":
                idx = _int(p.get("peer_index"))
                if idx is not None and 0 <= idx < PANEL_PEERS:
                    peer_views[idx] += 1
                name = str(p.get("peer_name") or p.get("peer_id") or "?")
                entry = by_name.setdefault(name, [idx if idx is not None else math.inf, len(by_name), 0])
                entry[2] += 1
            elif p.get("role") == "tutor":
                tutor_views += 1
        elif t == "ks_panel_closed" and open_since is not None:
            panel_open += max(0.0, min(c, end_client) - open_since)
            open_since = None
    if open_since is not None:
        panel_open += max(0.0, end_client - open_since)
    row["panel_open_count"] = sum(1 for e in by_type["ks_panel_opened"] if _p(e).get("from") != "page_shown")
    row["panel_view_s"] = panel_open
    for i, count in enumerate(peer_views):
        row[f"panel_views_peer{i}"] = count
    row["panel_views_tutor"] = tutor_views
    row["panel_views_by_name"] = "; ".join(
        f"{name}={entry[2]}" for name, entry in sorted(by_name.items(), key=lambda kv: (kv[1][0], kv[1][1]))
    )

    # Invitations.
    accepted, skipped = by_type["tutor_invite_accepted"], by_type["tutor_invite_skipped"]
    row["invite_count"] = len(by_type["tutor_invite_shown"])
    row["invite_accepted"] = len(accepted)
    row["invite_skipped"] = len(skipped)
    responses = [_num(_p(e).get("response_s")) for e in accepted + skipped]
    row["invite_avg_response_s"] = _mean([r for r in responses if r is not None])

    # The learner's messages.
    messages = by_type["message_sent"]
    row["message_count"] = len(messages)
    row["free_message_count"] = sum(1 for e in messages if _p(e).get("context") == "free")
    row["invited_message_count"] = sum(1 for e in messages if _p(e).get("context") == "invited")
    chars = []
    for e in messages:
        n = _num(_p(e).get("chars"))
        if n is None and isinstance(_p(e).get("text"), str):
            n = float(len(_p(e)["text"]))
        if n is not None:
            chars.append(n)
    row["message_avg_chars"] = _mean(chars)
    closes = [
        e["client_ts"] + offset
        for e in browser
        if e["event_type"] == "ks_panel_closed" and _p(e).get("via") != "page_left"
    ]
    row["messages_within_30s_of_panel_close"] = sum(
        1 for m in messages if any(0.0 <= m["server_ts"] - c <= PANEL_CLOSE_WINDOW_S for c in closes)
    )

    row["input_abandoned_count"] = sum(
        1 for e in by_type["input_abandoned"] if during(e) and _p(e).get("via") != "page_left"
    )
    row["topic_rejected_count"] = len(by_type["topic_rejected"])
    row["error_count"] = sum(1 for e in by_type["error"] if during(e))
    row["reconnect_count"] = sum(1 for e in by_type["socket_reconnect"] if during(e))

    # Surveys: the last one sent counts.
    def last(event_type: str) -> Optional[Event]:
        found = [e for e in browser if e["event_type"] == event_type] or by_type[event_type]
        return found[-1] if found else None

    pre, post = last("pre_survey"), last("post_survey")
    if pre is not None:
        row["pre_understanding"] = _score(_p(pre).get("understanding"))
        focus = _p(pre).get("focus")
        row["focus"] = focus if isinstance(focus, str) and focus else None
    if post is not None:
        pp = _p(post)
        row["post_understanding"] = _score(pp.get("understanding"))
        row["post_discovered"] = _score(pp.get("discovered"))
        row["post_reuse"] = _score(pp.get("reuse"))
        comment, explanation = pp.get("comment"), pp.get("explanation")
        row["post_comment"] = comment if isinstance(comment, str) else ""
        row["post_explanation"] = explanation if isinstance(explanation, str) else None
    if row["pre_understanding"] is not None and row["post_understanding"] is not None:
        row["understanding_change"] = row["post_understanding"] - row["pre_understanding"]
    row["post_survey_skipped"] = 1 if by_type["post_survey_skipped"] and post is None else 0
    rounds = {_int(_p(e).get("round")) or 0 for e in by_type["post_survey"]}
    row["post_survey_count"] = len(rounds)

    return {k: _rounded(v) for k, v in row.items()}


def _pace_shares(row: dict[str, Any], evs: list[Event], disc: Event, end: float, ended: list[Interval]) -> None:
    """Fill the share_* columns and avg_speed from the pace over [discussion start, end], leaving out the time
    the discussion stood ended before a reopen."""
    speed: Optional[float] = None
    auto: Optional[bool] = None

    def apply(e: Event) -> None:
        nonlocal speed, auto
        p = _p(e)
        if e["event_type"] == "speed_changed":
            new_speed, new_auto = _num(p.get("to")), p.get("auto")
        else:
            new_speed, new_auto = _num(p.get("speed")), p.get("to")
        if new_speed is not None:
            speed = new_speed
        if isinstance(new_auto, bool):
            auto = new_auto

    changes = ("speed_changed", "auto_advance_changed")
    at = next(i for i, e in enumerate(evs) if e is disc)
    for e in evs[:at]:  # only matters if the phase_changed payload lacks speed or auto
        if e["event_type"] in changes:
            apply(e)
    if _num(_p(disc).get("speed")) is not None:
        speed = _num(_p(disc).get("speed"))
    if isinstance(_p(disc).get("auto"), bool):
        auto = _p(disc)["auto"]

    begin = disc["server_ts"]
    time_in: dict[str, float] = defaultdict(float)
    auto_time = weighted = 0.0

    def add(t0: float, t1: float) -> None:
        nonlocal auto_time, weighted
        d = t1 - t0 - _covered(ended, t0, t1)
        if d <= 0:
            return
        if auto is False:
            time_in["share_manual"] += d
            return
        if auto is True and speed is not None:
            auto_time += d
            weighted += speed * d
            column = next((name for value, name in SPEED_COLUMNS if abs(speed - value) < 1e-6), "share_speed_other")
        else:
            column = "share_speed_other"
        time_in[column] += d

    t = begin
    for e in evs[at + 1 :]:
        if e["event_type"] not in changes:
            continue
        ts = min(max(e["server_ts"], begin), end)
        add(t, ts)
        t = ts
        apply(e)
    add(t, end)

    total = end - begin - _covered(ended, begin, end)
    if total <= 0:
        return
    for name in [n for _, n in SPEED_COLUMNS] + ["share_speed_other", "share_manual"]:
        row[name] = time_in[name] / total
    row["avg_speed"] = weighted / auto_time if auto_time > 0 else None


def _rounded(v: Any) -> Any:
    if isinstance(v, float):
        v = round(v, 3)
        return 0.0 if v == 0 else v  # no "-0.0"
    return v


# ---------------------------------------------------------------- command line


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text!r}") from None


def _parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="usage_report.py",
        description="One CSV row per session from the usage log (column definitions: this file's docstring).",
    )
    parser.add_argument("--db", default="data/csl.db", help="SQLite database (opened read-only)")
    parser.add_argument("--exclude", nargs="+", action="extend", default=[], metavar="NICK", help="nicknames to leave out")
    parser.add_argument("--exclude-file", action="append", default=[], metavar="FILE", help="nicknames to leave out, one per line")
    parser.add_argument("--skip-anonymous", action="store_true", help="leave out sessions without a nickname")
    parser.add_argument("--since", type=_parse_date, help="first local start date to include (YYYY-MM-DD)")
    parser.add_argument("--until", type=_parse_date, help="last local start date to include (YYYY-MM-DD)")
    parser.add_argument(
        "--raw-text", action="store_true",
        help="write text cells as recorded (default: a ' before text starting with = + - @, for Excel)",
    )
    parser.add_argument("-o", "--output", help="output CSV file (default: stdout)")
    return parser.parse_args(argv)


FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
FREE_TEXT_COLUMNS = frozenset(
    {"nickname", "topic", "focus", "post_explanation", "post_comment", "panel_views_by_name"}
)


def _cell(column: str, value: Any, raw_text: bool) -> Any:
    if value is None:
        return ""
    if (
        not raw_text
        and column in FREE_TEXT_COLUMNS
        and isinstance(value, str)
        and value.startswith(FORMULA_START)
    ):
        return "'" + value  # Excel would read it as a formula (see --raw-text)
    return value


def to_csv(rows: list[dict[str, Any]], raw_text: bool = False) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _cell(k, row.get(k), raw_text) for k in COLUMNS})
    return buf.getvalue()


def _read_names(path: str) -> list[str]:
    """Nicknames from an exclude file. Raises OSError, or ValueError when it cannot be decoded."""
    raw = Path(path).read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = raw.decode("cp949")
            except UnicodeDecodeError:
                raise ValueError("neither UTF-8 nor cp949; save it as UTF-8") from None
            print(f"usage_report: note: {path} is not UTF-8; read it as cp949 (Korean Windows)", file=sys.stderr)
    return [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def main(argv: Optional[list[str]] = None) -> int:
    args = _parse_args(argv)
    db = Path(args.db)
    if not db.is_file():
        print(f"usage_report: no database file at {db}", file=sys.stderr)
        return 2

    excluded = {name_key(n) for n in args.exclude}
    for path in args.exclude_file:
        try:
            names = _read_names(path)
        except (OSError, ValueError) as exc:  # UnicodeDecodeError is a ValueError
            print(f"usage_report: cannot read {path}: {exc}", file=sys.stderr)
            return 2
        excluded.update(name_key(name) for name in names)
    excluded.discard("")

    try:
        sessions = load_events(db)
    except sqlite3.Error as exc:
        hint = ""
        if is_wal(db):
            hint = (
                f' (a WAL database: copy it first, sqlite3 {db} ".backup /tmp/csl-copy.db" (on the live server as '
                "the csl user, see docs/USAGE_LOG.md), and run the script on the copy)"
            )
        print(f"usage_report: cannot read usage_events from {db}: {exc}{hint}", file=sys.stderr)
        return 2

    skipped: Counter[str] = Counter()
    rows: list[tuple[float, str, dict[str, Any]]] = []
    for session_id, events in sessions.items():
        try:
            info = session_info(events)
            if info is None:
                skipped["no_start"] += 1
                continue
            start_ts, nickname = info
            if nickname and name_key(nickname) in excluded:
                skipped["nickname"] += 1
                continue
            if not nickname and args.skip_anonymous:
                skipped["anonymous"] += 1
                continue
            day = datetime.fromtimestamp(start_ts).date()
            if (args.since and day < args.since) or (args.until and day > args.until):
                skipped["date"] += 1
                continue
            row = summarize(events)
        except Exception as exc:  # one bad session must not stop the report
            print(f"usage_report: warning: session {session_id} skipped ({type(exc).__name__}: {exc})", file=sys.stderr)
            skipped["failed"] += 1
            continue
        if row is not None:
            rows.append((start_ts, session_id, row))
    rows.sort(key=lambda r: (r[0], str(r[1])))

    text = to_csv([row for _, _, row in rows], raw_text=args.raw_text)
    data = text.encode("utf-8-sig", errors="replace")  # a lone surrogate from a payload becomes "?"
    if args.output:
        Path(args.output).write_bytes(data)
    else:
        sys.stdout.flush()
        if hasattr(sys.stdout, "buffer"):
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        else:
            sys.stdout.write(data.decode("utf-8"))

    n_excluded = skipped["nickname"] + skipped["anonymous"] + skipped["date"]
    summary = (
        f"usage_report: {len(rows)} session(s) written to {args.output or 'stdout'}; "
        f"excluded {n_excluded} (nickname {skipped['nickname']}, anonymous {skipped['anonymous']}, "
        f"date {skipped['date']}); {skipped['no_start']} without session_start ignored"
    )
    if skipped["failed"]:
        summary += f"; {skipped['failed']} failed (see warnings)"
    print(summary, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
