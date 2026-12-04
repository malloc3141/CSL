from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import openrouter
from app.llm import LLM, set_model_override
from app.main import create_app
from app.session import Session, current_session
from helpers import fast_mock, make_settings

AUTH = {"Authorization": "Bearer s3cret"}
MODELS = {
    "data": [
        {"id": "a/main", "name": "Main", "pricing": {"prompt": "0.000002", "completion": "0.00001"}, "context_length": 1000},
        {"id": "a/fast", "name": "Fast", "pricing": {"prompt": "0.0000001", "completion": "0.0000005"}},
        {"id": "openrouter/auto", "pricing": {"prompt": "-1", "completion": "-1"}},
    ]
}
KEY = {"data": {"label": "csl", "usage": 1.25, "usage_daily": 0.5, "limit": 40, "limit_remaining": 38.75}}


@pytest.fixture(autouse=True)
def fake_openrouter(monkeypatch):
    calls: list[str] = []

    async def fake_get(url, api_key=None):
        calls.append(url)
        if url.endswith("/models"):
            return MODELS
        if url.endswith("/key"):
            assert api_key == "sk-test"
            return KEY
        raise AssertionError(url)

    monkeypatch.setattr(openrouter, "_get", fake_get)
    monkeypatch.setattr(openrouter, "_models", None)
    set_model_override("", "")
    yield calls
    set_model_override("", "")


def make_app(tmp_path, **kw):
    settings = make_settings(
        tmp_path, admin_token="s3cret", openrouter_api_key="sk-test", openrouter_model="a/main", **kw
    )
    return create_app(settings, fast_mock())


def test_model_override_is_validated_applied_and_persisted(tmp_path):
    with TestClient(make_app(tmp_path)) as http:
        assert http.get("/api/admin/config").status_code == 401
        cfg = http.get("/api/admin/config", headers=AUTH).json()
        assert cfg == {
            "pipeline": "mock", "model": "a/main", "modelFast": "", "defaultModel": "a/main",
            "defaultModelFast": "", "overridden": False, "apiKeySet": True,
        }
        bad = http.put("/api/admin/config", headers=AUTH, json={"model": "nope/x", "modelFast": ""})
        assert bad.status_code == 422
        cfg = http.put("/api/admin/config", headers=AUTH, json={"model": "", "modelFast": "a/fast"}).json()
        assert cfg["model"] == "a/main" and cfg["modelFast"] == "a/fast" and cfg["overridden"]
        models = http.get("/api/admin/models", headers=AUTH).json()
        assert [m["id"] for m in models] == ["a/fast", "a/main", "openrouter/auto"]
        assert models[1]["promptPrice"] == pytest.approx(2.0) and models[2]["promptPrice"] == 0

    set_model_override("", "")  # as after a process restart
    with TestClient(make_app(tmp_path)) as http:
        cfg = http.get("/api/admin/config", headers=AUTH).json()
        assert cfg["modelFast"] == "a/fast" and cfg["overridden"]
        cfg = http.put("/api/admin/config", headers=AUTH, json={}).json()
        assert cfg["modelFast"] == "" and not cfg["overridden"]


def test_usage_sessions_and_history(tmp_path):
    with TestClient(make_app(tmp_path)) as http:
        sid = http.post("/api/sessions", json={"topic": "t"}).json()["sessionId"]
        store = http.app.state.store
        ts = time.time()
        store.log_event(sid, 9001, ts, "llm.call", {"model": "a/main", "seconds": 2.0, "promptTokens": 1000,
                                                   "completionTokens": 100, "cost": 0.5})
        # no reported cost -> estimated from the list price: 1000*2/1M + 100*10/1M = 0.003
        store.log_event(sid, 9002, ts, "llm.call", {"model": "a/main", "seconds": 1.0, "promptTokens": 1000,
                                                   "completionTokens": 100})
        store.log_event(sid, 9003, ts, "llm.call", {"model": "x/unknown", "seconds": 1.0, "promptTokens": 5,
                                                   "completionTokens": 5, "reasoningTokens": 3})
        store.log_event(sid, 9004, ts, "llm.call", {"model": "a/main", "seconds": 0.5, "error": "boom"})
        # Two calls that report prompt-cache figures: 600 of 1000 input tokens read from the cache.
        store.log_event(sid, 9005, ts, "llm.call", {"model": "a/fast", "seconds": 1.0, "promptTokens": 800,
                                                   "completionTokens": 10, "cost": 0.0, "cachedTokens": 600})
        store.log_event(sid, 9006, ts, "llm.call", {"model": "a/fast", "seconds": 1.0, "promptTokens": 200,
                                                   "completionTokens": 10, "cost": 0.0, "cachedTokens": 0,
                                                   "cacheWriteTokens": 150})

        usage = http.get("/api/admin/usage?tzOffset=540", headers=AUTH).json()
        total = usage["total"]
        assert total["calls"] == 6 and total["errors"] == 1 and total["unpricedCalls"] == 1
        assert total["cost"] == pytest.approx(0.503) and total["estimated"]
        assert total["reasoningTokens"] == 3 and total["promptTokens"] == 3005
        # The hit rate only counts calls that reported a cache figure (1000 of the 3005 input tokens).
        assert total["cachedTokens"] == 600 and total["cacheWriteTokens"] == 150
        assert total["cacheMeasuredTokens"] == 1000 and total["cacheHitRate"] == pytest.approx(0.6)
        assert usage["byModel"][0]["key"] == "a/main" and usage["byModel"][0]["calls"] == 3
        assert usage["byModel"][0]["cacheHitRate"] is None and usage["byModel"][0]["cacheMeasuredTokens"] == 0
        assert len(usage["byDay"]) == 1 and len(usage["byDay"][0]["key"]) == 10
        assert usage["openrouter"]["usage"] == 1.25 and usage["openrouter"]["limitRemaining"] == 38.75

        rows = http.get("/api/admin/sessions", headers=AUTH).json()
        assert rows[0]["sessionId"] == sid and rows[0]["llmCalls"] == 6 and rows[0]["live"]
        assert rows[0]["cost"] == pytest.approx(0.503)
        detail = http.get(f"/api/admin/sessions/{sid}", headers=AUTH).json()
        assert detail["live"] and detail["snapshot"]["sessionId"] == sid
        assert http.get("/api/admin/sessions/nope", headers=AUTH).status_code == 404

    # After a restart the session is not in memory; the detail comes from SQLite without restoring it.
    with TestClient(make_app(tmp_path)) as http:
        detail = http.get(f"/api/admin/sessions/{sid}", headers=AUTH).json()
        assert not detail["live"] and detail["snapshot"]["topic"] == "t"
        assert sid not in http.app.state.registry.runners
        assert not http.get("/api/admin/sessions", headers=AUTH).json()[0]["live"]


def test_surveys_lists_the_last_answers_of_each_usage_log_session(tmp_path):
    with TestClient(make_app(tmp_path)) as http:
        assert http.get("/api/admin/surveys").status_code == 401
        store = http.app.state.store

        def log(sid, event_type, payload, client_ts, server_ts, nickname="민수"):
            store.log_usage(sid, nickname, event_type, payload, client_ts, server_ts, None)

        # Answered: the pre survey was sent twice, the discussion ended twice (one reopen), both ends answered.
        log("a", "session_start", {"topic": "계절", "language": "ko", "pipeline": "csl"}, None, 100.0, nickname=None)
        log("a", "pre_survey", {"understanding": 1, "focus": "f"}, 10.0, 110.0)
        log("a", "pre_survey", {"understanding": 2, "focus": "f"}, 11.0, 111.0)
        log("a", "tab_hidden", {}, 12.0, 112.0)
        log("a", "session_end", {"reason": "completed"}, None, 200.0)
        log("a", "post_survey", {"understanding": 3, "discovered": 4, "reuse": 5, "explanation": "old", "comment": "",
                                 "round": 0}, 20.0, 210.0)
        log("a", "session_end", {"reason": "user_ended"}, None, 300.0)
        log("a", "post_survey", {"understanding": 4, "discovered": 5, "reuse": 9, "explanation": "축이 기울어서",
                                 "comment": "좋았어요", "round": 1}, 30.0, 310.0)
        # Skipped, with values a browser should never send.
        log("b", "session_start", {"topic": "t", "language": "en", "pipeline": "csl-init"}, None, 400.0, nickname=None)
        log("b", "pre_survey", {"understanding": "5"}, 40.0, 410.0, nickname=None)
        log("b", "session_end", {"reason": "left"}, None, 420.0, nickname=None)
        log("b", "post_survey_skipped", {"via": "button", "round": 0}, 43.0, 430.0, nickname=None)
        # Still in the discussion; and a session from before the usage log (no session_start) is left out.
        log("c", "session_start", {"topic": "t2", "language": "en", "pipeline": "mock"}, None, 500.0)
        log("d", "post_survey", {"understanding": 3}, 50.0, 510.0)

        rows = http.get("/api/admin/surveys", headers=AUTH).json()
        assert [r["sessionId"] for r in rows] == ["c", "b", "a"]  # newest first
        c, b, a = rows
        assert a == {
            "sessionId": "a", "nickname": "민수", "topic": "계절", "language": "ko", "pipeline": "csl",
            "startedAt": 100.0, "endReason": "user_ended", "preUnderstanding": 2, "postAnswered": True,
            "postUnderstanding": 4, "postDiscovered": 5, "postReuse": None, "postExplanation": "축이 기울어서",
            "postComment": "좋았어요", "postAnsweredAt": 310.0, "postRounds": 2, "postSkipped": False,
        }
        assert b["nickname"] is None and b["preUnderstanding"] is None and b["endReason"] == "left"
        assert b["postSkipped"] and not b["postAnswered"] and b["postRounds"] == 0 and b["postExplanation"] == ""
        assert c["endReason"] is None and c["preUnderstanding"] is None and not c["postAnswered"] and not c["postSkipped"]


def test_usage_without_key_skips_openrouter(tmp_path, fake_openrouter):
    app = create_app(make_settings(tmp_path, admin_token="s3cret"), fast_mock())
    with TestClient(app) as http:
        usage = http.get("/api/admin/usage", headers=AUTH).json()
        assert usage["total"]["calls"] == 0 and usage["openrouter"] is None
    assert fake_openrouter == []  # no network call at all


def test_llm_uses_override_and_logs_cost(tmp_path):
    llm = LLM(make_settings(tmp_path, openrouter_model="a/main", openrouter_model_fast="a/fast"))
    assert llm._model(None, fast=True) == "a/fast"
    set_model_override("b/main", "")
    assert llm._model(None, fast=False) == "b/main" and llm._model(None, fast=True) == "a/fast"

    session = Session("s", "t", "ko", 10)
    logged: list[tuple[str, dict]] = []
    session.log = lambda type_, data: logged.append((type_, data))
    token = current_session.set(session)
    try:
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, cost=0.0012,
                                completion_tokens_details=SimpleNamespace(reasoning_tokens=3))
        llm._log("complete", "b/main", time.monotonic(), usage, 20)
        cached = SimpleNamespace(prompt_tokens=900, completion_tokens=5,
                                 prompt_tokens_details=SimpleNamespace(cached_tokens=700, cache_write_tokens=0))
        llm._log("complete", "b/main", time.monotonic(), cached, 20)
        missed = SimpleNamespace(prompt_tokens=900, completion_tokens=5,
                                 prompt_tokens_details=SimpleNamespace(cached_tokens=0, cache_write_tokens=880))
        llm._log("complete", "b/main", time.monotonic(), missed, 20)
    finally:
        current_session.reset(token)
    data = logged[0][1]
    assert data["cost"] == 0.0012 and data["reasoningTokens"] == 3 and data["promptTokens"] == 10
    assert "cachedTokens" not in data  # the provider reported no cache figure
    assert logged[1][1]["cachedTokens"] == 700 and "cacheWriteTokens" not in logged[1][1]
    assert logged[2][1]["cachedTokens"] == 0 and logged[2][1]["cacheWriteTokens"] == 880


def test_delete_session_removes_it_everywhere(tmp_path):
    from starlette.websockets import WebSocketDisconnect

    with TestClient(make_app(tmp_path)) as http:
        user = http.post("/api/users/login", json={"name": "deleter"}).json()["user"]["userId"]
        sid = http.post("/api/sessions", json={"topic": "gone", "userId": user}).json()["sessionId"]
        keep = http.post("/api/sessions", json={"topic": "kept"}).json()["sessionId"]
        store = http.app.state.store
        store.log_event(sid, 9001, time.time(), "llm.call", {"model": "a/main", "promptTokens": 10, "cost": 0.25})
        store.log_usage(sid, "deleter", "post_survey", {"understanding": 3}, None, time.time(), None)

        assert http.delete(f"/api/admin/sessions/{sid}").status_code == 401
        # The admin page on another origin (a local frontend) needs DELETE in the CORS preflight.
        preflight = http.options(f"/api/admin/sessions/{sid}", headers={
            "Origin": "http://localhost:3000", "Access-Control-Request-Method": "DELETE",
            "Access-Control-Request-Headers": "authorization"})
        assert preflight.status_code == 200 and "DELETE" in preflight.headers["access-control-allow-methods"]
        # Deleted while a client is connected: its socket is closed and nothing of it is written again.
        with pytest.raises(WebSocketDisconnect):
            with http.websocket_connect(f"/ws/sessions/{sid}") as ws:
                assert ws.receive_json()["type"] == "session.snapshot"
                assert http.delete(f"/api/admin/sessions/{sid}", headers=AUTH).status_code == 204
                while True:
                    ws.receive_json()

        assert sid not in http.app.state.registry.runners
        assert http.get(f"/api/sessions/{sid}").status_code == 404
        assert http.get(f"/api/admin/sessions/{sid}", headers=AUTH).status_code == 404
        assert http.get(f"/api/admin/sessions/{sid}/events", headers=AUTH).json() == []
        assert [r["sessionId"] for r in http.get("/api/admin/sessions", headers=AUTH).json()] == [keep]
        assert http.get("/api/admin/usage", headers=AUTH).json()["total"]["calls"] == 0
        assert http.get(f"/api/users/{user}/sessions").json() == []
        assert http.portal.call(store.list_usage, sid) == [] and http.portal.call(store.list_usage, keep)
        assert sid not in {row["sessionId"] for row in http.get("/api/admin/surveys", headers=AUTH).json()}
        with pytest.raises(WebSocketDisconnect) as closed:
            with http.websocket_connect(f"/ws/sessions/{sid}") as ws:
                ws.receive_json()
        assert closed.value.code == 4404
        assert http.delete(f"/api/admin/sessions/{sid}", headers=AUTH).status_code == 404
        assert http.delete("/api/admin/sessions/nope", headers=AUTH).status_code == 404

    # A stored session that is not in memory is deleted without being restored, and stays gone.
    with TestClient(make_app(tmp_path)) as http:
        assert http.delete(f"/api/admin/sessions/{keep}", headers=AUTH).status_code == 204
        assert keep not in http.app.state.registry.runners
    with TestClient(make_app(tmp_path)) as http:
        assert http.get("/api/admin/sessions", headers=AUTH).json() == []
        assert http.get(f"/api/sessions/{sid}").status_code == 404
