"""Gold & rewards: your wallet, packs, reward tracks and quests (from account.read_account), what's left to
earn, which quests your decks can do, and what to spend gold on (which packs help the meta decks you can
almost build)."""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter

from . import account
from .collection import CRAFT
from .library import set_name
from .snapshot import CLASS_NAMES

log = logging.getLogger("hearthai.economy")

PACK_GOLD = 100
ARENA_GOLD = 150
CLASS_WORDS = {"Death Knight": "DEATHKNIGHT", "Demon Hunter": "DEMONHUNTER", "Druid": "DRUID", "Hunter": "HUNTER",
               "Mage": "MAGE", "Paladin": "PALADIN", "Priest": "PRIEST", "Rogue": "ROGUE", "Shaman": "SHAMAN",
               "Warlock": "WARLOCK", "Warrior": "WARRIOR"}
# Average dust value of a pack's contents (commonly quoted community figure, with duplicate protection)
PACK_DUST_VALUE = 100


class Economy:
    def __init__(self, store, lib, meta, on_change=None):
        self.store = store
        self.lib = lib
        self.meta = meta
        self.on_change = on_change or (lambda: None)
        self.data: dict = store.get("account") or {}
        self.error: str | None = None
        self.lock = threading.Lock()

    def refresh(self) -> dict:
        try:
            d = account.read_account()
        except Exception as e:  # ReadError, or the game mid-load
            self.error = str(e)
            return {"ok": False, "error": self.error}
        with self.lock:
            old = self.data
            self.data = d
            self.error = None
            self.store.put("account", d)
            hist = self.store.get("wallet_history") or []
            cur = d.get("currencies") or {}
            point = {"t": d["at"], "gold": cur.get("gold"), "dust": cur.get("dust"),
                     "level": next((t.get("level") for t in d.get("tracks", []) if t["type"] == 1), None)}
            if not hist or any(hist[-1].get(k) != point[k] for k in ("gold", "dust", "level")):
                hist = (hist + [point])[-500:]
                self.store.put("wallet_history", hist)
        if old.get("currencies") != d.get("currencies") or old.get("quests") != d.get("quests"):
            self.on_change()
        return {"ok": True}

    def poll(self, stop: threading.Event, every: float = 300, is_running=None) -> None:
        while not stop.is_set():
            try:
                if is_running is None or is_running():
                    self.refresh()
            except Exception:
                log.exception("account read failed")
            stop.wait(every() if callable(every) else every)

    # ---- advice ---------------------------------------------------------------------------------
    @staticmethod
    def quest_classes(desc: str) -> list[str]:
        out = []
        for word, code in sorted(CLASS_WORDS.items(), key=lambda x: -len(x[0])):  # "Demon Hunter" before "Hunter"
            if re.search(rf"\b{word}\b", desc):
                out.append(code)
                desc = re.sub(rf"\b{word}\b", "", desc)
        return out

    def quest_tips(self, quests: list[dict], decks: list[dict]) -> list[dict]:
        """For each quest: which of your decks (built or buildable with no dust) count for it, or a tip."""
        ready = {}  # class -> deck names you can play now
        for d in decks:
            ready.setdefault(d["cls"], []).append(d["name"])
        out = []
        for q in quests:
            desc = q.get("description", "")
            tip = ""
            classes = self.quest_classes(desc)
            if classes:
                have = [f"{n} ({CLASS_NAMES.get(c, c)})" for c in classes for n in ready.get(c, [])[:2]]
                tip = ("Decks you can play for it: " + ", ".join(have[:3])) if have else \
                    f"No ready deck for {', '.join(CLASS_NAMES.get(c, c) for c in classes)}: build one in the Deck builder, use a free Core deck, or reroll it"
            elif re.search(r"Tavern Brawl|Arena|Battlegrounds", desc):
                tip = "Tavern Brawl is free and quick (it counts); Battlegrounds is free too but games are longer"
            elif re.search(r"Ranked", desc):
                tip = "Any ranked game counts"
            if q.get("track") == 2:
                q = {**q, "pool": f"Battlegrounds {q.get('pool', '').lower()}".strip()}
                tip = tip or "Battlegrounds only"
            elif not q.get("pool"):
                q = {**q, "pool": "Other"}
            out.append({**q, "tip": tip, "classes": classes})
        return out

    def pack_advice(self, n_decks: int = 8) -> list[dict]:
        """Which expansion's packs most help the meta decks that suit you: dust you're missing, by set, across
        the best-for-you meta decks you don't already own."""
        try:
            view = self.meta.view("Standard")
        except Exception:
            return []
        targets = [g["best"] for g in view.get("archetypes", []) if g["best"]["dust"] > 0][:n_decks]
        by_set: Counter = Counter()
        decks_for: dict[str, set] = {}
        names = {g["best"]["id"]: g["archetype"] for g in view.get("archetypes", [])}
        for t in targets:
            for m in t["missing"]:
                c = self.lib.db.collectible(m["name"])
                st = c.get("set") or "?"
                if st in ("CORE", "EVENT"):
                    continue
                by_set[st] += m["dust"]
                decks_for.setdefault(st, set()).add(names.get(t["id"], ""))
        out = [{"set": s, "name": set_name(s), "missing_dust": d, "decks": sorted(decks_for[s])} for s, d in by_set.most_common()]
        return out[:6]

    def view(self, decks_ready: list[dict]) -> dict:
        d = self.data or {}
        cur = d.get("currencies") or {}
        main = next((t for t in d.get("tracks", []) if t["type"] == 1), None)
        quests = self.quest_tips(d.get("quests") or [], decks_ready)
        xp_left = sum(q["xp"] for q in quests if q.get("track") == 1 and q["status"] in ("new", "active"))
        pools = {p["type"]: p for p in d.get("pools", []) if p.get("type")}
        gold = cur.get("gold") or 0
        return {"read_at": d.get("at"), "error": self.error, "gold": gold, "dust": cur.get("dust"),
                "bg_tokens": cur.get("bg_tokens"), "packs": [p for p in d.get("packs", []) if p["count"] > 0],
                "packs_opened": sum(p.get("ever", 0) for p in d.get("packs", [])), "tracks": [t for t in d.get("tracks", []) if t.get("active")],
                "main_track": main, "quests": quests, "quest_xp_left": xp_left,
                "next_daily_in": (pools.get("Daily") or {}).get("next_in"), "rerolls": (pools.get("Daily") or {}).get("rerolls"),
                "next_weekly_in": (pools.get("Weekly") or {}).get("next_in"),
                "packs_affordable": gold // PACK_GOLD, "pack_advice": self.pack_advice(),
                "history": (self.store.get("wallet_history") or [])[-120:]}

    def plan_prompt(self, v: dict, collection_note: str) -> str:
        lines = [f"Gold: {v['gold']}, dust: {v['dust']}, unopened packs: "
                 + (", ".join(f"{p['count']} {p['name']}" for p in v["packs"]) or "none")]
        t = v.get("main_track")
        if t:
            lines.append(f"Rewards track '{t.get('name')}': level {t.get('level')}, {t.get('xp')}/{t.get('xp_needed')} XP, "
                         f"{'paid' if t.get('paid') else 'free'} track")
        lines.append("Quests: " + "; ".join(f"[{q['pool']}] {q['description']} {q['progress']}/{q['quota']} ({q['xp']} XP)"
                                            + (f" tip: {q['tip']}" if q.get("tip") else "") for q in v["quests"]))
        if v.get("pack_advice"):
            lines.append("Missing dust by set across the meta decks that suit this player: "
                         + "; ".join(f"{p['name']}: {p['missing_dust']} dust ({', '.join(p['decks'][:3])})" for p in v["pack_advice"]))
        lines.append(collection_note)
        lines.append(f"Prices: a pack costs {PACK_GOLD} gold, an Arena run {ARENA_GOLD} gold.")
        return "\n".join(lines)


PLAN_SYSTEM = """You are a Hearthstone economy coach for a free-to-play player who is still learning. From the
wallet, quests, reward track and collection, give a short plan. Answer in these lines:
DO: the single most valuable thing to do next (e.g. which quest to play now and with which deck)
WHY: why, one or two sentences
QUESTS: the order to do the open quests, which to reroll, which deck to use for each (" | " separated)
GOLD: what to spend gold on and when (which set's packs, or saving), with numbers
NEXT: the medium-term plan (the deck to aim for and the crafts, in dust)
WATCH: one trap to avoid (e.g. disenchanting cards you'll need, buying packs from rotating sets)"""
