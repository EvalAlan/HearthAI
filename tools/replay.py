"""Replay a real Power.log through HearthAI's trigger logic, using the log's own timestamps to decide when the
log went quiet (as the live watcher does), and report every AI question it would ask (no AI is called).

    python3 tools/replay.py tests/fixtures/real_ranked_shaman2.log [--prompts] [--deck CODE]
"""
from __future__ import annotations

import argparse
import copy
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hearthai.app import App, DEFAULTS  # noqa: E402
from hearthai.store import Store  # noqa: E402

TS = re.compile(r"^[DIWE] (\d\d):(\d\d):(\d\d\.\d+)")


def secs(line: str) -> float | None:
    m = TS.match(line)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None


def replay(path: Path, deck: str | None = None, settle: float = 0.35) -> tuple[App, list]:
    tmp = Path(tempfile.mkdtemp())
    cfg = copy.deepcopy(DEFAULTS)
    cfg["provider"] = "none"
    cfg["knowledge_dir"] = str(tmp / "k")
    app = App(cfg, log_dir=tmp, store=Store(tmp / "r.db"))
    if deck:
        app.queued_deck = {"name": "replay deck", "code": deck}
    app.catching_up = False
    jobs = []
    app.submit = lambda job: jobs.append(job)
    app.hub.publish = lambda *a, **k: None
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for i, line in enumerate(lines):
        app.power.feed(line)
        t, nt = secs(line), secs(lines[i + 1]) if i + 1 < len(lines) else None
        if t is not None and (nt is None or nt - t >= settle or nt < t):
            app.refresh(advise=True)
    return app, jobs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("--prompts", action="store_true")
    ap.add_argument("--deck")
    a = ap.parse_args()
    app, jobs = replay(Path(a.log), a.deck)
    chars = 0
    for j in jobs:
        chars += len(j.prompt)
        print(f"{j.label:40s} {len(j.prompt):6d} chars")
        if a.prompts:
            print(j.prompt, "\n" + "-" * 80)
    local = [h for h in app.history if h.get("provider") == "rules (no AI call)"]
    print(f"\n{len(jobs)} AI questions, {chars} prompt chars (~{chars // 4} tokens) ; {len(local)} answered without AI")


if __name__ == "__main__":
    main()
