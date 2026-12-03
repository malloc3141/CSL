"""An invitation and its reply take effect as soon as their messages are visible."""
import asyncio

import pytest

from app.orchestrator import SessionRegistry
from app.session import Session
from helpers import Client, fast_mock, to_discussion


@pytest.fixture
def slow_tracking():
    pipeline = fast_mock()
    original = pipeline.update_states
    release_invite = asyncio.Event()
    release_answer = asyncio.Event()

    async def update(session, message):
        edits = await original(session, message)
        if message.turn_number == 15:  # the seasons fixture's first invitation
            await release_invite.wait()
        if message.invited:
            await release_answer.wait()
        return edits

    pipeline.update_states = update
    return pipeline, release_invite, release_answer


@pytest.mark.parametrize("command", ["control.step", "control.resume"])
async def test_pass_visible_invitation_during_tracking(settings, store, slow_tracking, command):
    pipeline, release_invite, _ = slow_tracking
    registry = SessionRegistry(settings, store, pipeline)
    try:
        runner = registry.create("summer", "en")
        client = Client(runner)
        await to_discussion(client)
        turn = (await client.until("message.completed", lambda d: d["message"]["turnNumber"] == 15))["message"]
        assert (await client.until("user.invited", timeout=1))["turnId"] == turn["id"]
        reconnected = Client(runner)
        snapshot = await reconnected.until("session.snapshot")
        assert snapshot["status"] == "waiting_user" and snapshot["invitedTurnId"] == turn["id"]
        saved = Session.restore(await store.load_session(runner.session.id))
        assert saved.status == "waiting_user" and saved.invited_turn_id == turn["id"]
        reconnected.send(command)
        await reconnected.until("status.changed", lambda d: d["status"] == "running")
        release_invite.set()
        ended = await reconnected.until("phase.changed", lambda d: d["phase"] == "ended")
        assert ended["reason"] == "completed"
        assert runner.session.invited_turn_id is None
    finally:
        await registry.stop()


async def test_restored_invitation_accepts_answer_once_and_clears_wait_before_tracking(settings, store, slow_tracking):
    pipeline, _, release_answer = slow_tracking
    first = SessionRegistry(settings, store, pipeline)
    try:
        runner = first.create("summer", "en")
        session_id = runner.session.id
        old = Client(runner)
        await to_discussion(old)
        invitation = await old.until("user.invited", timeout=1)
    finally:
        await first.stop()

    second = SessionRegistry(settings, store, pipeline)
    try:
        restored = await second.get(session_id)
        client = Client(restored)
        snapshot = await client.until("session.snapshot")
        assert snapshot["status"] == "waiting_user" and snapshot["invitedTurnId"] == invitation["turnId"]
        client.send("user.message", text="The days are longer and the sunlight is more direct.")
        reply = (await client.until("message.completed", lambda d: d["message"]["role"] == "user"))["message"]
        assert reply["invited"] is True
        await client.until("status.changed", lambda d: d["status"] == "running", timeout=1)
        reconnected = Client(restored)
        snapshot = await reconnected.until("session.snapshot")
        assert snapshot["status"] == "running" and snapshot["invitedTurnId"] is None
        saved = Session.restore(await store.load_session(session_id))
        assert saved.status == "paused" and saved.invited_turn_id is None  # restored running discussions start paused
        assert saved.last_message.id == reply["id"]
        release_answer.set()
        await client.until("message.completed", lambda d: d["message"]["turnNumber"] == 17)
        assert sum(m.invited for m in restored.session.transcript) == 1
    finally:
        await second.stop()
