"""csl-init: the setup chat of the initialization experiment (app/pipeline/csl/setup.py)."""
from __future__ import annotations

import json

import pytest

from app.orchestrator import SessionRegistry, SessionRunner
from app.pipeline.csl import CslInitPipeline
from app.pipeline.csl import setup
from app.session import Session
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
        assert guide[-1] == setup.HANDOFF["en"]
        [first] = _systems(fake_llm)
        assert setup.SETUP_STAGES["scope"] in first
        assert guide[0].endswith("A guess is fine.")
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
        replies = ["examples please", "the vaccine one", "they teach the body"]
        guide = await _guide_messages(Client(runner), s, replies)
        assert len(guide) == 4 and s.scratch["csl_init"]["settled_at"] == 2
        systems = _systems(fake_llm)
        assert len(systems) == 3  # Classroom discussion gets the first response to the learner's reasoning.
        assert guide[-1] == setup.HANDOFF["en"]
    finally:
        await registry.stop()


async def test_topic_that_includes_reasoning_can_already_be_ready(settings, store, fake_llm):
    registry = SessionRegistry(settings, store, CslInitPipeline())
    try:
        runner = registry.create("I think every fair toss is independent. Why would four heads change the next flip?", "en")
        fake_llm.guide = [{"topic_settled": True, "done": True, "message": ""}]
        guide = await _guide_messages(Client(runner), runner.session, [])
        assert guide == [setup.HANDOFF["en"]]
    finally:
        await registry.stop()


@pytest.mark.parametrize("settled", [True, "쇠숟가락은 왜 더 차갑게 느껴질까요?"])
async def test_decision_and_first_guess_together_go_directly_to_classmates(settings, store, fake_llm, settled):
    registry = SessionRegistry(settings, store, CslInitPipeline())
    try:
        runner = registry.create("숟가락", "ko")
        fake_llm.guide = [
            {"topic_settled": False, "done": False, "message": "숟가락에 대해 어떤 점이 궁금해요?"},
            {"topic_settled": settled, "done": True, "message": ""},
        ]
        guide = await _guide_messages(Client(runner), runner.session, ["쇠숟가락은 왜 더 차갑게 느껴질까요? 온도가 더 낮아서 그런 것 같아요."])
        assert guide == ["숟가락에 대해 어떤 점이 궁금해요?", setup.HANDOFF["ko"]]
        assert len(_systems(fake_llm)) == 2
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
        assert setup.SETUP_STAGES["scope_last"] in _systems(fake_llm)[setup.SCOPE_MAX_REPLIES]
        assert s.scratch["csl_init"]["settled_at"] == setup.SCOPE_MAX_REPLIES
    finally:
        await registry.stop()


async def test_classroom_allows_agreement_and_keeps_grades_off_public_cards(settings, store, fake_llm, monkeypatch):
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
        assert runner.session.scratch["csl_init"]["opening_language"] == "en"
        assert len(classroom) == 1
        assert "may agree or disagree" in classroom[0]
        assert "Peers start confident" not in classroom[0]
        assert "From a common misconception" not in classroom[0]
        shape, _ = json.JSONDecoder().raw_decode(classroom[0][classroom[0].index("{"):])
        assert shape["peers"][0]["explanation"] == shape["peers"][0]["description"] == ""
        assert shape["peers"][0]["explanation_accuracy"] is None
    finally:
        await registry.stop()


@pytest.mark.parametrize("copied", [
    "One or two sentences this student would say aloud to start the discussion",
    "a one-sentence explanation for the peer's card: what this student thinks",
])
async def test_classroom_with_copied_field_instructions_uses_an_actual_opening(settings, store, fake_llm, monkeypatch, copied):
    line = "I'd take the bus that leaves now. I don't want to miss the start."

    async def classroom(*args, **kwargs):
        return {"peers": [
            {"name": "Alex", "explanation": copied, "explanation_accuracy": "correct"},
            {"name": "Jules", "explanation": line},
        ]}

    monkeypatch.setattr(fake_llm, "complete_json", classroom)
    pipe = CslInitPipeline()
    session = Session("bus", "Which bus would you take?", "en", 60)
    room = await pipe.build_classroom(session)
    assert room.states["peer1"].explanation == "" and room.states["peer1"].explanation_accuracy is None
    assert room.states["peer2"].explanation == line
    SessionRunner(session, pipe, store, settings)._install_classroom(room)
    assert (await pipe.select_speaker(session)).agent_id == "peer2"
    # Existing rooms were saved before the builder discarded these directions.
    session.state_of("peer1").explanation = copied
    assert (await pipe.select_speaker(session)).agent_id == "peer2"
