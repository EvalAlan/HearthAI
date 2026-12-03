"""Your collection: read from the running game (memreader), kept in the database between runs, and
compared with the previous read to show what you just got (pack openings, rewards, crafting).

Dust comes from the "Caching currency state" block of Net.log: only those few lines are read; the rest
of Net.log (which holds login tokens) is skipped."""
from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path

from . import memreader
from .cards import CardDB

log = logging.getLogger("hearthai.collection")

CRAFT = {"COMMON": 40, "RARE": 100, "EPIC": 400, "LEGENDARY": 1600}
DISENCHANT = {"COMMON": 5, "RARE": 20, "EPIC": 100, "LEGENDARY": 400}
GOLDEN_DISENCHANT = {"COMMON": 50, "RARE": 100, "EPIC": 400, "LEGENDARY": 1600}

DUST_RE = re.compile(r"^\s*ArcaneDustBalance:\s*(\d+)")


def read_dust(log_dir: Path | None) -> int | None:
    """The newest ArcaneDustBalance in Net.log; reads only lines inside the currency block."""
    if log_dir is None:
        return None
    p = Path(log_dir) / "Net.log"
    if not p.is_file():
        return None
    dust, inside = None, False
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "Caching currency state" in line:
                    inside = True
                    continue
                if inside:
                    m = DUST_RE.match(line)
                    if m:
                        dust = int(m.group(1))
                    if line.startswith("}") or line[:2] in ("D ", "I ", "W ", "E "):
                        inside = False
    except OSError:
        return None
    return dust


def copies(entry: dict | None) -> int:
    return sum((entry or {}).values())


class Collection:
    def __init__(self, store, db: CardDB, log_dir_fn=None, on_change=None):
        self.store = store
        self.db = db
        self.log_dir_fn = log_dir_fn or (lambda: None)
        self.on_change = on_change or (lambda info: None)
        saved = store.get("collection") or {}
        self.cards: dict[int, dict] = {int(k): v for k, v in (saved.get("cards") or {}).items()}
        self.read_at: float | None = saved.get("at")
        self.error: str | None = None
        self.dust: int | None = store.get("dust")
        self.lock = threading.Lock()

    # ---- reading --------------------------------------------------------------------------------
    def refresh(self) -> dict:
        """Read the collection now. Returns {"ok", "new": [...], "error"}."""
        d = read_dust(self.log_dir_fn())
        if d is not None and d != self.dust:
            self.dust = d
            self.store.put("dust", d)
        try:
            got = memreader.read_collection()["cards"]
        except memreader.ReadError as e:
            self.error = str(e)
            return {"ok": False, "error": self.error}
        with self.lock:
            old = self.cards
            new = self._diff(old, got) if old else []
            self.cards = got
            self.read_at = time.time()
            self.error = None
            self.store.put("collection", {"at": self.read_at, "cards": {str(k): v for k, v in got.items()}})
        if new:
            pulls = self.store.get("pulls") or []
            pulls = ([{"at": self.read_at, "cards": new}] + pulls)[:200]
            self.store.put("pulls", pulls)
            self.on_change({"new": new})
        return {"ok": True, "new": new, "unique": len(got)}

    def _diff(self, old: dict, new: dict) -> list[dict]:
        out = []
        for dbf, v in new.items():
            o = old.get(dbf, {})
            for kind, n in v.items():
                gained = n - o.get(kind, 0)
                if gained > 0:
                    c = self.db.dbf(dbf)
                    out.append({"dbf": dbf, "card_id": c.get("id"), "name": c.get("name", str(dbf)),
                                "rarity": c.get("rarity", ""), "set": c.get("set", ""), "kind": kind, "count": gained,
                                "was_new": copies(o) == 0})
        rank = {"LEGENDARY": 0, "EPIC": 1, "RARE": 2, "COMMON": 3}
        out.sort(key=lambda x: (rank.get(x["rarity"], 9), x["name"]))
        return out

    def poll(self, stop: threading.Event, every: float = 300) -> None:
        """Re-read every few minutes while Hearthstone runs (and soon after it starts)."""
        while not stop.is_set():
            try:
                if memreader.find_pid():
                    self.refresh()
            except Exception:
                log.exception("collection read failed")
            stop.wait(every() if callable(every) else every)

    # ---- lookups --------------------------------------------------------------------------------
    def owned(self, dbf: int) -> int:
        """Copies you can put in a deck (any finish: normal, golden, signature, diamond)."""
        return copies(self.cards.get(int(dbf)))

    def owned_by_name(self, name: str) -> int:
        """Copies across every printing with this name (Core and original printings are separate cards
        in the game; this is for display only)."""
        n = 0
        for c in self.db.by_name.get(name.lower(), []):
            if c.get("collectible"):
                n += self.owned(int(c["dbfId"]))
        return n

    def view(self, standard_sets: list[str]) -> dict:
        """Completion by set (newest first), dust value and recent pulls."""
        sets: dict[str, dict] = {}
        for c in self.db.by_dbf.values():
            if not c.get("collectible") or c.get("set") in ("HERO_SKINS", "CORE_HIDDEN", None) or c.get("type") == "HERO" and c.get("set") == "CORE_HIDDEN":
                continue
            r = c.get("rarity", "")
            s = sets.setdefault(c["set"], {"set": c["set"], "cards": 0, "owned": 0, "copies": 0, "max": 0,
                                           "newest": 0, "missing_dust": 0, "standard": c["set"] in standard_sets})
            cap = 1 if r == "LEGENDARY" else 2
            have = min(cap, self.owned(int(c["dbfId"])))
            s["cards"] += 1
            s["max"] += cap
            s["copies"] += have
            s["owned"] += 1 if have else 0
            s["newest"] = max(s["newest"], int(c["dbfId"]))
            if c["set"] not in ("CORE", "VANILLA", "LEGACY", "EVENT") and r in CRAFT:
                s["missing_dust"] += (cap - have) * CRAFT[r]
        out = sorted(sets.values(), key=lambda s: -s["newest"])
        extra_dust = 0
        for dbf, v in self.cards.items():
            c = self.db.dbf(dbf)
            r = c.get("rarity", "")
            cap = 1 if r == "LEGENDARY" else 2
            n = copies(v)
            if n > cap and r in DISENCHANT and c.get("set") not in ("CORE", "LEGACY"):
                extra_dust += (n - cap) * DISENCHANT[r]
        return {"sets": out, "unique": len(self.cards), "copies": sum(copies(v) for v in self.cards.values()),
                "read_at": self.read_at, "error": self.error, "dust": self.dust, "extra_dust": extra_dust,
                "pulls": (self.store.get("pulls") or [])[:30]}
