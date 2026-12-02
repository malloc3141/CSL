"""csl-init: the setup chat of the initialization experiment (app/pipeline/csl/setup.py)."""
from __future__ import annotations

from app.orchestrator import SessionRegistry
from app.pipeline.csl import CslInitPipeline
from app.pipeline.csl import setup
from helpers import Client
from test_baseline import fake_llm  # noqa: F401  (fixture)

CLOSE = {"topic_settled": True, "done": True, "message": "We'll look at the tilt. Setting up the classroom."}


async def _guide_messages(c: Client, s, replies: list[str]) -> list[str]:
    for reply in replies:
        await c.until("message.completed", lambda d: d["message"]["role"] == "system")
        assert s.phase == "init"
        c.send("init.reply", text=reply)
    await c.until("classroom.ready")
    return [m.text for m in s.init_transcript if m.role == "system"]


def _systems(fake_llm) -> list[str]:
    return [call[0]["content"] for call in fake_llm.guide_json_calls]


async def test_concrete_topic_closes_after_the_understanding_answer(settings, store, fake_llm):
    registry = SessionRegistry(settings, store, CslInitPipeline())
    try:
        runner = registry.create("Why is summer hotter than winter?", "en")
        s = runner.session
        fake_llm.guide = [
            {"topic_settled": True, "done": False, "message": "What do you think makes summer hotter? A guess is fine."},
            CLOSE,
        ]
        guide = await _guide_messages(Client(runner), s, ["The Earth is closer to the Sun."])
        assert len(guide) == 2 and s.scratch["csl_init"]["settled_at"] == 0
        first = _systems(fake_llm)[0]
        assert "Do not pick a narrower question" in first and "candidate answers" in first
        assert 'numbered "1)"' not in first  # v2's numbered options are gone
    finally:
        await registry.stop()


async def test_broad_topic_is_narrowed_by_the_learner(settings, store, fake_llm):
    registry = SessionRegistry(settings, store, CslInitPipeline())
    try:
        runner = registry.create("biology", "en")
        s = runner.session
        fake_llm.guide = [
            # "done": True while narrowing is ignored: the learner has not been asked about understanding yet
            {"topic_settled": False, "done": True, "message": "What are you curious about? I can give examples."},
            {"topic_settled": False, "done": False, "message": "For example:\nWhy do we get fevers?\nHow do vaccines work?"},
            {"topic_settled": True, "done": False, "message": "Vaccines, then. How do you think they protect you?"},
            {"topic_settled": True, "done": False, "message": "What would happen with a different virus?"},
        ]
        replies = ["examples please", "the vaccine one", "they teach the body", "no idea"]
        guide = await _guide_messages(Client(runner), s, replies)
        assert len(guide) == 5 and s.scratch["csl_init"]["settled_at"] == 2
        systems = _systems(fake_llm)
        assert "Close the setup chat: in one sentence" in systems[-1] and "(b) Otherwise" not in systems[-1]
        assert "(a) Only if" in systems[3]
    finally:
        await registry.stop()


async def test_narrowing_is_settled_after_the_limit(settings, store, fake_llm):
    registry = SessionRegistry(settings, store, CslInitPipeline())
    try:
        runner = registry.create("physics", "en")
        s = runner.session
        unsettled = {"topic_settled": False, "done": False, "message": "Which part of physics?"}
        fake_llm.guide = [unsettled] * setup.SCOPE_MAX_REPLIES + [unsettled, CLOSE]
        replies = [f"hmm {n}" for n in range(setup.SCOPE_MAX_REPLIES)] + ["because of gravity"]
        await _guide_messages(Client(runner), s, replies)
        assert "settle it now" in _systems(fake_llm)[setup.SCOPE_MAX_REPLIES]
        assert s.scratch["csl_init"]["settled_at"] == setup.SCOPE_MAX_REPLIES
    finally:
        await registry.stop()


async def test_classroom_states_record_understanding_only(settings, store, fake_llm, monkeypatch):
    seen: list[str] = []
    complete_json = fake_llm.complete_json

    async def spy(messages, **kwargs):
        seen.append(messages[0]["content"])
        return await complete_json(messages, **kwargs)

    monkeypatch.setattr(fake_llm, "complete_json", spy)
    registry = SessionRegistry(settings, store, CslInitPipeline())
    try:
        runner = registry.create("Why is summer hotter than winter?", "en")
        fake_llm.guide = [{"topic_settled": True, "done": False, "message": "What do you think? A guess is fine."}, CLOSE]
        await _guide_messages(Client(runner), runner.session, ["closer to the Sun"])
        classroom = [system for system in seen if "design a simulated classroom" in system]
        assert classroom and setup.STATE_ONLY_RULE in classroom[0]
    finally:
        await registry.stop()
