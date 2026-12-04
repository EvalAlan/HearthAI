"""Self-learning: HearthAI keeps the lesson from every game review, and every few reviews asks the AI to condense
them, with your advice-tracking, concession and record numbers, into a short personal playbook. The playbook goes
into every later prompt (only the lines that apply), so the advice adapts to how you play and what beats you.

Stored locally: kv `lessons` (one per reviewed game) and `playbook_doc` (the current playbook). History shows it,
with Update now and Start over (the lessons are kept)."""
from __future__ import annotations

import logging
import re
import time

log = logging.getLogger("hearthai.learning")
MAX_LESSONS = 300
EVERY = 5               # new lessons between playbook updates
PLAYBOOK_CHARS = 1600
SECTIONS = ("PLAY", "MATCHUPS", "DECKS")

SYSTEM = """You are an expert Hearthstone coach keeping a short personal playbook for one player.
You get the current playbook, the lessons from their recent game reviews, and numbers on how they play.
Rewrite the playbook: keep what still holds, merge duplicates, drop what one game doesn't support, add what the
new lessons show more than once. Each lesson starts with what decided the game: DRAWS and OPPONENT are not the
player's mistakes, so don't turn them into play rules (they can inform mulligan or matchup notes). Build PLAY
rules from MISPLAY lessons and from the "mistakes" any lesson lists (wins included): those are the player's
own habits. Be concrete and about THIS player (their habits, their decks, the decks that beat
them), not generic Hearthstone advice. Name cards and decks exactly.
Answer with exactly these sections, each with at most 5 short bullet lines starting with "- ":
PLAY:
MATCHUPS:
DECKS:
Then one line starting "CHANGED:" saying in a few words what you changed. No other text."""


class Learning:
    def __init__(self, app):
        self.app = app
        self._migrate()

    def _migrate(self) -> None:
        """Older versions kept the lessons as a list under kv `playbook`."""
        old = self.app.store.get("playbook")
        if isinstance(old, list):
            if not self.lessons():
                ls = []
                for b in reversed(old):
                    g = self.app.store.game(b.get("game") or "") or {}
                    ls.append({"ts": b.get("at") or time.time(), "game": b.get("game"), "verdict": b.get("verdict"),
                               "lesson": b.get("lesson"), "won": g.get("result") == "WON",
                               "cls": b.get("class"), "vs": g.get("opp_archetype") or b.get("vs"), "deck": g.get("deck_name")})
                self.app.store.put("lessons", ls[-MAX_LESSONS:])
            self.app.store.put("playbook", None)

    # ---- collecting -------------------------------------------------------------------------------
    def lessons(self) -> list[dict]:
        return self.app.store.get("lessons") or []

    def add_review(self, key: str, answer: dict) -> None:
        lesson = (answer.get("lesson") or "").strip()
        if not lesson:
            return
        result = (answer.get("result") or "").strip()
        g = self.app.store.game(key) or {}
        ls = [x for x in self.lessons() if x.get("game") != key]
        ls.append({"ts": time.time(), "game": key, "verdict": result.split()[0].strip(".:,").upper() if result else "",
                   "lesson": lesson, "mistakes": (answer.get("mistakes") or "").strip(), "won": g.get("result") == "WON",
                   "cls": g.get("my_class"), "vs": g.get("opp_archetype") or g.get("opp_class"), "deck": g.get("deck_name"),
                   "turns": g.get("turns")})
        self.app.store.put("lessons", ls[-MAX_LESSONS:])
        self.app.hub.publish("history", {"playbook": True})
        self.maybe_update()

    # ---- the playbook -----------------------------------------------------------------------------
    def playbook(self) -> dict:
        return self.app.store.get("playbook_doc") or {}

    def prompt_text(self, kind: str, prompt: str = "") -> str:
        """The playbook lines that apply, for a prompt. kind: game (PLAY + lines naming this game's cards/decks),
        deck (DECKS + MATCHUPS), review (nothing: reviews judge each game on its own)."""
        pb = self.playbook()
        text = pb.get("text") or ""
        if kind == "review":
            return ""
        if not text:
            # Before the first playbook: the newest misplay lessons as they are.
            ls = [x for x in self.lessons() if x.get("verdict") == "MISPLAY" or has_mistake(x)][-6:][::-1]
            return ("PLAYBOOK (lessons from this player's own reviewed games):\n" + "\n".join(f"- {x['lesson']}" for x in ls)) if ls and kind == "game" else ""
        text = relevant(text, kind, prompt)
        if not text:
            return ""
        return ("THIS PLAYER'S PLAYBOOK (learned from their own games; apply it when it fits the spot, never over the "
                "legal options or the board):\n" + text[:PLAYBOOK_CHARS])

    def pending(self) -> int:
        through = self.playbook().get("through") or 0
        return sum(1 for x in self.lessons() if x["ts"] > through)

    def busy(self) -> bool:
        return (self.app.reports.get("playbook") or {}).get("status") in ("queued", "thinking")

    def maybe_update(self, force: bool = False) -> bool:
        n = self.pending()
        if not n or (n < EVERY and not force) or self.busy():
            return False
        through = max(x["ts"] for x in self.lessons())
        self.app.submit_side("playbook", "Updating your playbook from recent games", self.update_prompt(), SYSTEM,
                             {"playbook": {"through": through}})
        return True

    def update_prompt(self) -> str:
        app = self.app
        pb = self.playbook()
        new = [x for x in self.lessons() if x["ts"] > (pb.get("through") or 0)][-40:]
        L = ["CURRENT PLAYBOOK:", pb.get("text") or "(empty: this is the first one)", "", "NEW LESSONS (oldest first):"]
        for x in new:
            head = (f"[{x.get('verdict') or '?'}, {'won' if x.get('won') else 'lost'}, {x.get('cls') or '?'}"
                    f"{' (' + x['deck'] + ')' if x.get('deck') else ''}{' vs ' + x['vs'] if x.get('vs') else ''}]")
            L.append(f"- {head} {x.get('lesson') or ''}" + (f" | mistakes: {x['mistakes']}" if x.get("mistakes") else ""))
        try:
            from . import history
            v = history.view(app.store.games(2000), [])
            a = v["advice"]
            if a["games"]:
                L += ["", f"ADVICE FOLLOWED: {a['follow_rate']}% over {a['games']} games; record when mostly following "
                      f"{a['followed']['won']}-{a['followed']['lost']}, otherwise {a['ignored']['won']}-{a['ignored']['lost']}."]
            c = v.get("concessions") or {}
            if c.get("count"):
                L.append(f"CONCESSIONS: {c['count']} of {c['of']} games" + (
                    " (" + ", ".join(f"{k} {n}" for k, n in (c.get("by") or {}).items() if n) + ")" if c.get("by") else "") + ".")
            if v["insights"]:
                L.append("RECORD NOTES: " + " | ".join(v["insights"][:6]))
            if v["by_archetype"]:
                L.append("RECORD VS DECKS: " + ", ".join(f"{r['name']} {r['won']}-{r['lost']}" for r in v["by_archetype"][:10]))
            if v["by_deck"]:
                L.append("RECORD BY DECK: " + ", ".join(f"{r['name']} {r['won']}-{r['lost']}" for r in v["by_deck"][:6]))
        except Exception:
            log.exception("playbook context failed")
        return "\n".join(L)

    def finish(self, rep: dict, through: float) -> None:
        """Side job done: keep the new playbook if it parsed."""
        text = rep.get("raw") or ""
        body = re.split(r"^\s*CHANGED:", text, flags=re.M | re.I)
        changed = body[1].strip() if len(body) > 1 else ""
        body = body[0].strip()
        if not re.search(r"^\s*PLAY:", body, re.M | re.I):
            log.warning("playbook update didn't parse; kept the old one")
            rep["status"], rep["error"] = "error", "The answer didn't have the PLAY/MATCHUPS/DECKS sections; kept the old playbook."
            return
        old = self.playbook()
        self.app.store.put("playbook_doc", {"text": body[:PLAYBOOK_CHARS * 2], "changed": changed, "at": time.time(),
                                            "through": through, "version": (old.get("version") or 0) + 1,
                                            "lessons": len(self.lessons())})
        self.app.hub.publish("history", {"playbook": True})
        log.info("playbook updated (v%s): %s", (old.get("version") or 0) + 1, changed)

    def reset(self) -> None:
        self.app.store.put("playbook_doc", {"text": "", "at": time.time(), "through": 0, "version": 0})

    def view(self) -> dict:
        pb = self.playbook()
        ls = self.lessons()
        return {"sections": sections(pb.get("text") or ""), "changed": pb.get("changed"), "at": pb.get("at"),
                "version": pb.get("version") or 0, "lessons": len(ls), "pending": self.pending(), "every": EVERY,
                "recent": [{k: x.get(k) for k in ("verdict", "won", "cls", "vs", "deck", "lesson", "ts", "game")} for x in ls[-8:]][::-1],
                "verdicts": {k: sum(1 for x in ls if x.get("verdict") == k) for k in ("MISPLAY", "DRAWS", "OPPONENT")},
                "with_mistakes": sum(1 for x in ls if has_mistake(x)),
                "status": (self.app.reports.get("playbook") or {}).get("status"),
                "error": (self.app.reports.get("playbook") or {}).get("error")}


def has_mistake(lesson: dict) -> bool:
    """The review named a concrete mistake (not "none", "none confirmed", "none clearly supported"...)."""
    m = (lesson.get("mistakes") or "").strip().lower()
    return bool(m) and not m.startswith(("none", "no ", "n/a", "-"))


def sections(text: str) -> dict[str, list[str]]:
    out, cur = {}, None
    for line in (text or "").splitlines():
        m = re.match(r"\s*(PLAY|MATCHUPS|DECKS):\s*(.*)$", line, re.I)
        if m:
            cur = m.group(1).upper()
            out[cur] = [m.group(2)] if m.group(2).strip() else []
        elif cur and line.strip().startswith(("-", "•", "*")):
            out[cur].append(line.strip().lstrip("-•* ").strip())
    return out


_STOP = {"Against", "Before", "After", "Keep", "When", "With", "Without", "Then", "Into", "Your", "Their", "This",
         "That", "Only", "Play", "Save", "Take", "Kill", "Stop", "Make", "Leave", "Check", "Count", "Hold", "Trade",
         "Mulligan", "Going", "First", "Second", "Minion", "Minions", "Spell", "Spells", "Weapon", "Hero", "Power",
         "Taunt", "Rush", "Charge", "Divine", "Shield", "Battlecry", "Deathrattle", "Discover", "Coin", "Face", "Turn"}
_SECTION = re.compile(r"^([A-Z]{3,}):\s*$")


def _names(line: str) -> set[str]:
    """Capitalized words in a lesson that aren't just a sentence's first word: card, deck and archetype names."""
    out = set()
    for sent in re.split(r"(?<=[.;:!?])\s+|^-\s*", line):
        words = re.findall(r"[A-Z][\w'’-]{3,}", sent)
        first = re.match(r"\s*([A-Z][\w'’-]*)", sent)
        for w in words:
            if (first and w == first.group(1)) or w in _STOP:
                continue
            w = w.replace("’", "'")
            out.add(w[:-2] if w.endswith("'s") else w)
    return out


def relevant(text: str, kind: str, prompt: str) -> str:
    """Only the playbook lines that apply: the whole PLAY section for a game (DECKS and MATCHUPS for a deck build or
    review), plus any other line naming something in this prompt. Drops CHANGED."""
    want = {"game": {"PLAY"}, "deck": {"DECKS", "MATCHUPS"}}.get(kind)
    if want is None:
        return text
    body = prompt.replace("’", "'")
    out, sec, kept = [], None, []
    for line in text.splitlines():
        if line.strip().startswith("CHANGED:"):
            break
        m = _SECTION.match(line.strip())
        if m:
            if kept:
                out += [f"{sec}:"] + kept
            sec, kept = m.group(1), []
            continue
        if not line.strip() or sec is None:
            continue
        keep = []
        for sent in re.split(r"(?<=[.;!?])\s+", line.strip().lstrip("-• ").strip()):
            names = _names(sent)
            hits = sum(1 for n in names if n in body)
            if sec in want and (not names or hits or kind == "deck"):
                keep.append(sent)
            elif names and hits >= min(2, len(names)):
                keep.append(sent)
        if keep:
            kept.append("- " + " ".join(keep))
    if kept:
        out += [f"{sec}:"] + kept
    return "\n".join(out)
