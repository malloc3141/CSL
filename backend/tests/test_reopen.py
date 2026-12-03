"""Ending a discussion and opening it again (session.end / session.reopen)."""
from __future__ import annotations

from app.orchestrator import SessionRegistry
from helpers import Client, fast_mock, make_settings, to_discussion


def of(rows: list[dict], event_type: str) -> list[dict]:
    return [r for r in rows if r["event_type"] == event_type]


async def _run_to_the_scripted_end(c: Client) -> None:
    """The mock's own end: the tutor invites, "next" passes on it, the script runs out."""
    await c.until("user.invited")
    c.send("control.step")
    await c.until("phase.changed", lambda d: d["phase"] == "ended" and d["reason"] == "completed")


async def test_the_learner_ends_and_reopens(registry: SessionRegistry, store):
    runner = registry.create("x", "ko")
    s = runner.session
    c = Client(runner)
    await to_discussion(c)
    await c.until("message.completed", lambda d: d["message"]["turnNumber"] == 2)
    c.send("control.pause")
    await c.until("status.changed", lambda d: d["status"] == "paused")
    c.send("session.end")
    await c.until("phase.changed", lambda d: d["phase"] == "ended" and d["reason"] == "user")
    shown, limit = s.turn_count, s.turn_limit

    c.send("session.reopen")
    reopened = await c.until("phase.changed", lambda d: d["phase"] == "discussion")
    # A reopen allows up to MAX_TURNS more messages.
    assert reopened["reason"] == "reopened" and reopened["reopens"] == 1 and reopened["turnLimit"] == shown + limit
    nxt = (await c.until("message.completed"))["message"]
    assert nxt["turnNumber"] == shown + 1  # it goes on where it stopped
    assert s.reopens == 1 and s.reopened_at_turn == shown and s.turn_limit == shown + limit

    rows = await store.list_usage(s.id)
    [end] = of(rows, "session_end")
    assert end["payload"]["reason"] == "user_ended" and end["payload"]["end_reason"] == "user"
    [again] = of(rows, "session_reopened")
    assert again["payload"] == {"reopens": 1, "turn_limit": shown + limit, "previous_turn_limit": limit}
    # It was paused when it ended: the reopen ends that pause in the log too.
    assert of(rows, "resumed")[-1]["payload"]["cause"] == "reopen"
    assert of(rows, "phase_changed")[-1]["payload"]["reason"] == "reopened"


async def test_reopened_after_the_agents_ended_it_waits_for_the_learner(registry: SessionRegistry, store):
    runner = registry.create("x", "ko")
    s = runner.session
    c = Client(runner)
    await to_discussion(c)
    await _run_to_the_scripted_end(c)
    shown = s.turn_count

    c.send("session.reopen")
    await c.until("phase.changed", lambda d: d["phase"] == "discussion")
    await c.until("status.changed", lambda d: d["status"] == "awaiting_message")
    # The script has nothing left: "resume" and "next" do not end it again or start a turn.
    c.send("control.resume")
    c.send("control.step")
    assert await c.quiet("turn.started") and s.phase == "discussion" and s.status == "awaiting_message"

    c.send("user.message", text="그럼 남반구는 어떻게 되나요?")
    await c.until("message.completed", lambda d: d["message"]["role"] == "user")
    reply = (await c.until("message.completed"))["message"]
    assert reply["role"] == "tutor" and reply["turnNumber"] == shown + 2
    # Something was said since the reopen: the agents may end it again.
    await c.until("phase.changed", lambda d: d["phase"] == "ended" and d["reason"] == "completed")

    rows = await store.list_usage(s.id)
    assert [r["payload"]["reason"] for r in of(rows, "session_end")] == ["completed", "completed"]
    assert [r["payload"]["outcome"] for r in of(rows, "turn_generation")].count("held") == 1
    assert of(rows, "message_sent")[-1]["payload"]["context"] == "free"


async def test_ending_while_invited_passes_on_the_invitation(registry: SessionRegistry, store):
    runner = registry.create("x", "ko")
    c = Client(runner)
    await to_discussion(c)
    invited = await c.until("user.invited")
    c.send("session.end")
    await c.until("phase.changed", lambda d: d["phase"] == "ended")
    rows = await store.list_usage(runner.session.id)
    [skipped] = of(rows, "tutor_invite_skipped")
    assert skipped["payload"]["via"] == "end" and skipped["payload"]["turn_id"] == invited["turnId"]


async def test_reopened_at_the_turn_limit_gets_more_turns(tmp_path, store):
    registry = SessionRegistry(make_settings(tmp_path, max_turns=3), store, fast_mock())
    try:
        runner = registry.create("x", "ko")
        s = runner.session
        c = Client(runner)
        await to_discussion(c)
        await c.until("phase.changed", lambda d: d["phase"] == "ended" and d["reason"] == "turn_limit")
        c.send("session.reopen")
        reopened = await c.until("phase.changed", lambda d: d["phase"] == "discussion")
        assert reopened["turnLimit"] == 6
        assert (await c.until("message.completed"))["message"]["turnNumber"] == 4
        await c.until("phase.changed", lambda d: d["phase"] == "ended" and d["reason"] == "turn_limit")
        assert s.turn_count == 6
        [again] = of(await store.list_usage(s.id), "session_reopened")
        assert again["payload"]["previous_turn_limit"] == 3 and again["payload"]["turn_limit"] == 6
    finally:
        await registry.stop()


async def test_reopen_after_a_restart(settings, store):
    first = SessionRegistry(settings, store, fast_mock())
    runner = first.create("x", "ko")
    sid = runner.session.id
    c = Client(runner)
    await to_discussion(c)
    await _run_to_the_scripted_end(c)
    await first.stop()

    # An ended session restored from the store (as after an eviction or a deploy) can be reopened, and the hold
    # survives another restart.
    second = SessionRegistry(settings, store, fast_mock())
    try:
        restored = await second.get(sid)
        assert restored.session.phase == "ended"
        c2 = Client(restored)
        await c2.until("session.snapshot")
        c2.send("session.reopen")
        await c2.until("status.changed", lambda d: d["status"] == "awaiting_message")
    finally:
        await second.stop()

    third = SessionRegistry(settings, store, fast_mock())
    try:
        restored = await third.get(sid)
        s = restored.session
        assert (s.phase, s.status, s.reopens) == ("discussion", "awaiting_message", 1)
        c3 = Client(restored)
        c3.send("control.resume")
        assert await c3.quiet("turn.started")
        c3.send("user.message", text="한 가지 더 궁금해요.")
        await c3.until("message.completed", lambda d: d["message"]["role"] == "tutor")
    finally:
        await third.stop()


async def test_a_session_ended_before_its_classroom_cannot_be_reopened(registry: SessionRegistry, store):
    runner = registry.create("x", "ko")
    c = Client(runner)
    await c.until("message.completed")  # the setup chat
    c.send("session.end")
    await c.until("phase.changed", lambda d: d["phase"] == "ended")
    c.send("session.reopen")
    assert await c.quiet("phase.changed") and runner.session.phase == "ended"


async def test_reopen_outside_the_ended_phase_is_ignored(registry: SessionRegistry, store):
    runner = registry.create("x", "ko")
    c = Client(runner)
    await to_discussion(c)
    c.send("session.reopen")
    await c.until("message.completed")
    assert await c.quiet("error") and runner.session.reopens == 0
    assert not of(await store.list_usage(runner.session.id), "session_reopened")
