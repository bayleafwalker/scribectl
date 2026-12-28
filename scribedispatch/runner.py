"""Runner backends: one abstraction, `generate(skill, prompt) -> text`.

claude  — `claude -p` headless subprocess (frontier; installed + authenticated)
openai  — any OpenAI-compatible chat endpoint via stdlib urllib; the local
          vLLM writer model on the 3090 is this with base_url localhost:8080
fake    — canned responses from a directory; the contact tests' zero-network
          backend

codex   — `codex exec` headless subprocess, read-only sandbox
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from . import DispatchError


class ClaudeRunner:
    name = "claude"

    def __init__(self, model: str | None = None, timeout: int = 1200):
        self.model = model
        self.timeout = timeout

    def reachable(self) -> bool:
        # The CLI is local; a real auth/exec failure surfaces loudly at
        # generate time. Probing it would cost a subprocess for no signal a
        # failed dispatch doesn't already give (mirrors doctor's stance).
        return True

    def generate(self, skill: str, prompt: str) -> str:
        cmd = ["claude", "-p", "--output-format", "text"]
        if self.model:
            cmd += ["--model", self.model]
        try:
            # cwd: neutral dir so no repo's CLAUDE.md leaks into the prompt.
            proc = subprocess.run(cmd, input=prompt, capture_output=True,
                                  text=True, timeout=self.timeout, cwd=Path.home())
        except FileNotFoundError as e:
            raise DispatchError("claude CLI not found on PATH") from e
        except subprocess.TimeoutExpired as e:
            raise DispatchError(f"claude timed out after {self.timeout}s on {skill}") from e
        if proc.returncode != 0:
            raise DispatchError(f"claude failed on {skill}: {proc.stderr.strip()[:500]}")
        return proc.stdout.strip()


def codex_home() -> Path:
    """A Codex home of the dispatcher's own: the writer's everyday one carries
    global instructions and config that would leak into drafts."""
    return Path(os.environ.get("SCRIBE_DISPATCH_CODEX_HOME")
                or Path.home() / ".config" / "scribectl" / "codex")


class CodexRunner:
    name = "codex"

    def __init__(self, model: str | None = None, timeout: int = 1200):
        self.model = model
        self.timeout = timeout

    def reachable(self) -> bool:
        return shutil.which("codex") is not None and (codex_home() / "auth.json").is_file()

    def generate(self, skill: str, prompt: str) -> str:
        if not self.model:
            raise DispatchError("codex needs an explicit model, so drafts record what wrote them")
        home = codex_home()
        if not (home / "auth.json").is_file():
            raise DispatchError(f"no Codex login in {home} — run: mkdir -p {home} && "
                                f"CODEX_HOME={home} codex login")
        if any((home / n).exists() for n in ("AGENTS.md", "AGENTS.override.md")):
            raise DispatchError(f"{home} has global instructions; remove them")
        # An empty throwaway cwd keeps repo instructions out of the prompt; the
        # read-only sandbox means only the dispatcher's landing ever writes.
        with tempfile.TemporaryDirectory(prefix="scribe-codex-") as tmp:
            last = Path(tmp) / "last-message.md"
            cmd = ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check",
                   "--ephemeral", "--color", "never", "--output-last-message", str(last),
                   "--model", self.model]
            try:
                proc = subprocess.run(cmd + ["-"], input=prompt, capture_output=True,
                                      text=True, timeout=self.timeout, cwd=tmp,
                                      env={**os.environ, "CODEX_HOME": str(home)})
            except FileNotFoundError as e:
                raise DispatchError("codex CLI not found on PATH") from e
            except subprocess.TimeoutExpired as e:
                raise DispatchError(f"codex timed out after {self.timeout}s on {skill}") from e
            if proc.returncode != 0:
                raise DispatchError(f"codex failed on {skill}: {proc.stderr.strip()[-500:]}")
            text = last.read_text(encoding="utf-8").strip() if last.is_file() else ""
        if not text:
            raise DispatchError(f"codex returned nothing on {skill}")
        return text


class OpenAIRunner:
    name = "openai"

    def __init__(self, base_url: str, model: str, api_key: str | None = None,
                 temperature: float = 0.7, timeout: int = 1200):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.temperature = temperature
        self.timeout = timeout

    def reachable(self, timeout: float = 3.0) -> bool:
        """A cheap liveness probe (GET /v1/models) — the local writer may be
        stopped. Ambient watch uses this to skip fills gracefully rather than
        crash when vllm-writer is down (a stopped writer is a state, not an
        error)."""
        try:
            with urllib.request.urlopen(f"{self.base_url}/v1/models", timeout=timeout):
                return True
        except Exception:
            return False

    def generate(self, skill: str, prompt: str) -> str:
        req = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=json.dumps({
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": self.temperature,
            }).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self.last_usage = data.get("usage")
        except urllib.error.HTTPError as e:
            # The server's answer says why (e.g. context too long). Only its
            # body is quoted, and the key is struck in case the server echoes it.
            try:
                body = e.read().decode("utf-8", errors="replace")
            except Exception:
                body = ""
            if self.api_key:
                body = body.replace(self.api_key, "[key]")
            raise DispatchError(
                f"openai-compatible endpoint failed on {skill}: {e}: {body[:300]}") from e
        except Exception as e:
            raise DispatchError(f"openai-compatible endpoint failed on {skill}: {e}") from e
        try:
            choice = data["choices"][0]
            if choice.get("finish_reason") == "length":
                # A half draft must not land: the card would count as filled.
                raise DispatchError(
                    f"{skill}: the answer was cut off because prompt and answer together "
                    "exceed the model's limit; shorten the scope of the card")
            return choice["message"]["content"].strip()
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise DispatchError(f"unexpected completion shape: {json.dumps(data)[:300]}") from e


class FakeRunner:
    name = "fake"
    model = None

    def __init__(self, responses_dir: str | Path):
        self.dir = Path(responses_dir)

    def reachable(self) -> bool:
        return True

    def generate(self, skill: str, prompt: str) -> str:
        p = self.dir / f"{skill}.md"
        if not p.is_file():
            raise DispatchError(f"fake runner has no canned response for {skill} ({p})")
        return p.read_text(encoding="utf-8").strip()


def make_runner(name: str, model: str | None = None, base_url: str | None = None,
                fake_dir: str | None = None, temperature: float | None = None):
    """`temperature` is honored where the backend accepts one (openai);
    claude's CLI exposes none and the fake runner is canned — a variant route
    (#1100) that sets it on those still varies by runner/model alone."""
    if name == "claude":
        return ClaudeRunner(model=model)
    if name == "codex":
        return CodexRunner(model=model)
    if name == "openai":
        if not base_url:
            raise DispatchError("openai runner needs --base-url (e.g. http://127.0.0.1:8080)")
        return OpenAIRunner(base_url=base_url, model=model or "default",
                            api_key=os.environ.get("SCRIBE_DISPATCH_API_KEY"),
                            **({"temperature": temperature} if temperature is not None else {}))
    if name == "fake":
        if not fake_dir:
            raise DispatchError("fake runner needs --fake-dir")
        return FakeRunner(fake_dir)
    raise DispatchError(f"unknown runner {name!r} (claude, codex, openai, fake)")
