import os
import stat
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from hybriddev.api.app import create_app, load_token
from hybriddev.config.settings import data_dir
from tests.conftest import make


def test_concurrent_token_creation_and_permissions():
    workers = 8
    barrier = Barrier(workers)

    def load(_):
        barrier.wait(timeout=10)
        return load_token()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        tokens = list(pool.map(load, range(workers)))
    path = data_dir() / "api_token"
    assert tokens == [path.read_text()] * workers
    assert tokens[0]
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_empty_token_prevents_startup():
    (data_dir() / "api_token").write_text("")
    with pytest.raises(ValueError, match="Invalid HybridDev API token"):
        load_token()


def test_rest_requires_bearer_scheme(store):
    cfg, orch = make(store)
    client = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    token = load_token()
    for invalid in [token, f"Basic {token}", f"Bearer{token}"]:
        reply = client.get("/api/v1/tasks", headers={"Authorization": invalid})
        assert reply.status_code == 401
        assert reply.headers["www-authenticate"] == "Bearer"
    reply = client.get("/api/v1/tasks", headers={"Authorization": f"bearer {token}"})
    assert reply.status_code == 200


def test_websocket_restricts_browser_origins(store):
    cfg, orch = make(store)
    client = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    url = "/api/v1/ws"
    for origin in ["https://localhost.example", "http://127.0.0.10", "http://localhost@remote",
                   "http://localhost:65536", "null", "http://localhost/path"]:
        with pytest.raises(WebSocketDisconnect) as err, client.websocket_connect(url, headers={"Origin": origin}):
            pass
        assert err.value.code == 4403
    for origin in ["http://127.0.0.1:8765", "https://localhost", "http://[::1]:8765"]:
        with client.websocket_connect(url, headers={"Origin": origin}) as ws:
            ws.send_text(load_token())
            assert ws.receive_json() == {"authenticated": True}


def test_remote_verifiers_must_match_host_profile(store, project):
    import sys

    from fastapi.testclient import TestClient

    from hybriddev.api.app import create_app, load_token
    from tests.conftest import make

    command = [sys.executable, "-V"]
    cfg, orch = make(store, {"verification": {"profiles": {"python-version": [command]}}})
    client = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    headers = {"Authorization": f"Bearer {load_token()}"}
    task = {"id": "t", "title": "Check", "description": "Check Python version", "verify": [[sys.executable, "-VV"]]}
    body = {"project_root": str(project), "prompt": "Check", "plan": {"mode": "direct", "tasks": [task]}}
    assert client.post("/api/v1/runs", json=body, headers=headers).status_code == 403
    assert not store.q("SELECT id FROM runs")
    task["verify"] = [command]
    assert client.post("/api/v1/runs", json=body, headers=headers).status_code == 201
