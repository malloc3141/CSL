"""The usage log of the user study (docs/USAGE_LOG.md): what the server records, and that browser log
events never disturb the session."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import sqlite3

from fastapi.testclient import TestClient

from app.main import create_app
from app.orchestrator import SessionRegistry
from app.pipeline.csl import CslInitPipeline
from helpers import Client, fast_mock, make_settings, to_discussion
from test_baseline import fake_llm  # noqa: F401  (fixture)


def of(rows: list[dict], event_type: str) -> list[dict]:
    return [r for r in rows if r["event_type"] == event_type]


async def test_a_completed_session_is_logged(tmp_path, store):
    # A reading gap, so that the pause lands while the discussion is still running.
    registry = SessionRegistry(make_settings(tmp_path, pace_base_seconds=0.05), store, fast_mock())
    try:
        await _completed_session(registry, store)
    finally:
        await registry.stop()


async def _completed_session(registry: SessionRegistry, store):
    runner = registry.create("여름은 왜 더운가", "ko", nickname="민수")
    c = Client(runner)
    await to_discussion(c)
    await c.until("message.completed")
    c.send("control.set_pace", speed=2.0)
    c.send("control.set_pace", auto=False)
    c.send("control.set_pace", auto=True)
    c.send("control.pause")
    await c.until("status.changed", lambda d: d["status"] == "paused")
    c.send("control.resume")
    invited = await c.until("user.invited")
    said = "  자전축이 기울어져서 햇빛이 더 수직에 가까운 각도로 들어오고 낮도 길어져요. "
    c.send("user.message", text=said)
    await c.until("phase.changed", lambda d: d["phase"] == "ended")
    rows = await store.list_usage(runner.session.id)
    s = runner.session

    assert all(r["nickname"] == "민수" and r["client_ts"] is None for r in rows)
    assert rows[0]["event_type"] == "session_start" and rows[0]["payload"]["topic"] == "여름은 왜 더운가"
    assert [(r["payload"]["from"], r["payload"]["to"]) for r in of(rows, "phase_changed")] == [
        ("init", "building"), ("building", "ready"), ("ready", "discussion"), ("discussion", "ended")]
    assert of(rows, "phase_changed")[2]["payload"]["speed"] == 1.0

    displayed = of(rows, "turn_displayed")
    assert [r["turn_index"] for r in displayed] == list(range(1, s.turn_count + 1))
    assert displayed[0]["payload"]["chars"] == len(s.transcript[0].text)
    generated = [r["payload"] for r in of(rows, "turn_generation") if r["payload"]["outcome"] == "committed"]
    assert len(generated) == s.turn_count - 1  # every agent message
    for g in generated:
        assert g["started_at"] <= g["speaker_selected_at"] <= g["shown_at"] <= g["committed_at"]
        assert g["gate_open_at"] is not None and g["first_text_at"] is not None and g["chars"] > 0

    assert [r["payload"] for r in of(rows, "speed_changed")] == [{"from": 1.0, "to": 2.0, "auto": True}]
    assert [(r["payload"]["from"], r["payload"]["to"]) for r in of(rows, "auto_advance_changed")] == [
        (True, False), (False, True)]
    assert of(rows, "paused")[0]["payload"]["cause"] == "user"
    assert of(rows, "resumed")[0]["payload"]["cause"] == "user"
    assert of(rows, "resumed")[0]["payload"]["paused_s"] >= 0

    assert [r["payload"]["turn_id"] for r in of(rows, "tutor_invite_shown")] == [invited["turnId"]]
    sent = of(rows, "message_sent")[0]
    assert sent["payload"]["text"] == said and sent["payload"]["chars"] == len(said.strip())
    assert sent["payload"]["context"] == "invited" and sent["payload"]["prev_role"] == "tutor"
    assert sent["payload"]["prev_turn_index"] == sent["turn_index"] == 15 and sent["payload"]["turn_number"] == 16
    accepted = of(rows, "tutor_invite_accepted")[0]["payload"]
    assert accepted["turn_id"] == invited["turnId"] and accepted["response_s"] >= 0

    end = of(rows, "session_end")
    assert [r["payload"]["reason"] for r in end] == ["completed"] and end[0]["payload"]["end_reason"] == "completed"
    assert end[0]["turn_index"] == s.turn_count
    # The serving layer's own log is unchanged: no usage events in it.
    assert not any(e["type"].startswith("client.log") for e in await store.list_events(s.id))


async def test_passing_on_an_invitation(registry: SessionRegistry, store):
    runner = registry.create("x", "en")
    c = Client(runner)
    await to_discussion(c)
    await c.until("user.invited")
    c.send("control.step")  # "next message" passes on the invitation too
    await c.until("phase.changed", lambda d: d["phase"] == "ended")
    rows = await store.list_usage(runner.session.id)
    skipped = of(rows, "tutor_invite_skipped")
    assert [r["payload"]["via"] for r in skipped] == ["next"] and skipped[0]["payload"]["response_s"] >= 0
    assert of(rows, "step_requested")[0]["payload"]["status"] == "waiting_user"
    assert rows[0]["nickname"] is None


async def test_left_after_the_grace_period_and_back(tmp_path, store):
    settings = make_settings(tmp_path, pace_base_seconds=0.05, usage_left_grace_seconds=0.2)
    registry = SessionRegistry(settings, store, fast_mock())
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.close()
        c = Client(runner)  # a reload: back within the grace period
        await asyncio.sleep(0.3)
        assert not of(await store.list_usage(runner.session.id), "session_end")

        turns = runner.session.turn_count
        c.conn.close_code = 1001
        c.close()
        await asyncio.sleep(0.4)
        rows = await store.list_usage(runner.session.id)
        [left] = of(rows, "session_end")
        assert left["payload"]["reason"] == "left" and left["payload"]["close_code"] == 1001
        assert left["payload"]["phase"] == "discussion" and left["turn_index"] == turns
        assert left["payload"]["disconnected_at"] < left["server_ts"]
        assert of(rows, "paused")[-1]["payload"]["cause"] == "disconnect"

        Client(runner)
        await asyncio.sleep(0.05)
        rows = await store.list_usage(runner.session.id)
        assert of(rows, "session_resumed")[0]["payload"]["away_s"] > 0
        assert of(rows, "resumed")[-1]["payload"]["cause"] == "reconnect"
    finally:
        await registry.stop()


async def test_generation_times_after_a_restart(settings, store):
    first = SessionRegistry(settings, store, fast_mock())
    runner = first.create("x", "ko")
    c = Client(runner)
    await to_discussion(c)
    await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2)
    sid = runner.session.id
    await first.stop()

    second = SessionRegistry(settings, store, fast_mock())
    try:
        restored = await second.get(sid)
        c2 = Client(restored)
        c2.send("control.resume")
        nxt = (await c2.until("message.completed"))["message"]
        rows = await store.list_usage(sid)
        [gen] = [r["payload"] for r in of(rows, "turn_generation") if r["payload"]["turn_id"] == nxt["id"]]
        # No message was shown in the new process: the gate counts as open when the turn began, not at boot.
        assert gen["started_at"] - 1 < gen["gate_open_at"] <= gen["shown_at"]
    finally:
        await second.stop()


async def test_generation_times_after_a_pause(tmp_path, store):
    registry = SessionRegistry(make_settings(tmp_path, pace_base_seconds=0.1), store, fast_mock())
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        first = (await c.until("message.completed"))["message"]
        c.send("control.pause")
        await c.until("status.changed", lambda d: d["status"] == "paused")
        await asyncio.sleep(0.4)  # the reading gap runs out while paused
        c.send("control.resume")
        nxt = (await c.until("message.completed", lambda d: d["message"]["id"] != first["id"]))["message"]
        rows = await store.list_usage(runner.session.id)
        resumed = of(rows, "resumed")[-1]
        [gen] = [r["payload"] for r in of(rows, "turn_generation") if r["payload"]["turn_id"] == nxt["id"]]
        # The message could only appear once the discussion went on: the gate is not backdated into the pause.
        assert resumed["server_ts"] - 0.01 <= gen["gate_open_at"] <= gen["shown_at"]
    finally:
        await registry.stop()


async def test_a_bad_usage_row_costs_no_other_row(store):
    # Whatever a browser manages to put in a usage row, the rest of the write batch (other sessions'
    # snapshots and events) is still written.
    store.log_usage("a", None, "tab_hidden", {}, None, 1.0, 10**20)
    store.log_usage("a", None, "tab_hidden", json.loads('{"c": "x\\ud800"}'), None, 2.0, 0)
    store.save_session("b", "topic", 1.0, "{}", None)
    store.log_event("b", 1, 1.0, "x", {})
    await store.flush()
    assert await store.load_session("b") == "{}"
    rows = await store.list_usage("a")
    assert [r["payload"] for r in rows] == [{"c": "x\ud800"}]


async def test_the_reply_wait_starts_when_the_message_arrives(settings, store):
    class SlowUpdates(type(fast_mock())):
        async def update_states(self, session, message):
            if message.role == "user":
                await asyncio.sleep(0.3)  # csl: model calls before the agents may answer
            return await super().update_states(session, message)

    pipeline = SlowUpdates()
    pipeline.delay = 0
    registry = SessionRegistry(settings, store, pipeline)
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.send("user.message", text="거리가 가까워서요")
        sent = (await c.until("message.completed", lambda d: d["message"]["role"] == "user"))["message"]
        reply = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == sent["turnNumber"] + 1))
        rows = await store.list_usage(runner.session.id)
        [message_sent] = of(rows, "message_sent")
        [gen] = [r["payload"] for r in of(rows, "turn_generation") if r["payload"]["turn_id"] == reply["message"]["id"]]
        assert abs(gen["gate_open_at"] - message_sent["server_ts"]) < 0.05
        assert gen["started_at"] - gen["gate_open_at"] >= 0.25  # the update_states wait is inside the wait
    finally:
        await registry.stop()


def _gen_of(rows: list[dict], message_id: str) -> dict:
    [gen] = [r["payload"] for r in of(rows, "turn_generation") if r["payload"]["turn_id"] == message_id]
    return gen


def _mock_with(**methods):
    """fast_mock with some methods replaced; each replacement gets the original as its first argument."""
    base = type(fast_mock())
    overrides = {}
    for name, fn in methods.items():
        def bound(self, *args, _fn=fn, _name=name):
            return _fn(getattr(super(cls, self), _name), *args)
        overrides[name] = bound
    cls = type("Patched", (base,), overrides)
    pipeline = cls()
    pipeline.delay = 0
    return pipeline


async def _reply_to(c: Client, text: str) -> tuple[dict, dict]:
    c.send("user.message", text=text)
    sent = (await c.until("message.completed", lambda d: d["message"]["role"] == "user"))["message"]
    reply = await c.until("message.completed", lambda d: d["message"]["turnNumber"] == sent["turnNumber"] + 1)
    return sent, reply["message"]


async def test_the_reply_wait_leaves_out_a_pause(settings, store):
    # The learner pauses (e.g. opens a peer's panel) while the agents choose who answers: the reply's wait
    # starts at the resume, not at the message.
    async def select_speaker(orig, session):
        if session.last_message is not None and session.last_message.role == "user":
            await asyncio.sleep(0.3)  # csl: the moderator's model call
        return await orig(session)

    registry = SessionRegistry(settings, store, _mock_with(select_speaker=select_speaker))
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.send("user.message", text="거리가 가까워서요")
        sent = (await c.until("message.completed", lambda d: d["message"]["role"] == "user"))["message"]
        c.send("control.pause")
        await c.until("status.changed", lambda d: d["status"] == "paused")
        await asyncio.sleep(0.4)
        c.send("control.resume")
        reply = await c.until("message.completed", lambda d: d["message"]["turnNumber"] == sent["turnNumber"] + 1)
        rows = await store.list_usage(runner.session.id)
        gen = _gen_of(rows, reply["message"]["id"])
        assert of(rows, "resumed")[-1]["server_ts"] - 0.01 <= gen["gate_open_at"] <= gen["shown_at"]
    finally:
        await registry.stop()


async def test_the_retry_after_an_error_waits_from_the_resume(tmp_path, store):
    failed: list[bool] = []

    async def speak(orig, session, decision, sink):
        if session.turn_count == 1 and not failed:
            failed.append(True)
            raise RuntimeError("model down")
        return await orig(session, decision, sink)

    registry = SessionRegistry(make_settings(tmp_path, pace_base_seconds=0.1), store, _mock_with(speak=speak))
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        await c.until("status.changed", lambda d: d["status"] == "paused")
        await asyncio.sleep(0.4)
        c.send("control.resume")
        nxt = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2))["message"]
        rows = await store.list_usage(runner.session.id)
        gen = _gen_of(rows, nxt["id"])
        assert [g["payload"]["outcome"] for g in of(rows, "turn_generation")][:2] == ["committed", "error"]
        assert of(rows, "resumed")[-1]["server_ts"] - 0.01 <= gen["gate_open_at"] <= gen["shown_at"]
    finally:
        await registry.stop()


async def test_auto_advance_switched_on_while_the_next_speaker_is_chosen(tmp_path, store):
    async def select_speaker(orig, session):
        await asyncio.sleep(0.5)
        return await orig(session)

    settings = make_settings(tmp_path, pace_base_seconds=0.1)
    registry = SessionRegistry(settings, store, _mock_with(select_speaker=select_speaker))
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.send("control.set_pace", auto=False)
        await asyncio.sleep(0.25)  # the reading gap has run out; the next speaker is still being chosen
        c.send("control.set_pace", auto=True)
        nxt = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2))["message"]
        rows = await store.list_usage(runner.session.id)
        switched = of(rows, "auto_advance_changed")[-1]
        assert switched["payload"]["to"] is True
        gen = _gen_of(rows, nxt["id"])
        assert switched["server_ts"] - 0.01 <= gen["gate_open_at"] <= gen["shown_at"]
    finally:
        await registry.stop()


async def test_a_faster_speed_after_the_gap_ran_out_moves_nothing(tmp_path, store):
    # The learner was already waiting when the gap ran out; a speed change while the next speaker is still
    # being chosen changes neither when that wait began nor which speed it is computed with.
    async def select_speaker(orig, session):
        await asyncio.sleep(0.6)
        return await orig(session)

    settings = make_settings(tmp_path, pace_base_seconds=0.3)
    registry = SessionRegistry(settings, store, _mock_with(select_speaker=select_speaker))
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        first = (await c.until("message.completed"))["message"]
        await asyncio.sleep(0.4)
        c.send("control.set_pace", speed=4.0)
        nxt = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2))["message"]
        rows = await store.list_usage(runner.session.id)
        ran_out = _gen_of(rows, first["id"])["committed_at"] + 0.3
        assert abs(_gen_of(rows, nxt["id"])["gate_open_at"] - ran_out) < 0.05
    finally:
        await registry.stop()


async def test_next_after_a_failed_reply_waits_from_the_next(settings, store):
    failed: list[bool] = []

    async def select_speaker(orig, session):
        if session.last_message is not None and session.last_message.role == "user" and not failed:
            failed.append(True)
            raise RuntimeError("moderator down")
        return await orig(session)

    registry = SessionRegistry(settings, store, _mock_with(select_speaker=select_speaker))
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.send("user.message", text="거리가 가까워서요")
        sent = (await c.until("message.completed", lambda d: d["message"]["role"] == "user"))["message"]
        await c.until("status.changed", lambda d: d["status"] == "paused")
        await asyncio.sleep(0.3)
        c.send("control.step")
        reply = await c.until("message.completed", lambda d: d["message"]["turnNumber"] == sent["turnNumber"] + 1)
        rows = await store.list_usage(runner.session.id)
        gen = _gen_of(rows, reply["message"]["id"])
        assert of(rows, "step_requested")[-1]["server_ts"] - 0.01 <= gen["gate_open_at"] <= gen["shown_at"]
    finally:
        await registry.stop()


async def test_a_next_pending_when_an_attempt_fails(tmp_path, store):
    # "next" is pressed while the next speaker is chosen, and that attempt fails: the retry waits from the
    # resume, not from the earlier press.
    calls: list[int] = []

    async def select_speaker(orig, session):
        if session.turn_count == 1:
            calls.append(1)
            if len(calls) == 1:
                await asyncio.sleep(0.2)
                raise RuntimeError("moderator down")
        return await orig(session)

    registry = SessionRegistry(make_settings(tmp_path, pace_base_seconds=5), store, _mock_with(select_speaker=select_speaker))
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.send("control.step")
        await c.until("status.changed", lambda d: d["status"] == "paused")
        await asyncio.sleep(0.5)
        c.send("control.resume")
        nxt = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2))["message"]
        rows = await store.list_usage(runner.session.id)
        gen = _gen_of(rows, nxt["id"])
        assert of(rows, "resumed")[-1]["server_ts"] - 0.01 <= gen["gate_open_at"] <= gen["shown_at"]
    finally:
        await registry.stop()


async def test_a_failed_reply_in_manual_mode(settings, store):
    failed: list[bool] = []

    async def select_speaker(orig, session):
        if session.last_message is not None and session.last_message.role == "user" and not failed:
            failed.append(True)
            raise RuntimeError("moderator down")
        return await orig(session)

    registry = SessionRegistry(settings, store, _mock_with(select_speaker=select_speaker))
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.send("control.set_pace", auto=False)
        await c.until("pace.changed")
        c.send("user.message", text="거리가 가까워서요")
        sent = (await c.until("message.completed", lambda d: d["message"]["role"] == "user"))["message"]
        await c.until("status.changed", lambda d: d["status"] == "paused")
        await asyncio.sleep(0.5)
        c.send("control.resume")
        reply = await c.until("message.completed", lambda d: d["message"]["turnNumber"] == sent["turnNumber"] + 1)
        rows = await store.list_usage(runner.session.id)
        gen = _gen_of(rows, reply["message"]["id"])
        assert of(rows, "resumed")[-1]["server_ts"] - 0.01 <= gen["gate_open_at"] <= gen["shown_at"]
    finally:
        await registry.stop()


async def test_next_after_the_gap_ran_out_moves_nothing(tmp_path, store):
    # Auto mode: the gap ran out while the next speaker was still being chosen; a "next" after that does not
    # move the start of the wait.
    async def select_speaker(orig, session):
        await asyncio.sleep(0.8)
        return await orig(session)

    settings = make_settings(tmp_path, pace_base_seconds=0.3)
    registry = SessionRegistry(settings, store, _mock_with(select_speaker=select_speaker))
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        first = (await c.until("message.completed"))["message"]
        await asyncio.sleep(0.6)
        c.send("control.step")
        nxt = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2))["message"]
        rows = await store.list_usage(runner.session.id)
        ran_out = _gen_of(rows, first["id"])["committed_at"] + 0.3
        assert abs(_gen_of(rows, nxt["id"])["gate_open_at"] - ran_out) < 0.05
    finally:
        await registry.stop()


def _slow_second_turn(invite: bool):
    async def select_speaker(orig, session):
        decision = await orig(session)
        return dataclasses.replace(decision, invite_user=True) if invite and session.turn_count == 1 else decision

    async def speak(orig, session, decision, out):
        if session.turn_count == 1:
            await asyncio.sleep(0.4)  # the learner presses "next" while this message is on its way
        return await orig(session, decision, out)

    return _mock_with(select_speaker=select_speaker, speak=speak)


async def test_next_pressed_during_a_message_counts_from_its_end(settings, store):
    # "Next" while message 2 is still coming asks for message 3 right after it; the wait for 3 starts when 2
    # is complete, not at the press.
    registry = SessionRegistry(settings, store, _slow_second_turn(invite=False))
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        await c.until("turn.started")
        await asyncio.sleep(0.1)
        c.send("control.step")
        second = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2))["message"]
        third = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 3))["message"]
        rows = await store.list_usage(runner.session.id)
        committed = _gen_of(rows, second["id"])["committed_at"]
        gen = _gen_of(rows, third["id"])
        assert committed - 0.01 <= gen["gate_open_at"] <= gen["shown_at"]
    finally:
        await registry.stop()


async def test_next_pressed_during_an_invitation_then_skipped(settings, store):
    registry = SessionRegistry(settings, store, _slow_second_turn(invite=True))
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        await c.until("turn.started")
        await asyncio.sleep(0.1)
        c.send("control.step")
        await c.until("user.invited")
        await asyncio.sleep(1.0)  # the learner thinks about the invitation
        c.send("control.resume")  # "skip for now"
        third = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 3))["message"]
        rows = await store.list_usage(runner.session.id)
        gen = _gen_of(rows, third["id"])
        assert of(rows, "tutor_invite_skipped")[-1]["server_ts"] - 0.01 <= gen["gate_open_at"] <= gen["shown_at"]
    finally:
        await registry.stop()


async def test_next_pressed_twice_counts_from_the_first(tmp_path, store):
    async def select_speaker(orig, session):
        if session.turn_count == 1:
            await asyncio.sleep(1.0)
        return await orig(session)

    for auto in (False, True):
        settings = make_settings(tmp_path, pace_base_seconds=0 if not auto else 5)
        registry = SessionRegistry(settings, store, _mock_with(select_speaker=select_speaker))
        try:
            runner = registry.create("x", "ko")
            c = Client(runner)
            await to_discussion(c)
            await c.until("message.completed")
            if not auto:
                c.send("control.set_pace", auto=False)
                await c.until("pace.changed")
            await asyncio.sleep(0.1)
            c.send("control.step")
            await asyncio.sleep(0.5)  # nothing appears yet: pressed again
            c.send("control.step")
            nxt = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2))["message"]
            rows = await store.list_usage(runner.session.id)
            first_press = of(rows, "step_requested")[0]["server_ts"]
            assert abs(_gen_of(rows, nxt["id"])["gate_open_at"] - first_press) < 0.05, auto
        finally:
            await registry.stop()


async def test_a_restore_after_a_crash(settings, store):
    first = SessionRegistry(settings, store, fast_mock())
    runner = first.create("x", "ko")
    c = Client(runner)  # still attached at the stop: no disconnect pause, as when the process dies
    await to_discussion(c)
    await c.until("user.invited")
    sid = runner.session.id
    await first.stop()

    second = SessionRegistry(settings, store, fast_mock())
    try:
        restored = await second.get(sid)
        assert restored.session.status == "waiting_user"
        c2 = Client(restored)
        c2.send("user.message", text="자전축이 기울어져서 햇빛이 더 수직으로 들어오고 낮도 길어져요.")
        await c2.until("message.completed", lambda d: d["message"]["role"] == "user")
        rows = await store.list_usage(sid)
        assert of(rows, "tutor_invite_accepted")[0]["payload"]["response_s"] > 0
    finally:
        await second.stop()

    third = SessionRegistry(settings, store, fast_mock())
    try:
        runner = third.create("y", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        sid = runner.session.id
        await third.stop()
        fourth = SessionRegistry(settings, store, fast_mock())
        try:
            restored = await fourth.get(sid)
            assert restored.session.status == "paused"
            rows = await store.list_usage(sid)
            assert of(rows, "paused")[-1]["payload"] == {"cause": "restore", "from": "running"}
            Client(restored).send("control.resume")
            await asyncio.sleep(0.05)
            resumed = of(await store.list_usage(sid), "resumed")[-1]["payload"]
            assert resumed["cause"] == "user" and resumed["paused_s"] is not None
        finally:
            await fourth.stop()
    finally:
        await third.stop()


async def test_browser_events_are_logged_or_dropped(registry: SessionRegistry, store):
    runner = registry.create("x", "en", nickname="Jiwoo")
    c = Client(runner)
    await c.until("message.completed")
    runner.track_client({"eventType": "tab_hidden", "payload": {"page": "start"}, "clientTs": 1.5, "turnIndex": 0})
    runner.track_client({"eventType": "session_end", "payload": {}})  # server-only name
    runner.track_client({"eventType": "tab_visible", "payload": {"x": "y" * 20_000}})  # too large: kept, emptied
    runner.track_client("nonsense")
    runner.track_client({"eventType": "tab_hidden", "turnIndex": 10**20})  # cannot be stored: dropped
    assert await c.quiet("error")
    rows = await store.list_usage(runner.session.id)
    assert [r["event_type"] for r in rows] == ["session_start", "tab_hidden", "tab_visible"]
    assert rows[1]["client_ts"] == 1.5 and rows[1]["payload"] == {"page": "start"} and rows[1]["nickname"] == "Jiwoo"
    assert rows[2]["payload"] == {"truncated": True} and rows[2]["turn_index"] == 0


async def test_topic_rejected_in_the_csl_init_setup_chat(settings, store, fake_llm):  # noqa: F811
    registry = SessionRegistry(settings, store, CslInitPipeline())
    try:
        runner = registry.create("biology", "en")
        c = Client(runner)
        fake_llm.guide = [
            {"topic_settled": False, "done": False, "message": "What are you curious about? I can give examples."},
            {"topic_settled": True, "done": False, "message": "Vaccines, then. How do you think they protect you?"},
            {"topic_settled": True, "done": True, "message": "We will look at memory cells. Setting up the classroom."},
        ]
        for reply in ("how vaccines work", "they teach the body"):
            await c.until("message.completed", lambda d: d["message"]["role"] == "system")
            c.send("init.reply", text=reply)
        await c.until("classroom.ready")
        rejected = of(await store.list_usage(runner.session.id), "topic_rejected")
        assert [r["payload"]["input"] for r in rejected] == ["biology"]
        assert rejected[0]["payload"]["guide_message"].startswith("What are you curious about?")
        assert rejected[0]["payload"]["reply_count"] == 0
    finally:
        await registry.stop()


async def test_errors_are_logged(tmp_path, store):
    registry = SessionRegistry(make_settings(tmp_path, max_turns=3), store, fast_mock())
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("phase.changed", lambda d: d["phase"] == "ended")
        c.send("user.message", text="끝났나요?")
        await c.until("error")
        rows = await store.list_usage(runner.session.id)
        assert [r["payload"]["end_reason"] for r in of(rows, "session_end")] == ["turn_limit"]
        assert of(rows, "session_end")[0]["payload"]["reason"] == "completed"
        [error] = of(rows, "error")
        assert error["payload"]["code"] == "invalid_command" and error["payload"]["source"] == "session"
    finally:
        await registry.stop()


def test_log_frames_never_answer_with_an_error(tmp_path):
    settings = make_settings(tmp_path)
    app = create_app(settings, fast_mock())
    with TestClient(app) as http:
        user = http.post("/api/users/login", json={"name": "Min Su"}).json()["user"]
        sid = http.post("/api/sessions", json={"topic": "x", "language": "en", "userId": user["userId"]}).json()["sessionId"]
        with http.websocket_connect(f"/ws/sessions/{sid}") as ws:
            frames = [
                json.dumps({"type": "log.event", "data": {"eventType": "tab_hidden", "payload": {"page": "chat"},
                                                           "clientTs": 2.0}}, separators=(",", ":")),
                '{"type":"log.event","data":{"eventType":"made_up"}}',  # unknown name
                '{"type":"log.event"' + "x" * 70_000,  # oversized and broken
                json.dumps({"data": {"eventType": "tab_visible"}, "type": "log.event"}),  # other key order
                json.dumps({"data": {"eventType": 5}, "type": "log.event"}),  # other key order, invalid
            ]
            for frame in frames:
                ws.send_text(frame)
            ws.send_json({"type": "ping"})
            seen = []
            while True:
                event = ws.receive_json()
                seen.append(event["type"])
                if event["type"] == "pong":
                    break
            assert "error" not in seen
            ws.send_text("not json")  # an ordinary bad command still gets its error, and is logged
            while ws.receive_json()["type"] != "error":
                pass
    db = sqlite3.connect(settings.database_path)
    rows = db.execute(
        "SELECT event_type, nickname, client_ts, json_extract(payload, '$.source') FROM usage_events "
        "WHERE session_id = ? ORDER BY id", (sid,)
    ).fetchall()
    types = [r[0] for r in rows]
    assert types[0] == "session_start" and rows[0][1] == "Min Su"
    assert types.count("tab_hidden") == 1 and types.count("tab_visible") == 1
    assert ("tab_hidden", "Min Su", 2.0, None) in rows
    assert [r[3] for r in rows if r[0] == "error"] == ["command"]


# ---------------------------------------------------------------- typing hold
# While the learner types, no agent turn starts (and one still being prepared is dropped). The hold is logged,
# and the learner waits for the next message from its end, not from when the reading gap ran out meanwhile.


async def test_a_typing_hold_is_logged_and_the_wait_starts_at_its_end(tmp_path, store):
    registry = SessionRegistry(make_settings(tmp_path, pace_base_seconds=0.3), store, fast_mock())
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        first = (await c.until("message.completed"))["message"]
        await asyncio.sleep(0.1)  # the next turn is ready and waits for the reading gap
        c.send("typing.changed", active=True)
        await asyncio.sleep(0.6)  # the gap runs out while the learner types
        assert c.of("message.completed")[-1]["message"]["id"] == first["id"]
        c.send("typing.changed", active=False)  # the draft was emptied
        nxt = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2))["message"]

        rows = await store.list_usage(runner.session.id)
        [started] = of(rows, "typing_hold_started")
        [ended] = of(rows, "typing_hold_ended")
        assert started["payload"] == {"status": "running", "auto": True, "speed": 1.0}
        assert ended["payload"]["via"] == "cleared" and 0.4 < ended["payload"]["held_s"] < 1.0
        assert abs(_gen_of(rows, nxt["id"])["gate_open_at"] - ended["server_ts"]) < 0.05
        [dropped] = [r["payload"] for r in of(rows, "turn_generation") if r["payload"]["outcome"] == "cancelled"]
        assert dropped["cancelled_by"] == "typing" and dropped["gate_open_at"] is None
    finally:
        await registry.stop()


async def test_a_typing_hold_ended_by_the_message(tmp_path, store):
    registry = SessionRegistry(make_settings(tmp_path, pace_base_seconds=0.1), store, fast_mock())
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.send("typing.changed", active=True)
        await asyncio.sleep(0.3)
        sent, reply = await _reply_to(c, "거리가 가까워서요")
        rows = await store.list_usage(runner.session.id)
        [ended] = of(rows, "typing_hold_ended")
        assert ended["payload"]["via"] == "message"
        [message_sent] = of(rows, "message_sent")
        assert abs(_gen_of(rows, reply["id"])["gate_open_at"] - message_sent["server_ts"]) < 0.05
    finally:
        await registry.stop()


async def test_continue_while_typing(tmp_path, store):
    registry = SessionRegistry(make_settings(tmp_path, pace_base_seconds=5), store, fast_mock())
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.send("typing.changed", active=True)
        await asyncio.sleep(0.2)
        c.send("typing.changed", active=False, immediate=True)  # "continue": the next message comes at once
        nxt = (await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2, timeout=2))["message"]
        rows = await store.list_usage(runner.session.id)
        [ended] = of(rows, "typing_hold_ended")
        assert ended["payload"]["via"] == "continue"
        assert abs(_gen_of(rows, nxt["id"])["gate_open_at"] - ended["server_ts"]) < 0.05
    finally:
        await registry.stop()


async def test_a_typing_hold_across_an_end_and_a_reopen(tmp_path, store):
    registry = SessionRegistry(make_settings(tmp_path, pace_base_seconds=0.1), store, fast_mock())
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.send("typing.changed", active=True)
        c.send("session.end")
        await c.until("phase.changed", lambda d: d["phase"] == "ended")
        c.send("session.reopen")  # the draft is still there: the discussion stays held
        await c.until("phase.changed", lambda d: d["phase"] == "discussion")
        assert await c.quiet("message.completed", 0.4)
        c.send("typing.changed", active=False)
        await c.until("message.completed")
        rows = await store.list_usage(runner.session.id)
        assert [r["payload"]["via"] for r in of(rows, "typing_hold_ended")] == ["ended", "cleared"]
        assert len(of(rows, "typing_hold_started")) == 2
        reopened = of(rows, "session_reopened")[0]["server_ts"]
        assert of(rows, "typing_hold_started")[1]["server_ts"] >= reopened
    finally:
        await registry.stop()


async def test_a_draft_emptied_after_the_end_does_not_hold_the_reopen(tmp_path, store):
    registry = SessionRegistry(make_settings(tmp_path, pace_base_seconds=0.1), store, fast_mock())
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        await c.until("message.completed")
        c.send("typing.changed", active=True)
        c.send("session.end")
        await c.until("phase.changed", lambda d: d["phase"] == "ended")
        c.send("typing.changed", active=False)
        c.send("session.reopen")
        await c.until("phase.changed", lambda d: d["phase"] == "discussion")
        await c.until("message.completed", timeout=2)
        rows = await store.list_usage(runner.session.id)
        assert len(of(rows, "typing_hold_started")) == 1
        assert [r["payload"]["via"] for r in of(rows, "typing_hold_ended")] == ["ended"]
    finally:
        await registry.stop()


async def test_the_classroom_guide_pauses_with_its_own_cause(tmp_path, store):
    registry = SessionRegistry(make_settings(tmp_path, pace_base_seconds=0.05), store, fast_mock())
    try:
        runner = registry.create("x", "ko")
        c = Client(runner)
        await to_discussion(c)
        c.send("control.pause", cause="tutorial")
        await c.until("status.changed", lambda d: d["status"] == "paused")
        c.send("control.resume", cause="tutorial")
        await c.until("status.changed", lambda d: d["status"] == "running")
        rows = await store.list_usage(runner.session.id)
        assert of(rows, "paused")[-1]["payload"]["cause"] == "tutorial"
        assert of(rows, "resumed")[-1]["payload"]["cause"] == "tutorial"
    finally:
        await registry.stop()


async def test_the_guide_never_passes_on_an_invitation(registry: SessionRegistry, store):
    runner = registry.create("x", "ko")
    c = Client(runner)
    await to_discussion(c)
    await c.until("user.invited")
    c.send("control.resume", cause="tutorial")  # the guide closed while the tutor waits: nothing to undo
    assert await c.quiet("status.changed", 0.3)
    assert runner.session.status == "waiting_user"
    assert not of(await store.list_usage(runner.session.id), "tutor_invite_skipped")
