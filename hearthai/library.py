"""Every collectible card, searchable, plus deck rules: what a deck may contain, what's missing from your
collection and what it costs in dust."""
from __future__ import annotations

import json
import time
from collections import Counter

from . import deckcode
from .cards import CardDB, clean_text
from .collection import CRAFT, Collection
from .snapshot import CLASS_NAMES

# Standard as of December 2026 (2025 and 2026 expansions, Core and the event set). Override with
# "standard_sets" in the config after a rotation.
STANDARD_SETS = ["CORE", "EVENT", "EMERALD_DREAM", "THE_LOST_CITY", "TIME_TRAVEL", "CATACLYSM",
                 "ESCAPEFROM_VIOLET_HOLD", "BE"]

SET_NAMES = {
    "CORE": "Core", "EVENT": "Event", "LEGACY": "Legacy", "VANILLA": "Classic", "EXPERT1": "Legacy Expert",
    "BE": "Reign of the Black Empire", "ESCAPEFROM_VIOLET_HOLD": "Escape from Violet Hold", "CATACLYSM": "Cataclysm",
    "TIME_TRAVEL": "Across the Timeways", "THE_LOST_CITY": "The Lost City of Un'Goro", "EMERALD_DREAM": "Into the Emerald Dream",
    "SPACE": "The Great Dark Beyond", "ISLAND_VACATION": "Perils in Paradise", "WHIZBANGS_WORKSHOP": "Whizbang's Workshop",
    "WONDERS": "Caverns of Time", "WILD_WEST": "Showdown in the Badlands", "TITANS": "TITANS",
    "BATTLE_OF_THE_BANDS": "Festival of Legends", "RETURN_OF_THE_LICH_KING": "March of the Lich King",
    "PATH_OF_ARTHAS": "Path of Arthas", "REVENDRETH": "Murder at Castle Nathria", "THE_SUNKEN_CITY": "Voyage to the Sunken City",
    "ALTERAC_VALLEY": "Fractured in Alterac Valley", "STORMWIND": "United in Stormwind", "THE_BARRENS": "Forged in the Barrens",
    "DARKMOON_FAIRE": "Madness at the Darkmoon Faire", "SCHOLOMANCE": "Scholomance Academy", "BLACK_TEMPLE": "Ashes of Outland",
    "DEMON_HUNTER_INITIATE": "Demon Hunter Initiate", "DRAGONS": "Descent of Dragons", "YEAR_OF_THE_DRAGON": "Galakrond's Awakening",
    "ULDUM": "Saviors of Uldum", "DALARAN": "Rise of Shadows", "TROLL": "Rastakhan's Rumble", "BOOMSDAY": "The Boomsday Project",
    "GILNEAS": "The Witchwood", "LOOTAPALOOZA": "Kobolds & Catacombs", "ICECROWN": "Knights of the Frozen Throne",
    "UNGORO": "Journey to Un'Goro", "GANGS": "Mean Streets of Gadgetzan", "KARA": "One Night in Karazhan",
    "OG": "Whispers of the Old Gods", "LOE": "League of Explorers", "TGT": "The Grand Tournament", "BRM": "Blackrock Mountain",
    "GVG": "Goblins vs Gnomes", "NAXX": "Curse of Naxxramas", "HOF": "Hall of Fame",
}

CLASSES = ["DEATHKNIGHT", "DEMONHUNTER", "DRUID", "HUNTER", "MAGE", "PALADIN", "PRIEST", "ROGUE", "SHAMAN",
           "WARLOCK", "WARRIOR"]
# Basic hero dbfIds for deck codes.
HERO_DBF = {"DEATHKNIGHT": 78065, "DEMONHUNTER": 56550, "DRUID": 274, "HUNTER": 31, "MAGE": 637, "PALADIN": 671,
            "PRIEST": 813, "ROGUE": 930, "SHAMAN": 1066, "WARLOCK": 893, "WARRIOR": 7}


def set_name(code: str) -> str:
    return SET_NAMES.get(code, (code or "").replace("_", " ").title())


class Library:
    def __init__(self, db: CardDB, coll: Collection, standard_sets: list[str] | None = None):
        self.db = db
        self.coll = coll
        self.standard = list(standard_sets or STANDARD_SETS)
        self._cards: list[dict] | None = None
        self._built_for = None

    # ---- index ----------------------------------------------------------------------------------
    def cards(self) -> list[dict]:
        key = len(self.db.by_dbf)
        if self._cards is None or self._built_for != key:
            out = []
            for c in self.db.by_dbf.values():
                if not c.get("collectible") or c.get("set") in ("HERO_SKINS", "CORE_HIDDEN", None):
                    continue
                if c.get("type") == "HERO" and not c.get("cost"):
                    continue  # hero portraits, not playable hero cards
                out.append(c)
            out.sort(key=lambda c: (c.get("cost", 0), c.get("name", "")))
            self._cards = out
            self._built_for = key
        return self._cards

    def classes_of(self, c: dict) -> list[str]:
        return c.get("classes") or [c.get("cardClass") or "NEUTRAL"]

    def legal(self, c: dict, fmt: str) -> bool:
        if fmt == "Standard":
            return c.get("set") in self.standard
        return True

    def entry(self, c: dict) -> dict:
        r = c.get("rarity", "")
        finishes = self.coll.cards.get(int(c["dbfId"]), {}) if hasattr(self.coll, "cards") else {}
        return {"dbf": int(c["dbfId"]), "card_id": c["id"], "name": c["name"], "cost": c.get("cost", 0),
                "type": c.get("type", "").title(), "rarity": r.title(), "set": c.get("set"), "set_name": set_name(c.get("set")),
                "class": "/".join(CLASS_NAMES.get(x, x.title()) for x in self.classes_of(c)),
                "classes": self.classes_of(c), "attack": c.get("attack"), "health": c.get("health") or c.get("durability"),
                "text": clean_text(c.get("text")), "owned": self.coll.owned(int(c["dbfId"])),
                "finishes": {k: v for k, v in finishes.items() if v and k != "normal"},
                "max": 1 if r == "LEGENDARY" else 2, "standard": c.get("set") in self.standard,
                "tribe": "/".join(x.title() for x in (c.get("races") or ([c["race"]] if c.get("race") else []))),
                "school": (c.get("spellSchool") or "").title()}

    def search(self, q: dict) -> dict:
        """q: text, cls (class code, includes neutral unless cls_only), fmt (Standard/Wild), cost (0-7, 7 = 7+),
        type, rarity, set, owned (any|yes|no|missing), limit."""
        text = (q.get("q") or "").lower().strip()
        cls = (q.get("cls") or "").upper()
        fmt = q.get("fmt") or "Standard"
        cost = q.get("cost")
        typ = (q.get("type") or "").upper()
        rarity = (q.get("rarity") or "").upper()
        st = q.get("set") or ""
        owned = q.get("owned") or "any"
        limit = int(q.get("limit") or 300)
        sort = q.get("sort") or "cost"
        out = []
        seen_names = set()
        for c in self.cards():
            if not self.legal(c, fmt):
                continue
            classes = self.classes_of(c)
            if cls and cls not in classes and (q.get("cls_only") or "NEUTRAL" not in classes):
                continue
            if cost not in (None, ""):
                cv = int(cost)
                if (cv >= 7 and c.get("cost", 0) < 7) or (cv < 7 and c.get("cost", 0) != cv):
                    continue
            if typ and c.get("type") != typ:
                continue
            if rarity and c.get("rarity") != rarity:
                continue
            if st and c.get("set") != st:
                continue
            n = self.coll.owned(int(c["dbfId"]))
            if owned == "yes" and n == 0 or owned == "no" and n > 0:
                continue
            if owned == "missing" and n >= (1 if c.get("rarity") == "LEGENDARY" else 2):
                continue
            if text:
                hay = " ".join([c.get("name", ""), clean_text(c.get("text")), c.get("race") or "", " ".join(c.get("races") or []),
                                c.get("spellSchool") or "", " ".join(c.get("mechanics") or [])]).lower()
                if not all(w in hay for w in text.split()):
                    continue
            # Wild lists every printing; show each name once, preferring the one you own
            # (unless asked for every printing, as the collection browser does).
            if fmt != "Standard" and q.get("printings") != "all":
                if c["name"] in seen_names:
                    continue
                best = self.best_printing(c["name"], fmt)
                if best and best["dbfId"] != c["dbfId"]:
                    c = best
                seen_names.add(c["name"])
            out.append(self.entry(c))
        if sort == "newest":
            out.sort(key=lambda e: -e["dbf"])
        elif sort == "rarity":
            rank = {"Legendary": 0, "Epic": 1, "Rare": 2, "Common": 3, "Free": 4}
            out.sort(key=lambda e: (rank.get(e["rarity"], 5), e["cost"], e["name"]))
        elif sort == "name":
            out.sort(key=lambda e: e["name"])
        total = len(out)
        out = out[:limit]
        return {"cards": out, "count": len(out), "total": total, "limited": total > limit}

    def best_printing(self, name: str, fmt: str = "Standard") -> dict | None:
        cands = [c for c in self.db.by_name.get(name.lower(), []) if c.get("collectible") and c.get("set") not in ("HERO_SKINS", "CORE_HIDDEN")
                 and self.legal(c, fmt)]
        if not cands:
            return None
        cands.sort(key=lambda c: (-min(self.coll.owned(int(c["dbfId"])), 2), c.get("set") in ("LEGACY", "VANILLA"), -int(c["dbfId"])))
        return cands[0]

    def sets(self) -> list[dict]:
        seen: dict[str, int] = {}
        for c in self.cards():
            seen[c["set"]] = max(seen.get(c["set"], 0), int(c["dbfId"]))
        return [{"set": s, "name": set_name(s), "standard": s in self.standard} for s, _ in sorted(seen.items(), key=lambda x: -x[1])]

    # ---- decks ----------------------------------------------------------------------------------
    def analyze(self, deck: dict) -> dict:
        """deck: {"cls", "fmt", "cards": {dbf: count}, "sideboard": {...}}. Returns curve, issues, dust."""
        cls = (deck.get("cls") or "").upper()
        fmt = deck.get("fmt") or "Standard"
        cards = {int(k): int(v) for k, v in (deck.get("cards") or {}).items() if int(v) > 0}
        issues = []
        size = sum(cards.values())
        target = 40 if any("40 cards" in (self.db.dbf(d).get("text") or "") for d in cards) else 30
        if size != target:
            issues.append(f"{size} cards; a deck needs exactly {target}")
        curve = Counter()
        types = Counter()
        missing = []
        dust = 0
        rows = []
        for dbf, n in cards.items():
            c = self.db.dbf(dbf)
            if not c:
                issues.append(f"unknown card {dbf}")
                continue
            r = c.get("rarity", "")
            cap = 1 if r == "LEGENDARY" else 2
            if n > cap:
                issues.append(f"{c['name']}: {n} copies (max {cap})")
            classes = self.classes_of(c)
            if cls and "NEUTRAL" not in classes and cls not in classes:
                issues.append(f"{c['name']} is a {'/'.join(x.title() for x in classes)} card")
            if not self.legal(c, fmt):
                issues.append(f"{c['name']} isn't {fmt}-legal ({set_name(c.get('set'))})")
            curve[min(c.get("cost", 0), 7)] += n
            types[c.get("type", "").title()] += n
            have = self.coll.owned(dbf)
            short = max(0, n - have)
            if short:
                cost = CRAFT.get(r, 0) * short
                dust += cost
                missing.append({"name": c["name"], "dbf": dbf, "card_id": c["id"], "missing": short, "rarity": r.title(), "dust": cost})
            rows.append({**self.entry(c), "count": n})
        rows.sort(key=lambda e: (e["cost"], e["name"]))
        return {"size": size, "target": target, "curve": [curve.get(i, 0) for i in range(8)], "types": dict(types),
                "issues": issues, "missing": sorted(missing, key=lambda m: -m["dust"]), "dust": dust,
                "have_dust": self.coll.dust, "cards": rows, "ok": not issues}

    def to_code(self, deck: dict) -> str:
        cls = (deck.get("cls") or "MAGE").upper()
        fmt = {"Wild": 1, "Standard": 2, "Classic": 3, "Twist": 4}.get(deck.get("fmt") or "Standard", 2)
        d = deckcode.Deck(format=fmt, heroes=[HERO_DBF.get(cls, 637)],
                          cards={int(k): int(v) for k, v in (deck.get("cards") or {}).items() if int(v) > 0})
        return deckcode.encode(d)

    def from_code(self, code: str) -> dict:
        code = code.strip()
        name = ""
        # Accept the in-game copy format ("### Name" lines, comments, then the code).
        for line in code.splitlines():
            line = line.strip()
            if line.startswith("###"):
                name = line.lstrip("#").strip()
            elif line and not line.startswith("#"):
                code = line
        d = deckcode.decode(code)
        cls = self.db.dbf(d.heroes[0]).get("cardClass", "") if d.heroes else ""
        return {"name": name, "cls": cls, "fmt": deckcode.FORMATS.get(d.format, "Standard"),
                "cards": {str(k): v for k, v in d.cards.items()}}


class Builds:
    """Decks saved in the deck builder (table builder_decks)."""

    def __init__(self, store):
        self.store = store
        with store.lock:
            store.db.execute("CREATE TABLE IF NOT EXISTS builder_decks (id INTEGER PRIMARY KEY, name TEXT, cls TEXT, "
                             "fmt TEXT, cards TEXT, notes TEXT, updated REAL)")
            store.db.commit()

    def list(self) -> list[dict]:
        with self.store.lock:
            rows = [dict(r) for r in self.store.db.execute("SELECT * FROM builder_decks ORDER BY updated DESC")]
        for r in rows:
            r["cards"] = json.loads(r["cards"] or "{}")
        return rows

    def get(self, did: int) -> dict | None:
        return next((d for d in self.list() if d["id"] == int(did)), None)

    def save(self, deck: dict) -> int:
        vals = (deck.get("name") or "New deck", (deck.get("cls") or "").upper(), deck.get("fmt") or "Standard",
                json.dumps({str(k): int(v) for k, v in (deck.get("cards") or {}).items() if int(v) > 0}),
                deck.get("notes") or "", time.time())
        with self.store.lock:
            if deck.get("id"):
                self.store.db.execute("UPDATE builder_decks SET name=?, cls=?, fmt=?, cards=?, notes=?, updated=? WHERE id=?",
                                      (*vals, int(deck["id"])))
                did = int(deck["id"])
            else:
                did = self.store.db.execute("INSERT INTO builder_decks (name, cls, fmt, cards, notes, updated) VALUES (?,?,?,?,?,?)",
                                            vals).lastrowid
            self.store.db.commit()
        return did

    def delete(self, did: int) -> None:
        with self.store.lock:
            self.store.db.execute("DELETE FROM builder_decks WHERE id=?", (int(did),))
            self.store.db.commit()
