"""Ask the AI the questions HearthAI would have asked at chosen points of a real game (with the current prompts),
check the answers against the game state, and print them next to what was actually played.

    python3 tools/evaluate.py tests/fixtures/real_ranked_shaman2.log "Turn 4" "Turn 10" [--provider codex]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hearthai import analysis, llm, prompts  # noqa: E402
from hearthai.app import load_config  # noqa: E402
from hearthai.store import Store  # noqa: E402
from replay import replay  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("labels", nargs="*")
    ap.add_argument("--provider", default=None)
    a = ap.parse_args()
    real = Store()
    dq = real.get("queued_deck") or {}
    app, jobs = replay(Path(a.log), dq.get("code"))
    cfg = load_config()
    if a.provider:
        cfg["provider"] = a.provider
    prov = llm.make(cfg)
    # Use the real deck brief and playbook (the replay runs on an empty scratch database).
    b = real.get(f"deckbrief:{dq.get('code')}")
    for j in jobs:
        if a.labels and not any(j.label.startswith(x) for x in a.labels):
            continue
        prompt = j.prompt
        if b and "GAME PLAN" not in prompt:
            prompt = "YOUR DECK'S GAME PLAN (researched):\n" + b["text"] + "\n" + prompt
        t0 = time.time()
        text = prov.ask(j.system, prompt, timeout=120)
        ans = prompts.parse_answer(text)
        issues = analysis.check_plan(j.context.get("snap") or {}, ans.get("steps") or [], ans.get("do", ""))
        u = llm.last_usage() or {}
        print(f"===== {j.label}  ({time.time() - t0:.1f}s, {u.get('input')} in / {u.get('output')} out, prompt {len(prompt)} chars)")
        print(text)
        if issues:
            print("CHECK:", "; ".join(issues))


if __name__ == "__main__":
    main()
