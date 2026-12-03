"""Turn-taking cases from the csl-init library and seasons discussions."""
from unittest.mock import AsyncMock

import pytest

from app import llm
from app.pipeline.csl import discussion
from app.pipeline.csl import CslInitPipeline, CslPipeline, CslShortenPipeline
from app.protocol import Belief, KnowledgeState, StateVersion
from test_csl_pipeline import Sink, make_session, moderator  # noqa: F401
from test_llm import FakeStream, make_llm, reply, usage


@pytest.mark.parametrize(("pipeline", "speaker", "configured", "override", "limit"), [
    (CslInitPipeline, "peer1", "anthropic/claude-sonnet-5.5", "", 1200),
    (CslInitPipeline, "tutor", "openai/gpt-5.5", "anthropic/claude-sonnet-5.5", 1200),
    (CslInitPipeline, "peer1", "anthropic/claude-sonnet-5.5", "openai/gpt-5.5", 400),
    (CslInitPipeline, "tutor", "anthropic/claude-haiku-5.5", "", 700),
    (CslPipeline, "tutor", "anthropic/claude-sonnet-5.5", "", 400),
])
async def test_speech_budget_uses_the_active_model_and_pipeline(pipeline, speaker, configured, override, limit,
                                                                tmp_path, monkeypatch):
    client, provider = make_llm(tmp_path, [FakeStream(["That makes sense."], usage(5))])
    client.settings.openrouter_model = configured
    monkeypatch.setattr(llm, "_llm", client)
    monkeypatch.setattr(llm, "_override", (override, ""))
    await pipeline().speak(make_session(["peer2"]), discussion.SpeakerDecision(agent_id=speaker), Sink())
    [request] = provider.calls
    assert (request["model"], request["max_tokens"]) == (override or configured, limit)


@pytest.mark.parametrize(("pipeline", "main", "fast", "override_fast", "limits"), [
    (CslInitPipeline, "another-model", "anthropic/claude-sonnet-5.5", "", (1200, 1800)),
    (CslInitPipeline, "anthropic/claude-sonnet-5.5", "", "", (1200, 1800)),
    (CslInitPipeline, "anthropic/claude-sonnet-5.5", "anthropic/claude-sonnet-5.5", "another-model", (150, 1200)),
    (CslInitPipeline, "another-model", "", "", (150, 1200)),
    (CslPipeline, "anthropic/claude-sonnet-5.5", "", "", (150, 1200)),
    (CslShortenPipeline, "anthropic/claude-sonnet-5.5", "", "", (150, 1200)),
    (CslShortenPipeline, "another-model", "", "", (150, 1200)),
])
async def test_moderation_and_state_budgets_follow_the_active_fast_model(
    pipeline, main, fast, override_fast, limits, tmp_path, monkeypatch,
):
    choose = reply('{"action":"peer","speaker":"peer2"}', usage(15))
    keep = reply('{"changed":false}', usage(6))
    client, provider = make_llm(tmp_path, [choose, keep, keep])
    client.settings.openrouter_model = main
    client.settings.openrouter_model_fast = fast
    monkeypatch.setattr(llm, "_llm", client)
    monkeypatch.setattr(llm, "_override", ("", override_fast))
    session = make_session(["tutor", "peer1"])
    p = pipeline()
    assert (await p.select_speaker(session)).agent_id == "peer2"
    assert await p.update_states(session, session.last_message) == []
    assert [r["max_tokens"] for r in provider.calls] == [limits[0], limits[1], limits[1]]
    assert all(r["model"] == (override_fast or fast or main) for r in provider.calls)


@pytest.mark.parametrize(("speaker", "draft", "expected"), [
    ("peer1", "[T4] Marcus: I get why you think that.\n[T5] Learner: Thanks.", "I get why you think that."),
    ("tutor", "What's different in Sydney?\n\n**Priya**: The weather.", "What's different in Sydney?"),
    ("peer1", "[Marcus] Could we check?\n[You]: Yes.", "Could we check?"),
    ("peer1", 'Priya said, “Check the log.”\nI think she’s right.', 'Priya said, “Check the log.”\nI think she’s right.'),
])
async def test_csl_init_streams_one_speakers_words(speaker, draft, expected, moderator):
    fake = moderator({"chunks": list(draft)})
    out = Sink()
    await CslInitPipeline().speak(make_session(["peer2"]), discussion.SpeakerDecision(agent_id=speaker), out)
    assert out.text.strip() == expected
    assert len(fake.streamed) == 1


@pytest.mark.parametrize("speaker", ["tutor", "peer1"])
async def test_wholly_misattributed_reply_is_retried_without_speaking_for_the_learner(speaker, moderator, monkeypatch):
    fake = moderator({})
    drafts = iter(("[T4] Learner: Now I understand.", "What made you change your mind?"))
    async def stream(*args, **kwargs):
        for char in next(drafts):
            yield char
    monkeypatch.setattr(fake, "stream", stream)
    out = Sink()
    await CslInitPipeline().speak(make_session(["peer2"]), discussion.SpeakerDecision(agent_id=speaker), out)
    assert out.text == "What made you change your mind?"


@pytest.mark.parametrize(("pipeline", "json_mode"), [
    (CslInitPipeline, True), (CslPipeline, False), (CslShortenPipeline, False),
])
async def test_moderator_json_mode_by_pipeline(pipeline, json_mode, moderator):
    model = moderator({"action": "peer", "speaker": "peer2"})
    model.complete = AsyncMock(wraps=model.complete)
    decision = await pipeline().select_speaker(make_session(["tutor", "peer1"]))
    assert decision.agent_id == "peer2"
    assert model.complete.await_args.kwargs.get("json_mode", False) is json_mode


@pytest.mark.parametrize(("view", "accuracy", "language", "peer_id"), [
    ("I'm betting on tails because it's due after four heads.", "incorrect", "en", "peer1"),
    ("I'm indifferent. Switching flippers doesn't change the odds.", "correct", "en", "peer2"),
    ("점을 찍은 사람이 무슨 뜻으로 찍었는지는 아직 모르겠어요.", None, "ko", "peer2"),
])
async def test_peer_opens_in_their_own_words_about_the_shared_focus(view, accuracy, language, peer_id, moderator):
    session = make_session([])
    session.language = language
    session.scratch["csl_init"] = {"opening_language": language}
    name = session.participant(peer_id).name
    session.states[peer_id] = [StateVersion(agent_id=peer_id, version=0, created_at=0,
        state=KnowledgeState(explanation=f"{name}: {view}", explanation_accuracy=accuracy,
                             open_questions=["private doubt"]))]
    fake = moderator({"chunks": ["Unexpected model rewrite."]})
    pipe = CslInitPipeline()
    decision = await pipe.select_speaker(session)
    out = Sink()
    assert (decision.agent_id, decision.directive) == (peer_id, "open")
    assert await pipe.speak(session, decision, out) is None
    assert out.text == view and not fake.streamed
    assert not session.transcript  # A prefetched opening is committed only by the runner.


@pytest.mark.parametrize(("marker", "view"), [
    (None, "Old saved explanation."), ("ko", "이전에 준비한 한국어 설명이에요."), ("en", "   "),
])
async def test_tutor_can_still_open_without_a_spoken_view_in_the_discussion_language(marker, view):
    session = make_session([])
    if marker:
        session.scratch["csl_init"] = {"opening_language": marker}
    session.states["peer1"] = [StateVersion(agent_id="peer1", version=0, created_at=0,
                                             state=KnowledgeState(explanation=view))]
    decision = await CslInitPipeline().select_speaker(session)
    assert (decision.agent_id, decision.directive) == ("tutor", "open")


@pytest.mark.parametrize("first", ["user", "peer2"])
async def test_a_new_public_turn_supersedes_a_prepared_student_opening(first, moderator):
    session = make_session([])
    session.scratch["csl_init"] = {"opening_language": "en"}
    session.states["peer1"] = [StateVersion(agent_id="peer1", version=0, created_at=0,
                                            state=KnowledgeState(explanation="I'd expect tails here."))]
    pipe = CslInitPipeline()
    prepared = await pipe.select_speaker(session)
    session.messages.append(make_session([first]).last_message)
    session.last_message.text = "Would passing the same coin to someone else change your bet?"
    fake = moderator({"action": "peer", "speaker": "peer1", "chunks": ["Passing it on wouldn't change my bet."]})
    assert (await pipe.select_speaker(session)).directive != "open"
    out = Sink()
    await pipe.speak(session, prepared, out)
    assert out.text == "Passing it on wouldn't change my bet."
    assert session.last_message.text in str(fake.streamed[0])


async def test_unusable_spoken_opening_still_gets_the_normal_peer_rescue(moderator):
    session = make_session([])
    session.scratch["csl_init"] = {"opening_language": "en"}
    session.states["peer1"] = [StateVersion(agent_id="peer1", version=0, created_at=0,
                                             state=KnowledgeState(explanation="Marcus:"))]
    pipe = CslInitPipeline()
    fake = moderator({"chunks": ["I think the earlier results matter."]})
    decision = await pipe.select_speaker(session)
    out = Sink()
    assert await pipe.speak(session, decision, out) is None
    assert len(fake.streamed) == 1
    assert out.text == "I think the earlier results matter."


@pytest.mark.parametrize(("text", "language", "who"), [
    ("Priya, would your rule clear this booklet?", "en", "peer2"),
    ("How would you decide, Priya?", "en", "peer2"),
    ("서연아, 이 책은 어떻게 할까?", "ko", "peer2"),
    ("선생님, 기록을 봐도 될까요?", "ko", "tutor"),
])
async def test_learner_can_address_a_specific_person(text, language, who, moderator):
    session = make_session(["tutor", "peer2", "user"])
    session.language = language
    if language == "ko":
        session.participants[2].name = "서연"
    session.messages[-1].text = text
    moderator({"action": "peer", "speaker": "peer1"})
    selected = await CslInitPipeline().select_speaker(session)
    assert selected.agent_id == who
    if who == "tutor":
        assert selected.directive == "reply"
    else:
        assert selected.meta == {"respondTo": 3}


async def test_learner_can_change_the_direction_without_forcing_tutor_feedback(moderator):
    session = make_session(["tutor", "peer1", "user"])
    session.messages[-1].text = "Priya said the sticker was permanent. I found two matching stickers with different logs."
    moderator({"action": "peer", "speaker": "peer1", "respond_to": 1})
    picked = await CslInitPipeline().select_speaker(session)
    assert (picked.agent_id, picked.meta) == ("peer1", {"respondTo": 3})
    session.messages.append(make_session(["tutor", "peer1", "user", "peer1"]).messages[-1])
    moderator({"action": "peer", "speaker": "peer2"})
    assert (await CslInitPipeline().select_speaker(session)).agent_id == "peer2"


@pytest.mark.parametrize(("choice", "first_name", "expected"), [
    ("priya", "Marcus", "peer2"), ("peer2", "Marcus", "peer2"), ("Learner", "Marcus", "peer1"),
    (["peer2"], "Marcus", "peer1"), ("Priya", "Priya", "peer1"),
])
async def test_peer_selection_uses_ids_or_unambiguous_names(choice, first_name, expected, moderator):
    session = make_session(["peer1", "peer2", "user"])
    session.participant("peer1").name = first_name
    moderator({"action": "peer", "speaker": choice})
    assert (await CslInitPipeline().select_speaker(session)).agent_id == expected


@pytest.mark.parametrize("rejoined", [False, True])
async def test_one_invitation_and_an_open_floor_afterwards(moderator, rejoined):
    session = make_session(["peer1", "peer2"])
    session.last_message.text = "I would still trust the record for this return."
    moderator({"action": "invite"})
    invite = await CslInitPipeline().select_speaker(session)
    assert invite.invite_user and invite.meta == {"invite": True}

    speakers = ["peer1", "peer2", "tutor"]
    session = make_session(speakers)
    session.last_message.meta = invite.meta
    moderator({"action": "peer", "speaker": "peer1"})
    after_pass = await CslInitPipeline().select_speaker(session)
    assert after_pass.agent_id == "peer1" and "respondTo" not in after_pass.meta
    speech = discussion.speak_request(session, after_pass, learner_led=True)
    assert "learner passed" not in str(speech).lower()
    assert session.last_message.text not in str(speech)
    assert speech[-1]["content"][-2]["text"] == "Priya: message 2?"
    if rejoined:
        speakers.append("user")
        session.messages.append(make_session(speakers).last_message)
        session.last_message.text = "I checked the log and one entry says pending."
        peer = await CslInitPipeline().select_speaker(session)
        assert peer.agent_id == "peer1" and peer.meta == {"respondTo": 4}
    speakers.append("peer1")
    session.messages.append(make_session(speakers).last_message)
    session.last_message.text = "I would set that booklet aside."
    moderator({"action": "invite"})
    assert not (await CslInitPipeline().select_speaker(session)).invite_user
    moderator({"action": "close"})
    assert (await CslInitPipeline().select_speaker(session)).meta == {"closing": True}


async def test_tutor_can_reply_to_the_exchange_without_feedback_or_intervention_modes(moderator):
    session = make_session(["peer1", "peer2"])
    session.last_message.text = "Does fairness tell us what happens on just one flip?"
    moderator({"action": "tutor"})
    reply = await CslInitPipeline().select_speaker(session)
    assert (reply.agent_id, reply.directive, reply.meta) == ("tutor", "reply", {"respondTo": 2})
    session.last_message.text = "There's nothing else I can think of to try."
    moderator({"action": "close"})
    assert (await CslInitPipeline().select_speaker(session)).invite_user


async def test_named_question_goes_to_its_addressee(moderator):
    session = make_session(["tutor", "peer2", "tutor"])
    session.last_message.text = "Marcus, if the log says pending, what will you do?"
    moderator({"action": "peer", "speaker": "peer2"})
    selected = await CslInitPipeline().select_speaker(session)
    assert (selected.agent_id, selected.meta) == ("peer1", {"respondTo": 3})


@pytest.mark.parametrize("explanation", ["An older sticker can remain on the cover.", "  "])
async def test_peer_speech_uses_one_account_and_the_public_exchange(explanation, moderator, monkeypatch):
    session = make_session(["tutor", "peer2"])
    belief = "A sticker can outlast the check."
    question = "Who made the sticker originally?"
    session.states["peer1"] = [StateVersion(agent_id="peer1", version=0, created_at=0, state=KnowledgeState(
        explanation=explanation, explanation_accuracy="partial", beliefs=[Belief(id="b1", text=belief)],
        open_questions=[question]))]
    session.scratch["baseline"] = {"tutor": {"reference": "PRIVATE grading key"}}
    fake = moderator({"chunks": ["Yeah, the old sticker could still be there."]})
    async def unexpected_extractor(*args, **kwargs):
        pytest.fail("the speech request already contains the public exchange")
    monkeypatch.setattr(discussion.knowledge, "prepare_peer_context", unexpected_extractor)
    out = Sink()
    await CslInitPipeline().speak(session, discussion.SpeakerDecision(agent_id="peer1"), out)
    assert out.text == "Yeah, the old sticker could still be there."
    [messages] = fake.streamed
    assert session.last_message.text in str(messages)
    tail = messages[1]["content"][-1]["text"]
    assert (explanation.strip() or belief) in tail
    assert (belief in tail) == (not explanation.strip())
    assert all(term not in str(messages) for term in ("PRIVATE grading key", "partial", question))


@pytest.mark.parametrize(("language", "text"), [
    ("en", "Marcus, I see what you mean. Priya, what would you predict?"),
    ("ko", "민준 님 말씀은 이해했어요. 서연 님은 어떻게 생각하세요?"),
])
async def test_learner_can_acknowledge_one_peer_before_asking_another(language, text, moderator):
    session = make_session(["tutor", "peer1", "user"])
    session.language = language
    if language == "ko":
        session.participant("peer1").name = "민준"
        session.participant("peer2").name = "서연"
    session.last_message.text = text
    moderator({"action": "peer", "speaker": "peer2", "respond_to": 3})
    selected = await CslInitPipeline().select_speaker(session)
    assert (selected.agent_id, selected.meta) == ("peer2", {"respondTo": 3})


@pytest.mark.parametrize(("language", "text"), [
    ("en", "Tutor, would my prediction mean both cities get warmer in January?"),
    ("ko", "선생님, 제 생각대로라면 두 도시가 1월에 같이 더워져야 하나요?"),
])
async def test_peer_can_ask_tutor_for_help(language, text, moderator):
    session = make_session(["tutor", "peer1"])
    session.language = language
    session.last_message.text = text
    moderator({"action": "peer", "speaker": "peer2"})
    selected = await CslInitPipeline().select_speaker(session)
    assert (selected.agent_id, selected.directive, selected.meta) == ("tutor", "reply", {"respondTo": 2})


async def test_learner_can_end_immediately_without_hearing_every_student(moderator):
    session = make_session(["tutor", "peer1", "user"])
    session.last_message.text = "Tutor, I have to go. Please wrap up."
    moderator({"action": "close"})
    selected = await CslInitPipeline().select_speaker(session)
    assert selected.directive == "close" and selected.meta == {"closing": True}


@pytest.mark.parametrize(("language", "learner_text"), [
    ("en", "I think tails is due. Would you switch bets with a different person flipping?"),
    ("ko", "두 숟가락이 같은 온도니까 온도 차이만으로는 설명이 안 돼요."),
])
async def test_invitation_annotation_preserves_what_the_learner_actually_said(language, learner_text):
    session = make_session(["tutor", "peer1", "tutor", "user"])
    session.language = language
    learner = session.last_message
    learner.text = learner_text
    learner.invited = True
    request = discussion.speak_request(
        session, discussion.SpeakerDecision(agent_id="tutor", directive="reply"), learner_led=True,
    )
    rendered = request[1]["content"][-2]["text"]
    assert rendered == f"{discussion.USER_LABEL[language]} (after a tutor invitation): {learner_text}"
    assert learner.invited  # The public event still records that the learner took the offered turn.


@pytest.mark.parametrize(("action", "needs_reference"), [
    ("open", False), ("invite", False), ("close", False), ("reply", True),
])
def test_tutor_gets_the_class_exchange_to_summarize_and_facts_when_needed(action, needs_reference):
    session = make_session(["tutor", "peer1", "user"])
    session.scratch["baseline"] = {"tutor": {"reference": "Fact only in tutor notes", "key_points": ["Full lesson checklist"]}}
    request = discussion.speak_request(session, discussion.SpeakerDecision(agent_id="tutor", directive=action), learner_led=True)
    assert ("Fact only in tutor notes" in str(request)) == needs_reference
    assert "Full lesson checklist" not in str(request)
    assert session.last_message.text in str(request)


async def test_opening_prediction_gets_a_classmate_reply_before_routine_handback(moderator):
    session = make_session(["peer1"])
    session.last_message.text = "After four heads I would bet on tails to even things up."
    moderator({"action": "invite", "speaker": "peer2", "respond_to": None})
    decision = await CslInitPipeline().select_speaker(session)
    assert decision.agent_id == "peer2" and not decision.invite_user

    session.participants = [p for p in session.participants if p.id != "peer2"]
    assert (await CslInitPipeline().select_speaker(session)).invite_user


@pytest.mark.parametrize("question", [
    "I still think tails is due. Would a different flipper change your bet?",
    "두 숟가락 모두 21도였어요. 그럼 손으로 느낀 차이는 어디서 생긴 걸까요?",
])
async def test_tutor_takes_an_invited_learners_new_question_as_a_question(moderator, question):
    session = make_session(["peer1", "tutor", "user"])
    session.messages[1].meta = {"invite": True}
    session.last_message.invited = True
    session.last_message.text = question
    moderator({"action": "close"})
    decision = await CslInitPipeline().select_speaker(session)
    assert (decision.directive, decision.meta) == ("reply", {"respondTo": 3})
    session.turn_limit = len(session.transcript) + 1
    assert (await CslInitPipeline().select_speaker(session)).directive == "reply"
