"""csl-init: the setup chat of the initialization experiment (app/pipeline/csl/setup.py)."""
from __future__ import annotations

from app.orchestrator import SessionRegistry
from app.pipeline.csl import CslInitPipeline
from app.pipeline.csl import setup
from helpers import Client
from test_baseline import fake_llm  # noqa: F401  (fixture)


async def _guide_messages(c: Client, s, replies: list[str]) -> list[str]:
    for reply in replies:
        await c.until("message.completed", lambda d: d["message"]["role"] == "system")
        assert s.phase == "init"
        c.send("init.reply", text=reply)
    await c.until("classroom.ready")
    return [m.text for m in s.init_transcript if m.role == "system"]


async def test_closes_after_one_reply_when_the_guide_is_done(settings, store, fake_llm):
    registry = SessionRegistry(settings, store, CslInitPipeline())
    try:
        runner = registry.create("seasons", "en")
        s = runner.session
        fake_llm.guide = ["What do you think makes summer hotter? A guess is fine."]
        guide = await _guide_messages(Client(runner), s, ["The Earth is closer to the Sun."])
        first = fake_llm.streams[0][0]["content"]
        assert '"1)", "2)", "3)"' in first  # v2: the first message offers numbered options
        assert len(guide) == 2 and len(fake_llm.guide_json_calls) == 1
        system = fake_llm.guide_json_calls[0][0]["content"]
        assert "never ask the same thing twice" in system and "compare it with every question" in system
    finally:
        await registry.stop()


async def test_follow_ups_stop_at_the_reply_limit(settings, store, fake_llm):
    registry = SessionRegistry(settings, store, CslInitPipeline())
    try:
        runner = registry.create("seasons", "en")
        s = runner.session
        ask = {"done": False, "message": "What happens in a place where the Sun is lower?"}
        fake_llm.guide = ["First question?", ask, ask]  # the guide keeps asking; the limit closes it
        replies = [f"reply {n}" for n in range(setup.INIT_MAX_REPLIES)]
        guide = await _guide_messages(Client(runner), s, replies)
        assert len(guide) == setup.INIT_MAX_REPLIES + 1
        assert "Close the setup chat" in fake_llm.guide_json_calls[-1][0]["content"]
    finally:
        await registry.stop()
