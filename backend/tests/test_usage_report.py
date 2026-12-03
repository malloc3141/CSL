"""scripts/usage_report.py: one CSV row per session from the usage log, against hand-computed values.

Builds a throwaway SQLite file with the usage_events table and synthetic events; no app imports, no network.
"""
from __future__ import annotations

import csv
import importlib.util
import io
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "usage_report.py"
_spec = importlib.util.spec_from_file_location("usage_report", SCRIPT)
ur = importlib.util.module_from_spec(_spec)
sys.modules["usage_report"] = ur
_spec.loader.exec_module(ur)

DDL = """
CREATE TABLE IF NOT EXISTS usage_events (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, nickname TEXT,
  event_type TEXT NOT NULL, payload TEXT NOT NULL, client_ts REAL, server_ts REAL NOT NULL, turn_index INTEGER);
"""

# Noon UTC, so the local date is the same in every time zone from UTC-11 to UTC+11.
JAN10 = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc).timestamp()
JAN20 = datetime(2026, 1, 20, 12, 0, tzinfo=timezone.utc).timestamp()
BROWSER_BEHIND = 3600.0  # the browser's clock is an hour behind the server's in the completed session


class Log:
    """Rows for usage_events, in insertion order (= id order)."""

    def __init__(self) -> None:
        self.rows: list[tuple] = []

    def session(self, sid: str, base: float, nickname: Optional[str], offset: float = 0.0) -> "Session":
        return Session(self, sid, base, nickname, offset)

    def write(self, path: Path) -> Path:
        db = sqlite3.connect(path)
        db.executescript(DDL)
        db.executemany(
            "INSERT INTO usage_events (session_id, nickname, event_type, payload, client_ts, server_ts, turn_index) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            self.rows,
        )
        db.commit()
        db.close()
        return path


class Session:
    def __init__(self, log: Log, sid: str, base: float, nickname: Optional[str], offset: float) -> None:
        self.log, self.sid, self.base, self.nickname, self.offset = log, sid, base, nickname, offset

    def s(self, t: float, event_type: str, payload: Optional[dict] = None, turn_index: Optional[int] = None) -> None:
        """A server event at base + t."""
        self._add(event_type, payload, None, self.base + t, turn_index)

    def b(self, t: float, event_type: str, payload: Optional[dict] = None, turn_index: Optional[int] = None,
          delay: float = 0.0) -> None:
        """A browser event that happened at server time base + t (recorded `delay` s later, e.g. queued)."""
        self._add(event_type, payload, self.base + t - self.offset, self.base + t + delay, turn_index)

    def at(self, t: float) -> float:
        return self.base + t

    def _add(self, event_type, payload, client_ts, server_ts, turn_index) -> None:
        text = payload if isinstance(payload, str) else json.dumps(payload or {}, ensure_ascii=False)
        self.log.rows.append((self.sid, self.nickname, event_type, text, client_ts, server_ts, turn_index))


def gen(s: Session, turn_id: str, gate: float, first_text: Optional[float], committed: Optional[float],
        outcome: str = "committed") -> None:
    """A turn_generation event (times relative to the session base)."""
    s.s(committed if committed is not None else first_text or gate, "turn_generation", {
        "turn_id": turn_id, "speaker_id": "x", "speaker_role": "peer", "outcome": outcome,
        "started_at": s.at(gate), "speaker_selected_at": s.at(gate), "gate_open_at": s.at(gate),
        "shown_at": s.at(gate), "first_text_at": s.at(first_text) if first_text is not None else None,
        "generated_at": s.at(committed) if committed is not None else None,
        "committed_at": s.at(committed) if committed is not None else None, "chars": 10, "turn_number": None,
    })


def shown(s: Session, t: float, message_id: str, n: int, role: str, chars: int, name: str = "x") -> None:
    s.s(t, "turn_displayed", {"message_id": message_id, "turn_number": n, "speaker_id": name, "speaker_name": name,
                              "role": role, "chars": chars}, turn_index=n)


def started_at(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def completed_session(log: Log) -> Session:
    """A full session. Times are seconds after session_start (server clock)."""
    s = log.session("s-done", JAN10, "Minsu", offset=BROWSER_BEHIND)
    s.s(0, "session_start", {"topic": "Why is summer hotter than winter?", "language": "en", "pipeline": "mock"})
    s.s(1, "phase_changed", {"from": "init", "to": "building", "speed": 1, "auto": True})
    s.s(3, "topic_rejected", {"input": "seasons", "guide_message": "narrow it", "reply_count": 0})
    s.s(5, "phase_changed", {"from": "building", "to": "ready", "speed": 1, "auto": True})
    s.b(8, "pre_survey", {"understanding": 2, "focus": "Why does the angle of sunlight matter?"})
    s.s(10, "phase_changed", {"from": "ready", "to": "discussion", "speed": 1, "auto": True})

    gen(s, "m1", 10, 12, 14)
    shown(s, 14, "m1", 1, "tutor", 100, "Tutor")
    s.b(20, "ks_panel_opened", {"peer_id": "p0", "peer_name": "Alice", "role": "peer", "peer_index": 0, "from": "list"})
    s.b(25, "ks_panel_peer_switched", {"from_peer_id": "p0", "peer_id": "p1", "peer_name": "Bob", "role": "peer",
                                       "peer_index": 1, "from": "list"})
    s.b(27, "ks_panel_peer_switched", {"from_peer_id": "p1", "peer_id": "t", "peer_name": "Tutor", "role": "tutor",
                                       "peer_index": None, "from": "message"})
    gen(s, "m2", 30, 31, 34)
    shown(s, 34, "m2", 2, "peer", 50, "Alice")
    # A user pause [40, 50] overlapping a hidden tab [45, 55]: their union is 15 s, their sum 20 s.
    s.s(40, "paused", {"cause": "user", "from": "running"})
    s.b(45, "tab_hidden", {"page": "chat"})
    s.b(45, "tab_hidden", {"page": "chat"}, delay=2)  # resent after a reconnect: a duplicate
    s.s(50, "resumed", {"cause": "user", "to": "running", "paused_s": 10})
    s.b(50, "ks_panel_closed", {"peer_id": "t", "open_s": 30})
    s.b(55, "tab_visible", {"page": "chat"})
    s.b(60, "socket_reconnect", {"attempts": 1, "offline_s": 2})
    gen(s, "m3", 60, 61.5, 64)
    shown(s, 64, "m3", 3, "peer", 80, "Bob")
    gen(s, "m4", 70, 72, 80)
    s.b(75, "ks_panel_opened", {"peer_id": "p1", "peer_name": "Bob", "role": "peer", "peer_index": 1, "from": "list"})
    # Queued: recorded at 95, after the message at 90. Only its client time (80 on the server clock) places it.
    s.b(80, "ks_panel_closed", {"peer_id": "p1", "open_s": 5}, delay=15)
    shown(s, 80, "m4", 4, "tutor", 60, "Tutor")
    s.s(80.5, "tutor_invite_shown", {"turn_id": "m4", "turn_number": 4}, turn_index=4)
    s.b(82, "ks_panel_opened", {"peer_id": "p0", "peer_name": "Alice", "role": "peer", "peer_index": 0, "from": "message"})
    s.b(84, "ks_panel_closed", {"peer_id": "p0", "open_s": 2}, delay=10)  # queued too: recorded at 94
    s.b(85, "input_started", {"context": "invited"})
    gen(s, "x5", 85, 88, None, outcome="cancelled")  # the learner spoke first: not a wait
    sent = {"message_id": "m5", "turn_number": 5, "text": "Because of the tilt", "chars": 40, "context": "invited",
            "prev_speaker_id": "Tutor", "prev_speaker_name": "Tutor", "prev_role": "tutor", "prev_turn_index": 4}
    s.s(90, "message_sent", sent, turn_index=4)
    s.s(90, "message_sent", sent, turn_index=4)  # exact duplicate row
    s.s(90, "tutor_invite_accepted", {"turn_id": "m4", "response_s": 9.5, "chars": 40})
    shown(s, 90, "m5", 5, "user", 40, "Minsu")
    gen(s, "m6", 95, 96, 100)
    shown(s, 100, "m6", 6, "peer", 70, "Alice")
    s.s(105, "speed_changed", {"from": 1, "to": 1.5, "auto": True})
    s.s(110, "error", {"code": "agent_failed", "message": "x", "recoverable": True, "source": "session"})
    s.s(110, "paused", {"cause": "error", "from": "running"})
    s.s(115, "resumed", {"cause": "user", "to": "running", "paused_s": 5})
    s.b(120, "input_abandoned", {"context": "free", "max_chars": 12})
    s.b(120, "input_abandoned", {"context": "free", "max_chars": 12}, delay=5)  # resent: a duplicate
    gen(s, "m7", 120, 121, 130)
    shown(s, 130, "m7", 7, "tutor", 90, "Tutor")
    s.s(130.5, "tutor_invite_shown", {"turn_id": "m7", "turn_number": 7}, turn_index=7)
    s.s(140, "tutor_invite_skipped", {"turn_id": "m7", "via": "skip", "response_s": 12})
    s.s(140, "auto_advance_changed", {"from": True, "to": False, "speed": 1.5})
    gen(s, "m8", 145, 150, 160)
    s.s(150, "auto_advance_changed", {"from": False, "to": True, "speed": 1.5})
    s.b(150, "ks_panel_opened", {"peer_id": "p0", "peer_name": "Alice", "role": "peer", "peer_index": 0, "from": "list"})
    shown(s, 160, "m8", 8, "peer", 30, "Bob")
    s.s(165, "speed_changed", {"from": 1.5, "to": 2, "auto": True})
    gen(s, "m9", 175, 176, 180)
    shown(s, 180, "m9", 9, "tutor", 40, "Tutor")
    s.s(183, "message_sent", {"message_id": "m10", "turn_number": 10, "text": "ok", "chars": 20, "context": "free",
                              "prev_speaker_id": "Tutor", "prev_speaker_name": "Tutor", "prev_role": "tutor",
                              "prev_turn_index": 9}, turn_index=9)
    shown(s, 183, "m10", 10, "user", 20, "Minsu")
    s.b(183, "tab_hidden", {"page": "chat"})  # never visible again: closed at the session end
    s.s(185, "phase_changed", {"from": "discussion", "to": "ended", "reason": "completed", "speed": 2, "auto": True})
    s.s(185, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"}, turn_index=10)
    # After the end: the session end time must come from session_end, not from the latest event.
    s.b(190, "post_survey", {"understanding": 4, "discovered": 5, "reuse": 3, "comment": "재미있었어요, 다시 쓸게요"})
    return s


def left_session(log: Log) -> Session:
    s = log.session("s-left", JAN10 + 1000, "Jiwoo")
    s.s(0, "session_start", {"topic": "왜 여름이 더울까?", "language": "ko", "pipeline": "csl"})
    s.s(10, "phase_changed", {"from": "ready", "to": "discussion", "speed": 1, "auto": True})
    gen(s, "L1", 10, 11, 15)
    shown(s, 15, "L1", 1, "tutor", 50)
    s.s(20, "paused", {"cause": "disconnect", "from": "running"})
    s.s(40, "session_end", {"reason": "left", "end_reason": None, "phase": "discussion",
                            "disconnected_at": s.at(20), "close_code": 1006}, turn_index=1)
    s.s(45, "session_resumed", {"away_s": 25, "phase": "discussion"})
    s.s(45, "resumed", {"cause": "reconnect", "to": "running", "paused_s": 25})
    gen(s, "L2", 50, 51, 55)
    shown(s, 55, "L2", 2, "peer", 60)
    s.s(60, "paused", {"cause": "disconnect", "from": "running"})
    s.s(80, "session_end", {"reason": "left", "end_reason": None, "phase": "discussion",
                            "disconnected_at": s.at(60), "close_code": 1001}, turn_index=2)
    s.s(90, "step_requested", {"status": "paused"})  # a stray later event
    return s


@pytest.fixture
def db(tmp_path: Path):
    def make(*builders) -> Path:
        log = Log()
        for build in builders:
            build(log)
        return log.write(tmp_path / "usage.db")
    return make


def test_completed_session_every_column(db) -> None:
    sessions = ur.load_events(db(completed_session))
    row = ur.summarize(sessions["s-done"])
    assert list(row) == ur.COLUMNS

    # Reading intervals (agent N -> agent N+1, N not inviting), dwell = span - union(excluded):
    #   1->2 [14,34]=20, model wait [30,34]                              -> 16
    #   2->3 [34,64]=30, union(pause [40,50], hidden [45,55]) = 15, socket outage [58,60], wait [60,64] -> 9
    #   3->4 [64,80]=16, wait [70,80]                                    -> 6
    #   4->5, 5->6, 9->10 involve the learner; 7->8 follows an invitation (m7)
    #   6->7 [100,130]=30, error pause [110,115], wait [120,130]         -> 15
    #   8->9 [160,180]=20, wait [175,180]                                -> 15
    per_char = [16 / 100, 9 / 50, 6 / 80, 15 / 70, 15 / 30]
    # Discussion [10,185] = 175 s: 1x 10-105 (95), 1.5x 105-140 and 150-165 (50), manual 140-150 (10), 2x 165-185 (20).
    expected = {
        "session_id": "s-done",
        "nickname": "Minsu",
        "topic": "Why is summer hotter than winter?",
        "focus": "Why does the angle of sunlight matter?",
        "pipeline": "mock",
        "language": "en",
        "started_at": started_at(JAN10),
        "session_duration_s": 185.0,
        "discussion_duration_s": 175.0,
        "total_turns": 10,
        "agent_turns": 8,
        "user_turns": 2,
        "completed": 1,
        "end_reason": "completed",
        "left_turn": None,
        "left_count": 0,
        "reopen_count": 0,
        "ended_count": 1,
        "avg_dwell_s": round((16 + 9 + 6 + 15 + 15) / 5, 3),
        "dwell_intervals": 5,
        "avg_dwell_per_char_s": round(sum(per_char) / 5, 3),
        "dwell_per_char_late_early_ratio": round(((15 / 70 + 0.5) / 2) / ((0.16 + 0.18) / 2), 3),
        # committed waits first_text - gate: 2, 1, 1.5, 2, 1, 1, 5, 1 (the cancelled x5 is left out)
        "avg_llm_wait_s": round(14.5 / 8, 3),
        "share_speed_0.5": 0.0,
        "share_speed_1": round(95 / 175, 3),
        "share_speed_1.5": round(50 / 175, 3),
        "share_speed_2": round(20 / 175, 3),
        "share_speed_other": 0.0,
        "share_manual": round(10 / 175, 3),
        "avg_speed": round((1 * 95 + 1.5 * 50 + 2 * 20) / 165, 3),
        "pause_count": 1,
        "pause_total_s": 10.0,
        "auto_pause_count": 1,
        "typing_hold_count": 0,
        "typing_hold_s": 0.0,
        "tab_hidden_count": 2,
        "tab_hidden_s": 12.0,  # [45,55] + [183, end 185]
        "panel_open_count": 4,
        "panel_view_s": 72.0,  # [20,50] + [75,80] + [82,84] + [150, end 185], browser clock
        "panel_views_peer0": 3,
        "panel_views_peer1": 2,
        "panel_views_peer2": 0,
        "panel_views_peer3": 0,
        "panel_views_tutor": 1,
        "panel_views_by_name": "Alice=3; Bob=2",
        "invite_count": 2,
        "invite_accepted": 1,
        "invite_skipped": 1,
        "invite_avg_response_s": 10.75,
        "message_count": 2,
        "free_message_count": 1,
        "invited_message_count": 1,
        "message_avg_chars": 30.0,
        # the message at 90 follows the closes at 80 and 84 (both recorded after it, at 95 and 94): counted once
        "messages_within_30s_of_panel_close": 1,
        "input_abandoned_count": 1,
        "topic_rejected_count": 1,
        "error_count": 1,
        "reconnect_count": 1,
        "pre_understanding": 2,
        "post_understanding": 4,
        "understanding_change": 2,
        "post_discovered": 5,
        "post_reuse": 3,
        "post_comment": "재미있었어요, 다시 쓸게요",
        "post_explanation": None,
        "post_survey_count": 1,
        "post_survey_skipped": 0,
    }
    assert row == expected


def test_summarize_takes_unsorted_events(db) -> None:
    events = ur.load_events(db(completed_session))["s-done"]
    assert ur.summarize(list(reversed(events))) == ur.summarize(events)


def test_left_session(db) -> None:
    row = ur.summarize(ur.load_events(db(left_session))["s-left"])
    # The end is the last left's disconnected_at (60), not its server_ts (80) nor the stray event (90).
    assert row["session_duration_s"] == 60.0
    assert row["discussion_duration_s"] == 50.0
    assert (row["completed"], row["end_reason"], row["left_turn"], row["left_count"]) == (0, "left", 2, 2)
    # 1->2 [15,55] = 40, minus the disconnect pause [20,45] and the model wait [50,55]
    assert (row["avg_dwell_s"], row["dwell_intervals"], row["avg_dwell_per_char_s"]) == (10.0, 1, 0.2)
    assert row["dwell_per_char_late_early_ratio"] is None
    assert (row["pause_count"], row["pause_total_s"], row["auto_pause_count"]) == (0, 0.0, 2)
    assert (row["share_speed_1"], row["share_manual"], row["avg_speed"]) == (1.0, 0.0, 1.0)
    assert (row["total_turns"], row["agent_turns"], row["user_turns"]) == (2, 2, 0)
    assert row["avg_llm_wait_s"] == 1.0
    assert row["message_avg_chars"] is None and row["invite_avg_response_s"] is None
    assert row["post_survey_skipped"] == 0 and row["pre_understanding"] is None


def test_session_with_only_session_start(db) -> None:
    def bare(log: Log) -> None:
        log.session("s-bare", JAN20, None).s(0, "session_start", {"topic": "Tides", "language": "en", "pipeline": "csl"})

    row = ur.summarize(ur.load_events(db(bare))["s-bare"])
    counts = {
        "total_turns", "agent_turns", "user_turns", "completed", "left_count", "dwell_intervals", "pause_count",
        "auto_pause_count", "tab_hidden_count", "panel_open_count", "panel_views_peer0", "panel_views_peer1",
        "panel_views_peer2", "panel_views_peer3", "panel_views_tutor", "invite_count", "invite_accepted",
        "invite_skipped", "message_count", "free_message_count", "invited_message_count",
        "messages_within_30s_of_panel_close", "input_abandoned_count", "topic_rejected_count", "error_count",
        "reconnect_count", "post_survey_skipped", "reopen_count", "ended_count", "post_survey_count",
        "typing_hold_count",
    }
    expected = {c: None for c in ur.COLUMNS}
    expected.update({c: 0 for c in counts})
    expected.update(
        session_id="s-bare", topic="Tides", pipeline="csl", language="en", started_at=started_at(JAN20),
        session_duration_s=0.0, end_reason="left_unlogged", left_turn=0, pause_total_s=0.0, tab_hidden_s=0.0,
        typing_hold_s=0.0,
        panel_view_s=0.0,
        panel_views_by_name="",
    )
    assert row == expected


def test_duplicate_surveys_last_one_counts(db) -> None:
    def surveys(log: Log) -> None:
        s = log.session("s-surv", JAN10, "Ana", offset=-5)
        s.s(0, "session_start", {"topic": "t", "language": "en", "pipeline": "mock"})
        s.b(1, "pre_survey", {"understanding": 2})
        s.b(2, "pre_survey", {"understanding": 3, "focus": "Why the angle?"})
        s.b(10, "post_survey_skipped", {"via": "escape"})
        s.b(11, "post_survey", {"understanding": 3, "discovered": 2, "reuse": 2, "comment": "first"})
        s.b(12, "post_survey", {"understanding": 5, "discovered": 4, "reuse": None, "comment": "second"})
        t = log.session("s-skip", JAN10 + 100, "Bo")
        t.s(0, "session_start", {"topic": "t", "language": "en", "pipeline": "mock"})
        t.b(5, "post_survey_skipped", {"via": "button"})

    sessions = ur.load_events(db(surveys))
    row = ur.summarize(sessions["s-surv"])
    assert (row["pre_understanding"], row["post_understanding"], row["understanding_change"]) == (3, 5, 2)
    assert row["focus"] == "Why the angle?"
    assert (row["post_discovered"], row["post_reuse"], row["post_comment"]) == (4, None, "second")
    assert row["post_survey_skipped"] == 0
    skipped = ur.summarize(sessions["s-skip"])
    assert skipped["post_survey_skipped"] == 1 and skipped["post_understanding"] is None


def read_csv(path: Path) -> list[dict[str, str]]:
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline="")))


def test_main_writes_utf8_sig_csv_ordered_by_start(db, tmp_path: Path, capsys) -> None:
    def extra(log: Log) -> None:
        log.session("s-old", JAN10 - 50, "Old").s(0, "phase_changed", {"from": "init", "to": "building"})  # no start
        log.rows.append(("s-bad", "Bad", "session_start", "{not json", None, JAN10 + 5, None))

    path = db(left_session, completed_session, extra)
    out = tmp_path / "out.csv"
    assert ur.main(["--db", str(path), "-o", str(out)]) == 0
    rows = read_csv(out)
    assert list(rows[0]) == ur.COLUMNS
    assert [r["session_id"] for r in rows] == ["s-done", "s-left"]
    assert rows[1]["topic"] == "왜 여름이 더울까?"
    assert rows[0]["post_comment"] == "재미있었어요, 다시 쓸게요"
    assert rows[0]["left_turn"] == "" and rows[1]["left_turn"] == "2"
    err = capsys.readouterr().err
    assert "2 session(s) written" in err and "1 without session_start" in err and "skipped 1 unreadable" in err


def test_main_stdout_has_bom(db, capsysbinary) -> None:
    assert ur.main(["--db", str(db(left_session))]) == 0
    out = capsysbinary.readouterr().out
    assert out.startswith(b"\xef\xbb\xbf")
    assert "왜 여름이 더울까?" in out.decode("utf-8-sig")


def test_exclude_normalizes_like_login(db, tmp_path: Path, capsys) -> None:
    def people(log: Log) -> None:
        for i, nick in enumerate(["Minsu Kim", "ＴＥＡＭ　 Lee", "Guest", None, "Visitor"]):
            log.session(f"s{i}", JAN10 + i, nick).s(0, "session_start", {"topic": "t", "language": "en", "pipeline": "mock"})

    path = db(people)
    names = tmp_path / "team.txt"
    names.write_text("﻿# team\n\nGUEST\n", encoding="utf-8")
    out = tmp_path / "out.csv"
    argv = ["--db", str(path), "--exclude", "  minsu   KIM ", "--exclude", "team lee", "--exclude-file", str(names),
            "-o", str(out)]
    assert ur.main(argv) == 0
    assert [r["session_id"] for r in read_csv(out)] == ["s3", "s4"]
    assert "excluded 3 (nickname 3, anonymous 0" in capsys.readouterr().err
    assert ur.main(argv + ["--skip-anonymous"]) == 0
    assert [r["session_id"] for r in read_csv(out)] == ["s4"]


def test_since_until_filter_on_local_start_date(db, tmp_path: Path) -> None:
    def two_days(log: Log) -> None:
        log.session("early", JAN10, "A").s(0, "session_start", {"topic": "t", "language": "en", "pipeline": "mock"})
        log.session("late", JAN20, "B").s(0, "session_start", {"topic": "t", "language": "en", "pipeline": "mock"})

    path = db(two_days)
    out = tmp_path / "out.csv"
    ur.main(["--db", str(path), "--since", "2026-01-15", "-o", str(out)])
    assert [r["session_id"] for r in read_csv(out)] == ["late"]
    ur.main(["--db", str(path), "--until", "2026-01-15", "-o", str(out)])
    assert [r["session_id"] for r in read_csv(out)] == ["early"]
    ur.main(["--db", str(path), "--since", "2026-01-10", "--until", "2026-01-20", "-o", str(out)])
    assert [r["session_id"] for r in read_csv(out)] == ["early", "late"]


def test_one_failing_session_does_not_stop_the_report(db, tmp_path: Path, monkeypatch, capsys) -> None:
    real = ur.summarize

    def flaky(events: list[dict[str, Any]]):
        if events[0]["session_id"] == "s-left":
            raise RuntimeError("boom")
        return real(events)

    monkeypatch.setattr(ur, "summarize", flaky)
    out = tmp_path / "out.csv"
    assert ur.main(["--db", str(db(left_session, completed_session)), "-o", str(out)]) == 0
    assert [r["session_id"] for r in read_csv(out)] == ["s-done"]
    err = capsys.readouterr().err
    assert "s-left" in err and "boom" in err and "1 failed" in err


def test_bad_payload_values_do_not_crash(db) -> None:
    def messy(log: Log) -> None:
        s = log.session("s-messy", JAN10, "M", offset=2)
        s.s(0, "session_start", {"topic": None})
        s.s(1, "phase_changed", {"to": "discussion", "speed": "fast", "auto": None})
        s.s(2, "turn_displayed", {"role": "tutor"})  # no turn number, no turn_index
        s.s(3, "turn_displayed", {"message_id": "a", "turn_number": 1, "role": "peer", "chars": None}, turn_index=1)
        s.s(4, "turn_displayed", {"message_id": "b", "turn_number": 2, "role": "peer", "chars": "x"}, turn_index=2)
        s.s(5, "turn_generation", {"outcome": "committed", "gate_open_at": True, "first_text_at": "soon"})
        s.s(6, "speed_changed", {"to": None})
        s.b(7, "ks_panel_closed", {})
        s.b(8, "ks_panel_opened", {"role": "peer", "peer_index": 9})
        s.s(9, "paused", {})
        s.s(10, "message_sent", {"text": "hello"})
        s.s(11, "session_end", {"reason": "left", "disconnected_at": "later"}, turn_index=None)
        s.b(12, "post_survey", {"understanding": "five", "comment": 3})

    row = ur.summarize(ur.load_events(db(messy))["s-messy"])
    assert row["session_duration_s"] == 11.0  # disconnected_at unreadable: the left event's own time
    assert row["dwell_intervals"] == 1 and row["avg_dwell_per_char_s"] is None
    assert row["share_speed_other"] == 1.0 and row["avg_speed"] is None
    assert row["message_avg_chars"] == 5.0 and row["panel_views_by_name"] == "?=1"
    assert row["post_understanding"] is None and row["post_comment"] == ""
    assert row["topic"] is None and row["left_turn"] is None


def test_docstring_defines_every_column() -> None:
    doc = ur.__doc__
    for column in ur.COLUMNS:
        if column.startswith("panel_views_peer"):
            continue  # documented as a range
        assert column in doc, column
    assert "panel_views_peer0" in doc and "panel_views_peer3" in doc


# ---------------------------------------------------------------- review findings


def start(s: Session, auto: bool = True, at: float = 0.0) -> None:
    s.s(0, "session_start", {"topic": "t", "language": "en", "pipeline": "mock"})
    s.s(at, "phase_changed", {"from": "ready", "to": "discussion", "speed": 1, "auto": auto})


def turn(s: Session, n: int, gate: float, commit: float, role: str = "peer", first_text: Optional[float] = None,
         chars: int = 50) -> None:
    gen(s, f"m{n}", gate, gate + 1 if first_text is None else first_text, commit)
    shown(s, commit, f"m{n}", n, role, chars)


def test_next_while_paused_ends_the_pause(db) -> None:
    def manual(log: Log) -> None:
        # Manual mode. m2 (the tutor) invites; "next" passes on it and pauses (cause step), as the orchestrator
        # does; every later "next" shows a turn while the status stays paused.
        s = log.session("s-manual", JAN10, "A")
        start(s, auto=False, at=10)
        turn(s, 1, 10, 12)
        turn(s, 2, 20, 22, role="tutor")
        s.s(22.1, "tutor_invite_shown", {"turn_id": "m2", "turn_number": 2}, turn_index=2)
        s.s(30, "step_requested", {"status": "waiting_user"})
        s.s(30, "tutor_invite_skipped", {"turn_id": "m2", "via": "next", "response_s": 7.9})
        s.s(30, "paused", {"cause": "step", "from": "waiting_user"})
        turn(s, 3, 30, 32)
        s.s(45, "step_requested", {"status": "paused"})
        turn(s, 4, 45, 47)
        s.s(60, "step_requested", {"status": "paused"})
        turn(s, 5, 60, 62)
        s.s(70, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"})

    def auto_steps(log: Log) -> None:
        # Auto mode: the pause button at 5, then "next" twice while paused, resume at 40.
        s = log.session("s-steps", JAN10 + 100, "B")
        start(s)
        turn(s, 1, 0, 2)
        s.s(5, "paused", {"cause": "user", "from": "running"})
        s.s(15, "step_requested", {"status": "paused"})
        turn(s, 2, 15, 17)
        s.s(30, "step_requested", {"status": "paused"})
        turn(s, 3, 30, 32)
        s.s(40, "resumed", {"cause": "user", "to": "running", "paused_s": 35})
        turn(s, 4, 45, 47)
        s.s(50, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"})

    def held(log: Log) -> None:
        # No "next": the pause stays whole. h2 was already being generated when the pause began; h3's
        # gate_open_at (20) lies inside the pause without any step (a log from a server build before gate_open_at
        # waited for the resume). A gate inside a pause is no evidence of "next".
        s = log.session("s-held", JAN10 + 200, "C")
        start(s)
        turn(s, 1, 0, 2)
        gen(s, "m2", 8, 9, 12)
        s.s(10, "paused", {"cause": "user", "from": "running"})
        shown(s, 12, "m2", 2, "peer", 50)
        s.s(30, "resumed", {"cause": "user", "to": "running", "paused_s": 20})
        turn(s, 3, 20, 33, first_text=31)
        s.s(40, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"})

    sessions = ur.load_events(db(manual, auto_steps, held))
    row = ur.summarize(sessions["s-manual"])
    # 1->2 [12,22] - wait [20,22] = 8; 2->3 follows the invitation; 3->4 [32,47] - [45,47] = 13; 4->5 likewise 13.
    # Before the fix the step pause [30, END] swallowed 3->4 and 4->5: 8, 0, 0.
    assert (row["avg_dwell_s"], row["dwell_intervals"]) == (round(34 / 3, 3), 3)
    assert (row["pause_count"], row["pause_total_s"], row["auto_pause_count"]) == (0, 0.0, 1)
    assert row["share_manual"] == 1.0

    row = ur.summarize(sessions["s-steps"])
    # The pause ends at the first "next" (15): 1->2 [2,17] - union([5,15], wait [15,17]) = 3;
    # 2->3 [17,32] - [30,32] = 13; 3->4 [32,47] - [45,47] = 13. Before: 3, 0, 5 and a 35 s pause.
    assert (row["avg_dwell_s"], row["dwell_intervals"]) == (round(29 / 3, 3), 3)
    assert (row["pause_count"], row["pause_total_s"], row["auto_pause_count"]) == (1, 10.0, 0)

    row = ur.summarize(sessions["s-held"])
    # 1->2 [2,12] - union(pause [10,12], wait [8,12]) = 6; 2->3 [12,33] - union([12,30], [20,33]) = 0.
    assert (row["avg_dwell_s"], row["dwell_intervals"]) == (3.0, 2)
    assert (row["pause_count"], row["pause_total_s"]) == (1, 20.0)  # a cut at the gate (20) would give 10


def test_panel_closed_by_a_reload(db) -> None:
    def reloaded(log: Log) -> None:
        # The page is reloaded with the panel open: no ks_panel_closed. The unloading page logs tab_hidden,
        # the new one logs its visibility on mount (initial: true), then the learner opens the panel again.
        s = log.session("s-reload", JAN10, "A", offset=-30)  # the browser clock is 30 s ahead
        s.s(0, "session_start", {"topic": "t", "language": "en", "pipeline": "mock"})
        s.b(20, "ks_panel_opened", {"peer_id": "p0", "peer_name": "Alice", "role": "peer", "peer_index": 0})
        s.b(50, "tab_hidden", {"page": "chat"})
        s.b(52, "tab_visible", {"page": "chat", "initial": True})
        s.b(100, "ks_panel_opened", {"peer_id": "p1", "peer_name": "Bob", "role": "peer", "peer_index": 1})
        s.b(110, "ks_panel_closed", {"peer_id": "p1", "open_s": 10})
        s.s(200, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"})

    def no_marker(log: Log) -> None:
        # No mount event: a second ks_panel_opened while open means a close was lost; the old interval ends at
        # the last tab_hidden since it opened, not at the new open or the later close.
        s = log.session("s-lost", JAN10 + 300, "B")
        s.s(0, "session_start", {"topic": "t", "language": "en", "pipeline": "mock"})
        s.b(20, "ks_panel_opened", {"peer_id": "p0", "peer_name": "Alice", "role": "peer", "peer_index": 0})
        s.b(50, "tab_hidden", {"page": "chat"})
        s.b(60, "input_started", {"context": "free"})
        s.b(100, "ks_panel_opened", {"peer_id": "p1", "peer_name": "Bob", "role": "peer", "peer_index": 1})
        s.b(110, "ks_panel_closed", {"peer_id": "p1", "open_s": 10})
        s.s(200, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"})

    def no_hidden(log: Log) -> None:
        # A mount with no tab_hidden from the old page: closed at the old page's last event (40). The reopened
        # panel is never closed: it runs to END.
        s = log.session("s-mount", JAN10 + 600, "C")
        s.s(0, "session_start", {"topic": "t", "language": "en", "pipeline": "mock"})
        s.b(20, "ks_panel_opened", {"peer_id": "p0", "peer_name": "Alice", "role": "peer", "peer_index": 0})
        s.b(40, "input_started", {"context": "free"})
        s.b(70, "tab_visible", {"page": "chat", "initial": True})
        s.b(100, "ks_panel_opened", {"peer_id": "p1", "peer_name": "Bob", "role": "peer", "peer_index": 1})
        s.s(200, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"})

    sessions = ur.load_events(db(reloaded, no_marker, no_hidden))
    row = ur.summarize(sessions["s-reload"])
    assert (row["panel_view_s"], row["panel_open_count"], row["panel_views_by_name"]) == (40.0, 2, "Alice=1; Bob=1")
    assert (row["tab_hidden_count"], row["tab_hidden_s"]) == (1, 2.0)  # closed by the new page's mount event
    assert ur.summarize(sessions["s-lost"])["panel_view_s"] == 40.0  # was 90 (20 -> 110)
    assert ur.summarize(sessions["s-mount"])["panel_view_s"] == 120.0  # 20 -> 40, then 100 -> END 200


def test_reload_tab_hidden_is_closed_by_the_mount_event(db) -> None:
    # Finding: a reload's tab_hidden would stay open to END. The frontend logs the visibility on mount
    # (initial: true), which closes it; the script only has to treat it as an ordinary tab_visible.
    def reload(log: Log) -> None:
        s = log.session("s-r", JAN10, "A", offset=25)
        start(s)
        for n in range(1, 12):  # a turn every 10 s: 8 s reading, 2 s model wait
            turn(s, n, 10 * n - 2, 10 * n)
        s.b(50, "tab_hidden", {"page": "chat"})
        s.s(50.2, "paused", {"cause": "disconnect", "from": "running"})
        s.b(50.9, "tab_visible", {"page": "chat", "initial": True})
        s.s(51, "resumed", {"cause": "reconnect", "to": "running", "paused_s": 0.8})
        s.s(115, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"})

    row = ur.summarize(ur.load_events(db(reload))["s-r"])
    assert (row["tab_hidden_count"], row["tab_hidden_s"]) == (1, 0.9)
    # 10 intervals of 8 s, except [50,60]: minus union(hidden [50,50.9], pause [50.2,51], wait [58,60]) = 3 -> 7.
    assert (row["avg_dwell_s"], row["dwell_intervals"]) == (7.9, 10)


def test_undecodable_text_does_not_stop_the_report(tmp_path: Path, capsys) -> None:
    path = Log().write(tmp_path / "bad.db")
    db = sqlite3.connect(path)
    insert = ("INSERT INTO usage_events (session_id, nickname, event_type, payload, client_ts, server_ts, turn_index) "
              "VALUES ")
    db.execute(insert + "('ok', 'A', 'session_start', '{\"topic\": \"fine\"}', NULL, ?, 0)", (JAN10,))
    # Not valid UTF-8 in TEXT cells (another tool wrote them): the nickname, and a topic inside the payload.
    db.execute(insert + "('s1', CAST(X'BAB9' AS TEXT), 'session_start', "
                        "CAST(X'7B22746F706963223A22BA227D' AS TEXT), NULL, ?, 0)", (JAN10 + 10,))
    # A lone surrogate, escaped in the JSON text: json.loads accepts it, UTF-8 cannot encode it.
    db.execute(insert + "('s2', 'B', 'session_start', '{\"topic\": \"t\"}', NULL, ?, 0)", (JAN10 + 20,))
    db.execute(insert + "('s2', 'B', 'post_survey', ?, ?, ?, 0)",
               ('{"understanding": 4, "comment": "lone \\ud800"}', JAN10 + 21, JAN10 + 21))
    db.commit()
    db.close()

    out = tmp_path / "out.csv"
    assert ur.main(["--db", str(path), "-o", str(out)]) == 0
    rows = read_csv(out)
    assert [r["session_id"] for r in rows] == ["ok", "s1", "s2"]
    assert rows[1]["nickname"] == "��" and rows[1]["topic"] == "�"
    assert rows[2]["post_comment"] == "lone ?" and rows[2]["post_understanding"] == "4"
    assert "3 session(s) written" in capsys.readouterr().err
    assert ur.main(["--db", str(path)]) == 0  # stdout as well
    assert "lone ?" in capsys.readouterr().out


def test_exclude_file_encodings(db, tmp_path: Path, capsys) -> None:
    def people(log: Log) -> None:
        for i, nick in enumerate(["민수", "지우", "Visitor"]):
            log.session(f"s{i}", JAN10 + i, nick).s(0, "session_start", {"topic": "t", "language": "ko", "pipeline": "csl"})

    path = db(people)
    out = tmp_path / "out.csv"
    names = tmp_path / "team.txt"
    for encoding in ("cp949", "utf-16", "utf-8-sig"):  # Korean Windows ANSI, Notepad "Unicode", UTF-8 with BOM
        names.write_bytes("민수\n지우\n".encode(encoding))
        assert ur.main(["--db", str(path), "--exclude-file", str(names), "-o", str(out)]) == 0, encoding
        assert [r["session_id"] for r in read_csv(out)] == ["s2"], encoding
        err = capsys.readouterr().err
        assert ("read it as cp949" in err) == (encoding == "cp949")
    names.write_bytes(b"\xff\xff\xff\n")  # neither UTF-8 nor cp949
    assert ur.main(["--db", str(path), "--exclude-file", str(names), "-o", str(out)]) == 2
    assert "cannot read" in capsys.readouterr().err


def test_wal_copy_is_read_without_side_files(tmp_path: Path, capsys) -> None:
    folder = tmp_path / "copy"
    folder.mkdir()
    path = Log().write(folder / "csl.db")
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("INSERT INTO usage_events (session_id, nickname, event_type, payload, client_ts, server_ts, turn_index) "
               "VALUES ('w', 'A', 'session_start', '{\"topic\": \"wal\"}', NULL, ?, 0)", (JAN10,))
    db.commit()
    db.close()
    side = [folder / "csl.db-wal", folder / "csl.db-shm"]
    assert ur.is_wal(path) and not any(p.exists() for p in side)  # what `.backup` leaves on Linux

    out = tmp_path / "out.csv"
    assert ur.main(["--db", str(path), "-o", str(out)]) == 0
    assert [r["topic"] for r in read_csv(out)] == ["wal"]
    assert not any(p.exists() for p in side)  # mode=ro alone created both and left them behind
    if os.geteuid() != 0:  # root ignores directory permissions
        folder.chmod(0o555)
        try:
            assert ur.main(["--db", str(path), "-o", str(out)]) == 0  # was "attempt to write a readonly database"
        finally:
            folder.chmod(0o755)
        assert [r["topic"] for r in read_csv(out)] == ["wal"]

    # A database that is open elsewhere (the live one) keeps its newest rows in the -wal file: those must be read.
    live = sqlite3.connect(path)
    live.execute("PRAGMA wal_autocheckpoint=0")
    live.execute("INSERT INTO usage_events (session_id, nickname, event_type, payload, client_ts, server_ts, turn_index) "
                 "VALUES ('v', 'B', 'session_start', '{\"topic\": \"in wal\"}', NULL, ?, 0)", (JAN10 + 1,))
    live.commit()
    try:
        assert (folder / "csl.db-wal").stat().st_size > 0
        assert sorted(ur.load_events(path)) == ["v", "w"]
    finally:
        live.close()


def test_formula_like_text_is_escaped_for_excel(db, tmp_path: Path) -> None:
    def risky(log: Log) -> None:
        s = log.session("-f1", JAN10, "=cmd", offset=0)  # ids are hex in practice; never escaped anyway
        s.s(0, "session_start", {"topic": "-40도와 -40°F가 같은 이유는?", "language": "ko", "pipeline": "csl"})
        s.b(1, "pre_survey", {"understanding": 4})
        s.b(2, "post_survey", {"understanding": 2, "discovered": 3, "reuse": 3, "comment": "+1 좋았어요"})

    path = db(risky)
    out = tmp_path / "out.csv"
    assert ur.main(["--db", str(path), "-o", str(out)]) == 0
    row = read_csv(out)[0]
    assert (row["nickname"], row["topic"], row["post_comment"]) == ("'=cmd", "'-40도와 -40°F가 같은 이유는?", "'+1 좋았어요")
    assert row["understanding_change"] == "-2"  # a number, not text: unchanged
    assert row["session_id"] == "-f1"  # only the free-text columns are escaped
    assert ur.main(["--db", str(path), "--raw-text", "-o", str(out)]) == 0
    row = read_csv(out)[0]
    assert (row["nickname"], row["topic"], row["post_comment"]) == ("=cmd", "-40도와 -40°F가 같은 이유는?", "+1 좋았어요")


def test_non_string_ids_only_skip_the_event(db, tmp_path: Path, capsys) -> None:
    def odd(log: Log) -> None:
        s = log.session("s-ids", JAN10, "A")
        start(s)
        s.s(10, "turn_displayed", {"message_id": ["x"], "turn_number": 1, "role": "peer", "chars": 50}, turn_index=1)
        s.s(10.5, "tutor_invite_shown", {"turn_id": [1]})  # no usable id and no turn number: ignored
        s.s(20, "turn_generation", {"turn_id": {"a": 1}, "outcome": "committed", "gate_open_at": s.at(15),
                                    "first_text_at": s.at(16), "committed_at": s.at(20)})
        shown(s, 20, "m2", 2, "peer", 50)
        s.s(30, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"})

    path = db(odd)
    row = ur.summarize(ur.load_events(path)["s-ids"])
    # The generation's id is unusable, so it is no model wait for m2: the whole [10,20] is dwell.
    assert (row["total_turns"], row["dwell_intervals"], row["avg_dwell_s"], row["avg_llm_wait_s"]) == (2, 1, 10.0, 1.0)
    assert row["invite_count"] == 1
    assert ur.main(["--db", str(path), "-o", str(tmp_path / "out.csv")]) == 0
    assert "failed" not in capsys.readouterr().err


# ---------------------------------------------------------------- after the full-diff review


def test_unlogged_leave_late_events_and_page_events(db) -> None:
    def session(log: Log) -> None:
        s = log.session("s-page", JAN10, "Ana")
        start(s, at=10)
        turn(s, 1, 10, 15)
        s.b(20, "ks_panel_opened", {"peer_id": "p0", "peer_name": "A", "role": "peer", "peer_index": 0, "from": "list"})
        s.b(22, "input_started", {"context": "free"})
        # The learner went to My page and came back: the page logs the panel and the draft leaving and returning.
        s.b(30, "ks_panel_closed", {"peer_id": "p0", "open_s": 10, "via": "page_left"})
        s.b(30, "input_abandoned", {"context": "free", "max_chars": 5, "via": "page_left"})
        s.s(30, "paused", {"cause": "disconnect", "from": "running"})
        s.s(60, "session_end", {"reason": "left", "end_reason": None, "phase": "discussion",
                                "disconnected_at": s.at(30), "close_code": 1001}, turn_index=1)
        s.s(70, "session_resumed", {"away_s": 40, "phase": "discussion"})
        s.s(70, "resumed", {"cause": "reconnect", "to": "running", "paused_s": 40})
        s.b(70, "tab_visible", {"page": "chat", "initial": True})
        s.b(70, "ks_panel_opened", {"peer_id": "p0", "peer_name": "A", "role": "peer", "peer_index": 0,
                                    "from": "page_shown"})
        s.b(70, "input_started", {"context": "free", "via": "page_shown"})
        s.b(75, "ks_panel_closed", {"peer_id": "p0", "open_s": 5})
        s.b(76, "input_abandoned", {"context": "free", "max_chars": 7})
        turn(s, 2, 80, 85)
        s.s(86, "message_sent", {"message_id": "m3", "turn_number": 3, "text": "hi", "chars": 2, "context": "free",
                                 "prev_speaker_id": "x", "prev_speaker_name": "x", "prev_role": "peer",
                                 "prev_turn_index": 2}, turn_index=2)
        shown(s, 86, "m3", 3, "user", 2)
        s.s(90, "error", {"code": "x", "message": "x", "recoverable": True, "source": "session"})
        # Then nothing: the server restarted and the learner never came back (no second session_end).
        turn(s, 4, 95, 100)

    row = ur.summarize(ur.load_events(db(session))["s-page"])
    # The leave at 30 was followed by a return, so it does not end the session: the last event (100) does.
    assert (row["completed"], row["end_reason"], row["left_turn"], row["left_count"]) == (0, "left_unlogged", 4, 1)
    assert row["session_duration_s"] == 100.0
    assert row["panel_view_s"] == 15.0  # [20,30] + [70,75]
    assert row["panel_open_count"] == 1 and row["panel_views_peer0"] == 1
    assert row["messages_within_30s_of_panel_close"] == 1  # 86 is within 30 s of the learner's close at 75
    assert row["input_abandoned_count"] == 1  # the page_left draft is not an erased one
    assert row["error_count"] == 1


def test_counts_stop_at_the_session_end(db) -> None:
    def session(log: Log) -> None:
        s = log.session("s-late", JAN10, "Bo", offset=7)
        start(s, at=10)
        turn(s, 1, 10, 15)
        s.b(16, "tab_hidden", {"page": "chat"})
        s.b(18, "tab_visible", {"page": "chat"})
        s.s(20, "phase_changed", {"from": "discussion", "to": "ended", "reason": "completed", "speed": 1, "auto": True})
        s.s(20, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"}, turn_index=1)
        s.b(25, "post_survey", {"understanding": 3, "discovered": 3, "reuse": 3, "comment": ""})
        # The tab stays open on the finished session.
        s.b(600, "tab_hidden", {"page": "chat"})
        s.b(900, "tab_visible", {"page": "chat"})
        s.b(1200, "socket_reconnect", {"attempts": 1, "offline_s": 2})
        s.s(1300, "error", {"code": "invalid_command", "message": "x", "recoverable": True, "source": "session"})
        s.b(1400, "input_abandoned", {"context": "free", "max_chars": 3})

    row = ur.summarize(ur.load_events(db(session))["s-late"])
    assert (row["tab_hidden_count"], row["tab_hidden_s"]) == (1, 2.0)
    assert (row["reconnect_count"], row["error_count"], row["input_abandoned_count"]) == (0, 0, 0)
    assert row["post_understanding"] == 3 and row["session_duration_s"] == 20.0


COMPLETED = {"reason": "completed", "end_reason": "completed", "phase": "discussion"}


def failed(s: Session, turn_id: str, gate: Optional[float], at: float, outcome: str = "error") -> None:
    """A turn_generation that did not commit, logged when the attempt ended (at)."""
    s.s(at, "turn_generation", {
        "turn_id": turn_id, "speaker_id": "x", "speaker_role": "peer", "outcome": outcome,
        "started_at": s.at(gate if gate is not None else at), "speaker_selected_at": None,
        "gate_open_at": s.at(gate) if gate is not None else None, "shown_at": s.at(gate) if gate is not None else None,
        "first_text_at": None, "generated_at": None, "committed_at": None, "chars": None, "turn_number": None,
    })


def test_failed_attempts_time_away_and_server_downtime_are_not_reading(db) -> None:
    def failed_then(how: str):
        def session(log: Log) -> None:
            # Turn 1 shows at 2; its gap runs out at 8 and the typing indicator shows until the model call
            # times out at 90. The learner goes on at 100 ("next" or resume); turn 2 commits at 105.
            s = log.session(f"s-fail-{how}", JAN10, "A")
            start(s)
            turn(s, 1, 0, 2)
            failed(s, "x2", 8, 90)
            s.s(90, "paused", {"cause": "error", "from": "running"})
            if how == "next":
                s.s(100, "step_requested", {"status": "paused"})
            else:
                s.s(100, "resumed", {"cause": "user", "to": "running", "paused_s": 10})
            turn(s, 2, 100, 105)
            s.s(110, "session_end", COMPLETED)
        return session

    def away_while_paused(log: Log) -> None:
        # Paused at 5, "next" at 10 (the pause counts until then); the learner leaves at 20 while the status is
        # still paused, so no disconnect pause is logged; back at 320, resume at 330.
        s = log.session("s-away", JAN10 + 100, "B")
        start(s)
        turn(s, 1, 0, 2)
        s.s(5, "paused", {"cause": "user", "from": "running"})
        s.s(10, "step_requested", {"status": "paused"})
        turn(s, 2, 10, 12)
        s.s(40, "session_end", {"reason": "left", "end_reason": None, "phase": "discussion",
                                "disconnected_at": s.at(20), "close_code": 1001}, turn_index=2)
        s.s(320, "session_resumed", {"away_s": 300, "phase": "discussion"})
        s.s(330, "resumed", {"cause": "user", "to": "running", "paused_s": 325})
        turn(s, 3, 330, 335)
        s.s(340, "session_end", COMPLETED)

    def restored(sid: str, reconnect: bool):
        def session(log: Log) -> None:
            # The server stops at 3 with the discussion running and is back at 33: the session comes back
            # paused (cause restore). The browser's socket dropped at 3 and reconnects at 33.5.
            s = log.session(sid, JAN10 + 200, "C", offset=7)
            start(s)
            turn(s, 1, 0, 2)
            s.s(33, "paused", {"cause": "restore", "from": "running"})
            if reconnect:
                s.b(33.5, "socket_reconnect", {"attempts": 3, "offline_s": 30.5})
            s.s(40, "resumed", {"cause": "user", "to": "running", "paused_s": 7})
            turn(s, 2, 40, 45)
            s.s(50, "session_end", COMPLETED)
        return session

    sessions = ur.load_events(db(
        failed_then("next"), failed_then("resume"), away_while_paused,
        restored("s-restore", True), restored("s-restore-noclient", False),
    ))
    for how in ("next", "resume"):
        row = ur.summarize(sessions[f"s-fail-{how}"])
        # [2,105] - union(failed attempt [8,90], error pause [90,100], wait [100,105]) = 6, either way.
        assert (row["avg_dwell_s"], row["dwell_intervals"]) == (6.0, 1), how
        assert row["avg_llm_wait_s"] == 1.0  # committed turns only
    row = ur.summarize(sessions["s-away"])
    # 1->2 [2,12] - union([5,10], [10,12]) = 3; 2->3 [12,335] - union(away [20,320], [330,335]) = 18.
    assert (row["avg_dwell_s"], row["dwell_intervals"]) == (10.5, 2)
    row = ur.summarize(sessions["s-restore"])
    # The restore pause starts when the socket dropped (3): [2,45] - union([3,40], [40,45]) = 1.
    assert (row["avg_dwell_s"], row["auto_pause_count"]) == (1.0, 1)
    row = ur.summarize(sessions["s-restore-noclient"])
    # No reconnect from the browser: from the session's last event before it (turn 1 shown at 2).
    assert row["avg_dwell_s"] == 0.0


def test_an_outage_while_already_paused_is_not_reading(db) -> None:
    def manual(log: Log) -> None:
        # Manual mode: "next" passed on the invitation (status paused from then on); the server is down from 40
        # to 340, which logs no pause because the status was not running; the browser's socket reconnects.
        s = log.session("s-out-manual", JAN10, "A", offset=5)
        start(s, auto=False, at=10)
        turn(s, 1, 10, 12)
        turn(s, 2, 20, 22, role="tutor")
        s.s(22.1, "tutor_invite_shown", {"turn_id": "m2", "turn_number": 2}, turn_index=2)
        s.s(30, "step_requested", {"status": "waiting_user"})
        s.s(30, "paused", {"cause": "step", "from": "waiting_user"})
        turn(s, 3, 30, 32)
        s.b(340, "socket_reconnect", {"attempts": 6, "offline_s": 300})
        s.s(350, "step_requested", {"status": "paused"})
        turn(s, 4, 350, 351)
        s.s(360, "session_end", COMPLETED)

    row = ur.summarize(ur.load_events(db(manual))["s-out-manual"])
    # 1->2 [12,22] - [20,22] = 8; 3->4 [32,351] - union(outage [40,340], wait [350,351]) = 18.
    assert (row["avg_dwell_s"], row["dwell_intervals"]) == (13.0, 2)
    assert row["reconnect_count"] == 1


def _post(s: Session, t: float, round_: int, understanding: int, explanation: str) -> None:
    s.b(t, "post_survey", {"understanding": understanding, "discovered": 3, "reuse": 3, "comment": "",
                           "explanation": explanation, "round": round_})


def test_ended_reopened_and_ended_again(db) -> None:
    def reopened(log: Log) -> None:
        s = log.session("s-reopen", JAN10, "Ana")
        s.s(0, "session_start", {"topic": "t", "language": "ko", "pipeline": "csl"})
        s.s(10, "phase_changed", {"from": "ready", "to": "discussion", "speed": 1, "auto": True})
        gen(s, "m1", 10, 12, 14)
        shown(s, 14, "m1", 1, "tutor", 100)
        gen(s, "m2", 18, 19, 20)
        shown(s, 20, "m2", 2, "peer", 50)
        s.s(25, "paused", {"cause": "user", "from": "running"})
        s.s(30, "session_end", {"reason": "user_ended", "end_reason": "user", "phase": "discussion"}, turn_index=2)
        _post(s, 32, 0, 3, "first")
        s.s(100, "session_reopened", {"reopens": 1, "turn_limit": 62, "previous_turn_limit": 60})
        s.s(100, "resumed", {"cause": "reopen", "to": "running", "paused_s": 75})
        s.s(100, "phase_changed", {"from": "ended", "to": "discussion", "reason": "reopened", "speed": 1, "auto": True})
        gen(s, "m3", 100, 102, 104)
        shown(s, 104, "m3", 3, "peer", 40)
        s.s(120, "session_end", {"reason": "completed", "end_reason": "completed", "phase": "discussion"})
        _post(s, 125, 1, 4, "second")

    row = ur.summarize(ur.load_events(db(reopened))["s-reopen"])
    # END is the last end without a reopen after it; the 70 s it stood ended are not discussion time.
    assert (row["session_duration_s"], row["discussion_duration_s"]) == (120.0, 40.0)
    assert (row["completed"], row["end_reason"], row["left_turn"], row["left_count"]) == (1, "completed", None, 0)
    assert (row["reopen_count"], row["ended_count"]) == (1, 2)
    # The pause ends with the discussion at 30 (5 s), not at the reopen's resumed.
    assert (row["pause_count"], row["pause_total_s"]) == (1, 5.0)
    # 1->2: [14, 20] minus the wait [18, 20] = 4. 2->3: [20, 104] minus the pause, the ended time and the wait,
    # [25, 104] = 79, leaves 5.
    assert (row["dwell_intervals"], row["avg_dwell_s"]) == (2, 4.5)
    assert (row["share_speed_1"], row["avg_speed"]) == (1.0, 1.0)
    # Every end has its survey; the columns show the last one.
    assert (row["post_survey_count"], row["post_understanding"], row["post_explanation"]) == (2, 4, "second")


def test_reopened_then_left(db) -> None:
    def left(log: Log) -> None:
        s = log.session("s-reopen-left", JAN10, "Ana")
        s.s(0, "session_start", {"topic": "t", "language": "ko", "pipeline": "csl"})
        s.s(10, "phase_changed", {"from": "ready", "to": "discussion", "speed": 1, "auto": True})
        shown(s, 14, "m1", 1, "tutor", 100)
        s.s(30, "session_end", {"reason": "completed", "end_reason": "turn_limit", "phase": "discussion"})
        s.s(40, "session_reopened", {"reopens": 1, "turn_limit": 61, "previous_turn_limit": 1})
        s.s(40, "phase_changed", {"from": "ended", "to": "discussion", "reason": "reopened", "speed": 1, "auto": True})
        shown(s, 50, "m2", 2, "peer", 30)
        s.s(90, "session_end", {"reason": "left", "end_reason": None, "phase": "discussion",
                                "disconnected_at": s.at(70), "close_code": 1001}, turn_index=2)

    row = ur.summarize(ur.load_events(db(left))["s-reopen-left"])
    assert (row["completed"], row["end_reason"], row["left_turn"], row["left_count"]) == (0, "left", 2, 1)
    assert (row["session_duration_s"], row["discussion_duration_s"], row["reopen_count"]) == (70.0, 50.0, 1)
    assert row["ended_count"] == 1  # it did reach an end once, before the reopen


def test_the_old_end_button_rows_count_as_ended(db) -> None:
    # Before user_ended existed, /dev's end button was logged as reason "left" with end_reason "user".
    def old(log: Log) -> None:
        s = log.session("s-old-end", JAN10, "Ana")
        s.s(0, "session_start", {"topic": "t", "language": "ko", "pipeline": "mock"})
        s.s(10, "phase_changed", {"from": "ready", "to": "discussion", "speed": 1, "auto": True})
        s.s(30, "session_end", {"reason": "left", "end_reason": "user", "phase": "discussion"})
        s.s(60, "tab_hidden", {"page": "chat"})

    row = ur.summarize(ur.load_events(db(old))["s-old-end"])
    assert (row["completed"], row["end_reason"], row["left_turn"], row["left_count"]) == (1, "user", None, 0)
    assert (row["session_duration_s"], row["ended_count"]) == (30.0, 1)


def test_an_explanation_is_kept_as_text_in_excel() -> None:
    row = {c: None for c in ur.COLUMNS} | {"post_explanation": "-기울기 때문"}
    assert "'-기울기 때문" in ur.to_csv([row])


def test_typing_holds(db) -> None:
    def typed(log: Log) -> None:
        # Auto mode. The learner types from 15 to 25 and empties the box (m2 waits: its gate opens at the
        # release); from 40 they type again and send at 50 (m4 is their message). A hold still on at the end
        # (from 70) is closed at END.
        s = log.session("s-typed", JAN10, "A")
        start(s)
        turn(s, 1, 0, 2)
        s.s(15, "typing_hold_started", {"status": "running", "auto": True, "speed": 1})
        s.s(25, "typing_hold_ended", {"via": "cleared", "held_s": 10})
        turn(s, 2, 25, 27)
        turn(s, 3, 35, 37)
        s.s(40, "typing_hold_started", {"status": "running", "auto": True, "speed": 1})
        s.s(50, "message_sent", {"message_id": "m4", "turn_number": 4, "chars": 5, "context": "free"})
        s.s(50, "typing_hold_ended", {"via": "message", "held_s": 10})
        shown(s, 50, "m4", 4, "user", 5)
        turn(s, 5, 50, 55)
        s.s(70, "typing_hold_started", {"status": "running", "auto": True, "speed": 1})
        s.s(80, "session_end", COMPLETED)

    row = ur.summarize(ur.load_events(db(typed))["s-typed"])
    assert (row["typing_hold_count"], row["typing_hold_s"]) == (3, 30.0)
    # 1->2 [2,27] - union(hold [15,25], wait [25,27]) = 13; 2->3 [27,37] - wait [35,37] = 8. 3->4 and 4->5
    # involve the learner's message: no reading interval.
    assert (row["avg_dwell_s"], row["dwell_intervals"]) == (10.5, 2)
