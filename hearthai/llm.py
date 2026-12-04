"""Ask an AI through a CLI you're already logged into (no API key): Codex (ChatGPT subscription),
Claude Code (Claude subscription) or Antigravity (`agy`, Google account). They run as plain chat
models in an empty temporary directory with sandboxing on and tools, skills and MCP disabled where
the CLI allows it."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .paths import STATE

CODEX_DISABLE = ["shell_tool", "unified_exec", "apps", "plugins", "browser_use", "computer_use", "view_image",
                 "hooks", "image_generation", "skill_search", "tool_suggest", "goals", "multi_agent", "sleep_tool",
                 "code_mode_host", "deferred_tool_world_state", "incremental_tools", "guardian_approval",
                 "workspace_dependencies", "mentions_v2"]
CODEX_MUST_DISABLE = {"shell_tool", "unified_exec", "apps", "plugins", "browser_use", "computer_use", "hooks"}


_usage = threading.local()  # token usage of the last answer, per thread (the main and side lanes run in parallel)


def last_usage() -> dict | None:
    """{input, cached, output} tokens of this thread's last answer, when the CLI reports them."""
    return getattr(_usage, "value", None)


class Cancelled(Exception):
    pass


class LLMError(Exception):
    pass


def _workdir() -> Path:
    d = STATE / "sandbox"
    d.mkdir(parents=True, exist_ok=True)
    return d


# Codex reads $CODEX_HOME/AGENTS.md (your global instructions for coding sessions) into every call, and no flag turns
# that off. HearthAI runs Codex with its own home that holds only your login, kept in step with ~/.codex/auth.json
# (newest copy wins both ways, so a token refresh on either side reaches the other).
_AUTH_LOCK = threading.Lock()


def _user_codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _sync_auth(src: Path, dst: Path) -> None:
    try:
        if not src.is_file():
            return
        if dst.is_file() and (dst.stat().st_mtime >= src.stat().st_mtime or dst.read_bytes() == src.read_bytes()):
            return
        tmp = dst.with_name(dst.name + ".tmp")
        tmp.write_bytes(src.read_bytes())
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
        os.utime(dst, (src.stat().st_atime, src.stat().st_mtime))
    except OSError:
        pass


def codex_home() -> Path:
    """HearthAI's own CODEX_HOME with the user's current login in it."""
    home = STATE / "codex-home"
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    with _AUTH_LOCK:
        _sync_auth(_user_codex_home() / "auth.json", home / "auth.json")
    return home


def codex_done(home: Path) -> None:
    """After a call: if Codex refreshed the login in HearthAI's home, copy it back."""
    with _AUTH_LOCK:
        _sync_auth(home / "auth.json", _user_codex_home() / "auth.json")


def _run(cmd: list[str], stdin: str, timeout: float, cancel: threading.Event | None, cwd: Path,
         env: dict | None = None) -> tuple[str, str, int]:
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         cwd=cwd, start_new_session=True, env=env)
    out: dict[str, str] = {}

    def comm():
        try:
            out["o"], out["e"] = p.communicate(stdin)
        except Exception as e:  # pipe closed by kill
            out.setdefault("o", ""), out.setdefault("e", str(e))
    th = threading.Thread(target=comm, daemon=True)
    th.start()
    t0 = time.time()
    while th.is_alive():
        th.join(0.1)
        if cancel is not None and cancel.is_set():
            _kill(p)
            raise Cancelled()
        if time.time() - t0 > timeout:
            _kill(p)
            raise LLMError(f"timed out after {timeout:.0f}s")
    return out.get("o", ""), out.get("e", ""), p.returncode


def _kill(p: subprocess.Popen) -> None:
    try:
        os.killpg(p.pid, 9)
    except (ProcessLookupError, PermissionError):
        pass


class Codex:
    name = "codex"

    def __init__(self, cfg: dict):
        self.bin = cfg.get("codex_bin") or shutil.which("codex") or str(Path.home() / ".local/bin/codex")
        self.model = cfg.get("model")
        self.effort = cfg.get("effort", "low")
        self.disable = list(CODEX_DISABLE)

    def label(self) -> str:
        return f"Codex{' ' + self.model if self.model else ''} ({self.effort})"

    def ask(self, system: str, user: str, image: str | None = None, cancel=None, timeout: float = 90,
            effort: str | None = None) -> str:
        wd = _workdir()
        with tempfile.TemporaryDirectory(dir=wd) as td:
            sysf, outf = Path(td) / "system.md", Path(td) / "answer.txt"
            sysf.write_text(system)
            for _attempt in range(2):
                cmd = [self.bin, "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
                       "--ignore-rules", "--sandbox", "read-only", "--cd", td, "--output-last-message", str(outf),
                       "-c", f"model_instructions_file='{sysf}'", "-c", "web_search='disabled'",
                       "-c", "project_doc_max_bytes=0", "-c", "skills.include_instructions=false",
                       "-c", "skills.bundled.enabled=false", "-c", "personality='none'",
                       # No coding tools or sandbox notes: about 250 fewer tokens on every call.
                       "-c", "include_apply_patch_tool=false", "-c", "include_plan_tool=false",
                       "-c", "include_permissions_instructions=false", "-c", "include_environment_context=false",
                       "-c", f"model_reasoning_effort='{effort or self.effort}'"]
                if self.model:
                    cmd += ["--model", self.model]
                for f in self.disable:
                    cmd += ["--disable", f]
                if image:
                    cmd += ["--image", image]
                cmd.append("-")
                home = codex_home()
                try:
                    stdout, stderr, rc = _run(cmd, user, timeout, cancel, Path(td), {**os.environ, "CODEX_HOME": str(home)})
                finally:
                    codex_done(home)
                text, err = "", None
                for line in stdout.splitlines():
                    if not line.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if ev.get("type") == "item.completed" and (ev.get("item") or {}).get("type") == "agent_message":
                        text = ev["item"].get("text") or text
                    elif ev.get("type") == "turn.completed" and isinstance(ev.get("usage"), dict):
                        u = ev["usage"]
                        _usage.value = {"input": u.get("input_tokens"), "cached": u.get("cached_input_tokens"),
                                        "output": u.get("output_tokens")}
                    elif ev.get("type") == "turn.failed":
                        err = (ev.get("error") or {}).get("message", "failed")
                    elif ev.get("type") == "error" and not str(ev.get("message", "")).startswith("Reconnecting"):
                        err = err or ev.get("message")
                if not text and outf.is_file():
                    text = outf.read_text().strip()
                blob = f"{stderr}\n{err or ''}"
                if "unknown feature" in blob.lower():
                    # A newer Codex dropped an optional feature name: retry without the optional ones.
                    if self.disable != sorted(CODEX_MUST_DISABLE):
                        self.disable = sorted(CODEX_MUST_DISABLE)
                        continue
                if text:
                    return text
                raise LLMError(_friendly(err or stderr.strip()[-300:] or f"codex exited {rc}"))
        raise LLMError("codex failed")


class Claude:
    name = "claude"

    def __init__(self, cfg: dict):
        self.bin = cfg.get("claude_bin") or shutil.which("claude") or str(Path.home() / ".local/bin/claude")
        self.model = cfg.get("model") or "sonnet"
        self.effort = cfg.get("effort")

    def label(self) -> str:
        return f"Claude {self.model}"

    def ask(self, system: str, user: str, image: str | None = None, cancel=None, timeout: float = 90,
            effort: str | None = None) -> str:
        wd = _workdir()
        with tempfile.TemporaryDirectory(dir=wd) as td:
            sysf = Path(td) / "system.md"
            sysf.write_text(system)
            tools = ["--tools", ""]
            if image:
                # Claude reads images with its Read tool; allow only that, only for this file.
                img = Path(td) / Path(image).name
                shutil.copy(image, img)
                user = f"The screenshot is at {img}. Read it.\n\n" + user
                tools = ["--tools", "Read", "--allowedTools", f"Read({img})"]
            cmd = [self.bin, "-p", "--output-format", "json", "--system-prompt-file", str(sysf),
                   "--no-session-persistence", *tools, "--strict-mcp-config", "--setting-sources", "",
                   "--disable-slash-commands", "--model", self.model]
            if effort or self.effort:
                cmd += ["--effort", effort or self.effort]
            stdout, stderr, rc = _run(cmd, user, timeout, cancel, Path(td))
            try:
                d = json.loads(stdout)
            except ValueError:
                raise LLMError(_friendly(stderr.strip()[-300:] or stdout.strip()[-300:] or f"claude exited {rc}"))
            if d.get("is_error"):
                raise LLMError(_friendly(str(d.get("result") or d.get("subtype"))))
            u = d.get("usage") or {}
            if u:
                fresh = (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                cached = u.get("cache_read_input_tokens") or 0
                _usage.value = {"input": fresh + cached, "cached": cached, "output": u.get("output_tokens")}
            return (d.get("result") or "").strip()


class Antigravity:
    """Google Antigravity's CLI (`agy -p`). It has no system-prompt flag, so the brief goes at the top
    of the prompt. Runs sandboxed in an empty temp directory; images are copied in for it to read."""
    name = "agy"

    def __init__(self, cfg: dict):
        self.bin = cfg.get("agy_bin") or shutil.which("agy") or str(Path.home() / ".local/bin/agy")
        self.model = cfg.get("model") or "gemini-3.8-flash-low"

    def label(self) -> str:
        return f"Antigravity {self.model}"

    def ask(self, system: str, user: str, image: str | None = None, cancel=None, timeout: float = 90,
            effort: str | None = None) -> str:
        wd = _workdir()
        with tempfile.TemporaryDirectory(dir=wd) as td:
            prompt = f"<instructions>\n{system}\n</instructions>\n\n"
            if image:
                img = Path(td) / ("screenshot" + Path(image).suffix)
                shutil.copy(image, img)
                prompt += f"The screenshot is the file {img.name} in the current directory. Look at it.\n\n"
            prompt += user
            cmd = [self.bin, f"--print={prompt}", "--output-format", "json", "--sandbox", "--disable-slash-commands",
                   "--model", self.model, "--print-timeout", f"{int(timeout)}s"]
            stdout, stderr, rc = _run(cmd, "", timeout + 5, cancel, Path(td))
            try:
                d = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else {}
            except ValueError:
                d = {}
            if d.get("status") == "SUCCESS" and d.get("response"):
                u = d.get("usage") or {}
                if u:
                    _usage.value = {"input": u.get("input_tokens"), "cached": u.get("cache_read_tokens"),
                                    "output": (u.get("output_tokens") or 0) + (u.get("thinking_tokens") or 0)}
                return d["response"].strip()
            raise LLMError(_friendly(d.get("error") or stderr.strip()[-300:] or stdout.strip()[-300:]
                                     or f"agy exited {rc}"))


class DryRun:
    """No AI: returns a fixed answer. For testing the pipeline without using your subscription."""
    name = "none"

    def __init__(self, cfg: dict):
        self.delay = float(cfg.get("dry_delay", 1.0))

    def label(self) -> str:
        return "no AI (dry run)"

    def ask(self, system: str, user: str, image: str | None = None, cancel=None, timeout: float = 90,
            effort: str | None = None) -> str:
        t0 = time.time()
        while time.time() - t0 < self.delay:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            time.sleep(0.05)
        dump = os.environ.get("HEARTHAI_DRY_DUMP")   # debugging: append each prompt to this file
        if dump:
            with open(dump, "a", encoding="utf-8") as f:
                f.write(f"===== {time.strftime('%H:%M:%S')}\n--- SYSTEM\n{system}\n--- USER\n{user}\n\n")
        first = user.strip().splitlines()[0][:120] if user.strip() else ""
        return f"DO: (dry run, no AI) {first}\nWHY: prompt was {len(user)} characters.\nWATCH: -\nNEXT: -"


def _friendly(msg: str) -> str:
    m = str(msg or "")
    low = m.lower()
    if any(k in low for k in ("401", "unauthorized", "not logged in", "please log in", "login")):
        return "Not signed in. Run `codex login`, `claude` or `agy` in a terminal and sign in."
    if any(k in low for k in ("usage limit", "rate limit", "429", "quota")):
        return "Subscription usage limit reached; try again later or switch provider."
    return m[:300]


def make(cfg: dict):
    prov = (cfg.get("provider") or "codex").lower()
    sub = cfg.get(prov, {}) if isinstance(cfg.get(prov), dict) else {}
    return {"codex": Codex, "claude": Claude, "agy": Antigravity, "none": DryRun}.get(prov, Codex)({**cfg, **sub})
