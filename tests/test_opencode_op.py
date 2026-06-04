"""Offline unit tests for the OpenCode operator.

No `opencode` binary or network required: the fallback logic is tested against
a fake client, and the HTTP client is tested against a throwaway
ThreadingHTTPServer serving canned responses.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ocevolve.config import ModelChoice
from ocevolve.opencode_op import (
    Attempt,
    MutationResult,
    OpenCodeClient,
    OpenCodeError,
    _classify_error,
    _extract_text,
    _free_port,
    mutate_with_client,
)


def model(provider: str, name: str) -> ModelChoice:
    return ModelChoice(provider=provider, name=name)


# --------------------------------------------------------------------------
# Fake client for mutate_with_client fallback logic
# --------------------------------------------------------------------------


def ok_reply(text="done", cost=0.0, tokens=0) -> dict:
    return {
        "info": {"error": None, "cost": cost, "tokens": {"total": tokens}},
        "parts": [{"type": "text", "text": text}],
    }


def error_reply(name="ProviderAuthError") -> dict:
    return {"info": {"error": {"name": name, "data": {}}}, "parts": []}


class FakeClient:
    """Returns a scripted reply per prompt() call (keyed by call index).

    A reply may be a dict (returned), or an Exception instance (raised).
    """

    def __init__(self, replies: list):
        self.replies = replies
        self.prompt_calls: list[tuple[str, str]] = []
        self.sessions_created = 0

    def create_session(self, *, title="x") -> str:
        self.sessions_created += 1
        return f"ses_{self.sessions_created}"

    def prompt(self, session_id, text, provider, model, **kw) -> dict:
        idx = len(self.prompt_calls)
        self.prompt_calls.append((provider, model))
        r = self.replies[idx]
        if isinstance(r, Exception):
            raise r
        return r


def test_first_model_succeeds():
    client = FakeClient([ok_reply(text="hi", cost=0.01, tokens=123)])
    res = mutate_with_client(
        client, Path("/wt"), "prompt", [model("opencode", "m1"), model("opencode", "m2")],
        check_dirty=lambda _p: True,
    )
    assert res.success
    assert res.provider == "opencode" and res.model == "m1"
    assert res.text == "hi"
    assert res.cost == 0.01 and res.tokens_total == 123
    assert client.prompt_calls == [("opencode", "m1")]  # no fallback needed


def test_fallback_on_assistant_error():
    client = FakeClient([error_reply("ProviderAuthError"), ok_reply(text="second")])
    res = mutate_with_client(
        client, Path("/wt"), "prompt", [model("anthropic", "m1"), model("opencode", "m2")],
        check_dirty=lambda _p: True,
    )
    assert res.success
    assert (res.provider, res.model) == ("opencode", "m2")
    assert [a.error_kind for a in res.attempts] == ["ProviderAuthError"]
    assert client.prompt_calls == [("anthropic", "m1"), ("opencode", "m2")]


def test_fallback_on_transport_error():
    client = FakeClient([OpenCodeError("boom"), ok_reply()])
    res = mutate_with_client(
        client, Path("/wt"), "p", [model("a", "1"), model("b", "2")],
        check_dirty=lambda _p: True,
    )
    assert res.success and res.model == "2"
    assert res.attempts[0].error_kind == "request_error"


def test_empty_session_triggers_fallback():
    # First model "succeeds" but leaves the tree clean -> no_changes -> fallback.
    dirty_states = iter([False, True])
    client = FakeClient([ok_reply(text="noop"), ok_reply(text="real")])
    res = mutate_with_client(
        client, Path("/wt"), "p", [model("a", "1"), model("b", "2")],
        check_dirty=lambda _p: next(dirty_states),
    )
    assert res.success and res.model == "2"
    assert res.attempts[0].error_kind == "no_changes"


def test_require_changes_false_accepts_clean_tree():
    client = FakeClient([ok_reply(text="noop")])
    res = mutate_with_client(
        client, Path("/wt"), "p", [model("a", "1")],
        require_changes=False, check_dirty=lambda _p: False,
    )
    assert res.success and res.model == "1"


def test_all_models_fail():
    client = FakeClient([error_reply("ProviderAuthError"), error_reply("UnknownError")])
    res = mutate_with_client(
        client, Path("/wt"), "p", [model("a", "1"), model("b", "2")],
        check_dirty=lambda _p: True,
    )
    assert not res.success
    assert res.error_kind == "UnknownError"
    assert len(res.attempts) == 2


def test_no_models():
    res = mutate_with_client(FakeClient([]), Path("/wt"), "p", [])
    assert not res.success and res.error_kind == "no_models"


# --------------------------------------------------------------------------
# Helper unit tests
# --------------------------------------------------------------------------


def test_extract_text_concatenates_text_parts_only():
    parts = [
        {"type": "step-start"},
        {"type": "reasoning", "text": "thinking"},
        {"type": "text", "text": "hello "},
        {"type": "text", "text": "world"},
        {"type": "step-finish"},
    ]
    assert _extract_text(parts) == "hello world"


def test_classify_error_uses_name_field():
    kind, detail = _classify_error({"name": "MessageAbortedError", "data": {"x": 1}})
    assert kind == "MessageAbortedError"
    assert "MessageAbortedError" in detail


def test_classify_error_handles_non_dict():
    kind, _ = _classify_error("weird")
    assert kind == "UnknownError"


def test_free_port_is_usable_int():
    p = _free_port()
    assert isinstance(p, int) and 1024 < p < 65536


# --------------------------------------------------------------------------
# OpenCodeClient against a throwaway HTTP server
# --------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    routes: dict = {}  # set per-server below

    def log_message(self, *a):  # silence
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode() if payload is not None else b""
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _dispatch(self, method):
        for (m, path), responder in self.server.routes.items():  # type: ignore[attr-defined]
            if m == method and self.path == path:
                length = int(self.headers.get("content-length", 0))
                raw = self.rfile.read(length) if length else b""
                req_body = json.loads(raw) if raw else None
                code, payload = responder(req_body)
                self._send(code, payload)
                return
        self._send(404, {"error": "not found"})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")


@pytest.fixture
def http_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.routes = {}  # type: ignore[attr-defined]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        host, port = server.server_address
        yield server, f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


def test_client_health_providers_session_prompt(http_server):
    server, base = http_server
    server.routes = {  # type: ignore[attr-defined]
        ("GET", "/global/health"): lambda _b: (200, {"healthy": True}),
        ("GET", "/provider"): lambda _b: (200, {"connected": ["opencode"], "all": []}),
        ("POST", "/session"): lambda _b: (200, {"id": "ses_abc"}),
        ("POST", "/session/ses_abc/message"): lambda b: (200, ok_reply(text="ok")),
    }
    client = OpenCodeClient(base, timeout=5)
    assert client.health() == {"healthy": True}
    assert client.connected_providers() == ["opencode"]
    sid = client.create_session()
    assert sid == "ses_abc"
    resp = client.prompt(sid, "hi", "opencode", "m")
    assert _extract_text(resp["parts"]) == "ok"


def test_client_raises_on_http_error(http_server):
    server, base = http_server
    server.routes = {  # type: ignore[attr-defined]
        ("POST", "/session"): lambda _b: (500, {"error": "boom"}),
    }
    client = OpenCodeClient(base, timeout=5)
    with pytest.raises(OpenCodeError) as e:
        client.create_session()
    assert "HTTP 500" in str(e.value)


def test_client_create_session_missing_id(http_server):
    server, base = http_server
    server.routes = {  # type: ignore[attr-defined]
        ("POST", "/session"): lambda _b: (200, {"no_id": True}),
    }
    client = OpenCodeClient(base, timeout=5)
    with pytest.raises(OpenCodeError):
        client.create_session()


def test_client_connection_refused_raises():
    # Nothing listening on this port.
    client = OpenCodeClient("http://127.0.0.1:1", timeout=1)
    with pytest.raises(OpenCodeError):
        client.health(timeout=1)
