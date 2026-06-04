"""OpenCode mutation operator (DESIGN.md §5).

Replaces OpenEvolve's `LLMEnsemble.generate`. For one mutation we:

1. Start a short-lived headless OpenCode server bound to the candidate's
   worktree (`cwd = worktree`), on its own port.
2. Wait for `/global/health`.
3. Create a session and send the mutation prompt synchronously
   (`POST /session/{id}/message`).
4. Inspect the assistant message: a non-null `error`, or a worktree the agent
   left unchanged, triggers fallback to the next configured model.
5. Tear the server down.

The server operates on whatever project lives at its launch `cwd`, which is how
we bind it to a specific worktree. Serial execution (one session at a time)
makes "one server, one port, one sandbox" trivial.

Verified against opencode 1.2.27 (`/doc` reports api version 0.0.3). Endpoint
and field names move between releases — confirm against your installed `/doc`
if you upgrade (DESIGN.md §5).

Pure stdlib (urllib) — no httpx/requests dependency.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol, Sequence

from ocevolve import git_ops

DEFAULT_HOST = "127.0.0.1"
DEFAULT_BINARY = "opencode"
DEFAULT_STARTUP_TIMEOUT = 60.0
DEFAULT_REQUEST_TIMEOUT = 600.0
DEFAULT_SESSION_TITLE = "ocevolve mutation"


class OpenCodeError(RuntimeError):
    """Any failure talking to the OpenCode server."""


class ServerStartError(OpenCodeError):
    """The server process exited or never became healthy."""


class ModelLike(Protocol):
    provider: str
    name: str


@dataclass(frozen=True)
class Attempt:
    provider: str
    model: str
    error_kind: str  # e.g. "ProviderAuthError", "no_changes", "request_error"
    detail: str = ""


@dataclass
class MutationResult:
    success: bool
    provider: str | None = None
    model: str | None = None
    session_id: str | None = None
    text: str = ""
    cost: float = 0.0
    tokens_total: int = 0
    error_kind: str | None = None
    error_detail: str = ""
    attempts: list[Attempt] = field(default_factory=list)


def _free_port() -> int:
    """Ask the OS for an unused TCP port. There's a small TOCTOU window before
    OpenCode binds it, but under serial execution that's not a real risk."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((DEFAULT_HOST, 0))
        return s.getsockname()[1]


def _extract_text(parts: Sequence[dict]) -> str:
    return "".join(
        p.get("text", "") for p in parts if p.get("type") == "text" and p.get("text")
    )


def _classify_error(err: object) -> tuple[str, str]:
    """Map an assistant-message `error` object to (kind, detail)."""
    if isinstance(err, dict):
        kind = err.get("name") or "UnknownError"
        return kind, json.dumps(err)[:500]
    return "UnknownError", str(err)[:500]


class OpenCodeClient:
    """Thin HTTP client for the endpoints the operator uses."""

    def __init__(
        self,
        base_url: str,
        *,
        password: str | None = None,
        timeout: float = DEFAULT_REQUEST_TIMEOUT,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._headers: dict[str, str] = {"content-type": "application/json"}
        if password:
            # Best-effort: the server enables auth via OPENCODE_SERVER_PASSWORD.
            # The OpenAPI doc declares no security scheme; basic auth is the
            # common convention. Localhost binding is the real safety boundary.
            token = base64.b64encode(f"opencode:{password}".encode()).decode()
            self._headers["Authorization"] = f"Basic {token}"

    def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        timeout: float | None = None,
    ) -> dict | None:
        url = self.base_url + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        for k, v in self._headers.items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            raise OpenCodeError(f"{method} {path} -> HTTP {e.code}: {detail[:500]}")
        except (urllib.error.URLError, OSError) as e:
            raise OpenCodeError(f"{method} {path} failed: {e}")
        return json.loads(raw) if raw.strip() else None

    def health(self, *, timeout: float | None = None) -> dict | None:
        return self._request("GET", "/global/health", timeout=timeout or 5.0)

    def providers(self) -> dict:
        return self._request("GET", "/provider") or {}

    def connected_providers(self) -> list[str]:
        return list(self.providers().get("connected", []))

    def create_session(self, *, title: str = DEFAULT_SESSION_TITLE) -> str:
        resp = self._request("POST", "/session", {"title": title})
        if not resp or "id" not in resp:
            raise OpenCodeError(f"session.create returned no id: {resp!r}")
        return resp["id"]

    def prompt(
        self,
        session_id: str,
        text: str,
        provider: str,
        model: str,
        *,
        system: str | None = None,
        agent: str | None = None,
        timeout: float | None = None,
    ) -> dict:
        body: dict = {
            "model": {"providerID": provider, "modelID": model},
            "parts": [{"type": "text", "text": text}],
        }
        if system:
            body["system"] = system
        if agent:
            body["agent"] = agent
        resp = self._request(
            "POST", f"/session/{session_id}/message", body, timeout=timeout
        )
        if not resp:
            raise OpenCodeError("session.prompt returned empty response")
        return resp


class OpenCodeServer:
    """Context manager owning one `opencode serve` subprocess bound to `cwd`."""

    def __init__(
        self,
        cwd: Path,
        *,
        host: str = DEFAULT_HOST,
        port: int | None = None,
        password: str | None = None,
        binary: str = DEFAULT_BINARY,
        startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        env: dict[str, str] | None = None,
    ):
        self.cwd = Path(cwd)
        self.host = host
        self.port = port
        self.password = password
        self.binary = binary
        self.startup_timeout = startup_timeout
        self.request_timeout = request_timeout
        self.extra_env = env or {}
        self.base_url: str = ""
        self.client: OpenCodeClient | None = None
        self._proc: subprocess.Popen | None = None
        self._log = None

    def __enter__(self) -> "OpenCodeServer":
        self.port = self.port or _free_port()
        self.base_url = f"http://{self.host}:{self.port}"
        self._log = tempfile.NamedTemporaryFile(
            "w+", suffix=".oclog", prefix="ocevolve-", delete=False
        )

        proc_env = os.environ.copy()
        if self.password:
            proc_env["OPENCODE_SERVER_PASSWORD"] = self.password
        proc_env.update(self.extra_env)

        try:
            self._proc = subprocess.Popen(
                [self.binary, "serve", "--port", str(self.port), "--hostname", self.host],
                cwd=str(self.cwd),
                stdout=self._log,
                stderr=subprocess.STDOUT,
                env=proc_env,
            )
        except FileNotFoundError as e:
            self._log.close()
            raise ServerStartError(
                f"could not launch '{self.binary}' (is OpenCode installed and on PATH?): {e}"
            )

        self.client = OpenCodeClient(
            self.base_url, password=self.password, timeout=self.request_timeout
        )
        self._await_health()
        return self

    def _await_health(self) -> None:
        deadline = time.monotonic() + self.startup_timeout
        assert self.client is not None
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                raise ServerStartError(
                    f"opencode serve exited with code {self._proc.returncode}\n"
                    f"{self._log_tail()}"
                )
            try:
                self.client.health(timeout=2.0)
                return
            except OpenCodeError:
                time.sleep(0.25)
        raise ServerStartError(
            f"opencode serve did not become healthy within {self.startup_timeout}s\n"
            f"{self._log_tail()}"
        )

    def _log_tail(self, n: int = 4000) -> str:
        if self._log is None:
            return ""
        try:
            self._log.flush()
            return Path(self._log.name).read_text(errors="replace")[-n:]
        except OSError:
            return ""

    def __exit__(self, *exc) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=5)
        if self._log is not None:
            self._log.close()
            try:
                os.unlink(self._log.name)
            except OSError:
                pass


def mutate_with_client(
    client: OpenCodeClient,
    worktree: Path,
    prompt_text: str,
    models: Sequence[ModelLike],
    *,
    system: str | None = None,
    agent: str | None = None,
    prompt_timeout: float | None = None,
    require_changes: bool = True,
    check_dirty: Callable[[Path], bool] = git_ops.is_dirty,
    session_title: str = DEFAULT_SESSION_TITLE,
) -> MutationResult:
    """Drive one mutation against an already-running server.

    Tries each model in order; on an assistant error, a transport error, or an
    empty (no-change) session, falls back to the next model. Returns on the
    first model that produces changes (or any successful reply when
    `require_changes` is False).
    """
    if not models:
        return MutationResult(success=False, error_kind="no_models")

    attempts: list[Attempt] = []
    for m in models:
        try:
            session_id = client.create_session(title=session_title)
            resp = client.prompt(
                session_id,
                prompt_text,
                m.provider,
                m.name,
                system=system,
                agent=agent,
                timeout=prompt_timeout,
            )
        except OpenCodeError as e:
            attempts.append(Attempt(m.provider, m.name, "request_error", str(e)[:500]))
            continue

        info = resp.get("info", {})
        err = info.get("error")
        if err:
            kind, detail = _classify_error(err)
            attempts.append(Attempt(m.provider, m.name, kind, detail))
            continue

        if require_changes and not check_dirty(worktree):
            attempts.append(Attempt(m.provider, m.name, "no_changes"))
            continue

        tokens = info.get("tokens") or {}
        return MutationResult(
            success=True,
            provider=m.provider,
            model=m.name,
            session_id=session_id,
            text=_extract_text(resp.get("parts", [])),
            cost=float(info.get("cost") or 0.0),
            tokens_total=int(tokens.get("total") or 0),
            attempts=attempts,
        )

    last = attempts[-1] if attempts else None
    return MutationResult(
        success=False,
        error_kind=last.error_kind if last else "all_models_failed",
        error_detail=last.detail if last else "",
        attempts=attempts,
    )


def run_mutation(
    worktree: Path,
    prompt_text: str,
    models: Sequence[ModelLike],
    *,
    host: str = DEFAULT_HOST,
    port: int | None = None,
    password: str | None = None,
    binary: str = DEFAULT_BINARY,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
    prompt_timeout: float = DEFAULT_REQUEST_TIMEOUT,
    system: str | None = None,
    agent: str | None = None,
    require_changes: bool = True,
    check_dirty: Callable[[Path], bool] = git_ops.is_dirty,
    session_title: str = DEFAULT_SESSION_TITLE,
) -> MutationResult:
    """Start a server bound to `worktree`, run one mutation, tear it down."""
    with OpenCodeServer(
        worktree,
        host=host,
        port=port,
        password=password,
        binary=binary,
        startup_timeout=startup_timeout,
        request_timeout=prompt_timeout,
    ) as server:
        assert server.client is not None
        return mutate_with_client(
            server.client,
            worktree,
            prompt_text,
            models,
            system=system,
            agent=agent,
            prompt_timeout=prompt_timeout,
            require_changes=require_changes,
            check_dirty=check_dirty,
            session_title=session_title,
        )
