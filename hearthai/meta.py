"""Meta decks from HSReplay.net's public deck statistics (the free Bronze-Gold ranked data), priced in your
collection: what each deck costs you in dust, which cards you're missing, and which you can build now.

Sources (robots.txt allows them; fetched at most every 12 hours per format, only when the tab is opened):
  /analytics/query/list_decks_by_win_rate_v2/?GameType=RANKED_STANDARD|RANKED_WILD&LeagueRankRange=BRONZE_THROUGH_GOLD
  /api/v1/archetypes/   (archetype names, cached for a week)
Only those public pages are requested; nothing about you is sent."""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request

from . import deckcode
from .collection import CRAFT
from .library import HERO_DBF, Library
from .snapshot import CLASS_NAMES

log = logging.getLogger("hearthai.meta")

BASE = "https://hsreplay.net"
DECKS = BASE + "/analytics/query/list_decks_by_win_rate_v2/?GameType={gt}&LeagueRankRange=BRONZE_THROUGH_GOLD&Region=ALL&TimeRange=CURRENT_PATCH"
ARCHETYPES = BASE + "/api/v1/archetypes/?format=json"
MATCHUPS = BASE + "/analytics/query/head_to_head_archetype_matchups_v2/?GameType={gt}&LeagueRankRange=BRONZE_THROUGH_GOLD&Region=ALL&TimeRange=CURRENT_PATCH"
POPULARITY = BASE + "/analytics/query/archetype_popularity_distribution_stats_v2/?GameType={gt}&LeagueRankRange=BRONZE_THROUGH_GOLD&Region=ALL&TimeRange=CURRENT_PATCH"
CLASS_IDS = {1: "DEATHKNIGHT", 2: "DRUID", 3: "HUNTER", 4: "MAGE", 5: "PALADIN", 6: "PRIEST", 7: "ROGUE", 8: "SHAMAN",
             9: "WARLOCK", 10: "WARRIOR", 14: "DEMONHUNTER"}
GAME_TYPES = {"Standard": "RANKED_STANDARD", "Wild": "RANKED_WILD"}
UA = "HearthAI (local Hearthstone companion)"
MAX_AGE = 12 * 3600
FAIL_BACKOFF = 3600


def _get(url: str, timeout: float = 30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


class Meta:
    def __init__(self, store, lib: Library):
        self.store = store
        self.lib = lib
        self.lock = threading.Lock()
        self.failed: dict[str, float] = {}
        self.min_games = 200

    # ---- data -----------------------------------------------------------------------------------
    def archetypes(self) -> dict[int, str]:
        saved = self.store.get("meta:archetypes") or {}
        if saved and time.time() - saved.get("at", 0) < 7 * 86400:
            return {int(k): v for k, v in saved["names"].items()}
        try:
            names = {int(a["id"]): a["name"] for a in _get(ARCHETYPES)}
            self.store.put("meta:archetypes", {"at": time.time(), "names": {str(k): v for k, v in names.items()}})
            return names
        except Exception as e:
            log.warning("archetype names: %s", e)
            return {int(k): v for k, v in (saved.get("names") or {}).items()}

    def decks(self, fmt: str = "Standard", force: bool = False) -> dict:
        """{"at", "as_of", "decks": [...]} from cache, refreshed when older than 12 h."""
        fmt = fmt if fmt in GAME_TYPES else "Standard"
        key = f"meta:{fmt}"
        saved = self.store.get(key) or {}
        for d in saved.get("decks", []):  # JSON turned the card keys into strings
            d["cards"] = {int(k): int(v) for k, v in d["cards"].items()}
        fresh = saved and time.time() - saved.get("at", 0) < MAX_AGE
        if (fresh and not force) or time.time() - self.failed.get(fmt, 0) < FAIL_BACKOFF and saved:
            return saved
        with self.lock:
            try:
                raw = _get(DECKS.format(gt=GAME_TYPES[fmt]))
                names = self.archetypes()
                out = []
                for cls, rows in (raw.get("series", {}).get("data") or {}).items():
                    for r in rows:
                        try:
                            cards = {int(d): int(n) for d, n in json.loads(r["deck_list"])}
                            side = json.loads(r.get("deck_sideboard") or "[]")
                        except (ValueError, TypeError):
                            continue
                        out.append({"id": r["deck_id"], "cls": cls, "archetype_id": r.get("archetype_id"),
                                    "archetype": names.get(int(r.get("archetype_id") or 0)) or f"{CLASS_NAMES.get(cls, cls)} deck",
                                    "games": int(r.get("total_games") or 0), "win_rate": float(r.get("win_rate") or 0),
                                    "turns": r.get("avg_num_player_turns"), "seconds": r.get("avg_game_length_seconds"),
                                    "cards": cards, "sideboard": side})
                saved = {"at": time.time(), "as_of": raw.get("as_of"), "format": fmt, "decks": out}
                self.store.put(key, saved)
                self.failed.pop(fmt, None)
            except Exception as e:
                log.warning("meta decks %s: %s", fmt, e)
                self.failed[fmt] = time.time()
                if not saved:
                    return {"error": f"Couldn't reach HSReplay: {e}", "decks": []}
        return saved

    # ---- priced in your collection --------------------------------------------------------------
    def price(self, d: dict) -> dict:
        missing, dust, have, total = [], 0, 0, 0
        for dbf, n in d["cards"].items():
            c = self.lib.db.dbf(dbf)
            own = min(n, self.lib.coll.owned(dbf))
            total += n
            have += own
            if own < n:
                cost = CRAFT.get(c.get("rarity", ""), 0) * (n - own)
                dust += cost
                missing.append({"name": c.get("name", str(dbf)), "card_id": c.get("id"), "missing": n - own,
                                "rarity": (c.get("rarity") or "").title(), "dust": cost})
        missing.sort(key=lambda m: -m["dust"])
        return {"dust": dust, "owned_pct": round(100 * have / total) if total else 0, "missing": missing}

    def view(self, fmt: str = "Standard", force: bool = False, min_games: int | None = None) -> dict:
        if min_games is None:
            min_games = self.min_games
        data = self.decks(fmt, force)
        my_dust = self.lib.coll.dust or 0
        groups: dict[str, dict] = {}
        for d in data.get("decks", []):
            if d["games"] < min_games:
                continue
            p = self.price(d)
            row = {k: d[k] for k in ("id", "cls", "archetype", "games", "win_rate", "turns")}
            row.update(p, size=sum(d["cards"].values()), craftable=p["dust"] <= my_dust, cover=self.cover(d["cards"]),
                       key_cards=self.key_cards(d["cards"]))
            # Best for you: win rate above 50 counts, scaled down by how much of your dust it needs.
            row["score"] = round((d["win_rate"] - 45) * (1 + min(d["games"], 5000) / 5000) / (1 + p["dust"] / 1600), 2)
            g = groups.setdefault(d["archetype"], {"archetype": d["archetype"], "cls": d["cls"], "games": 0, "decks": []})
            g["games"] += d["games"]
            g["decks"].append(row)
        out = []
        try:
            fld = self.field(fmt)
        except Exception:
            fld = {}
        for g in groups.values():
            g["decks"].sort(key=lambda r: -r["score"])
            best = g["decks"][0]
            wr = sum(r["win_rate"] * r["games"] for r in g["decks"]) / max(1, sum(r["games"] for r in g["decks"]))
            vf = self.vs_field(g["archetype"], fmt) if fld else None
            arch_wr = (vf or {}).get("overall")
            field_wr = (vf or {}).get("expected")
            # Re-score with the archetype's real strength (all its games, against the actual field) when known:
            # one list's win rate over a few hundred games is mostly noise.
            if field_wr is not None:
                for r in g["decks"]:
                    r["score"] = round((field_wr - 45) * 2 / (1 + r["dust"] / 1600), 2)
                g["decks"].sort(key=lambda r: (-r["score"], r["dust"]))
                best = g["decks"][0]
            out.append({**g, "win_rate": round(wr, 1), "best": best, "cheapest": min(g["decks"], key=lambda r: r["dust"]),
                        "archetype_win_rate": arch_wr, "field_win_rate": field_wr,
                        "best_matchups": (vf or {}).get("best", []), "worst_matchups": (vf or {}).get("worst", [])})
        total = sum(g["games"] for g in out) or 1
        for g in out:
            g["share"] = round(100 * g["games"] / total, 1)
        out.sort(key=lambda g: -g["best"]["score"])
        return {"format": fmt, "as_of": data.get("as_of"), "fetched": data.get("at"), "error": data.get("error"),
                "dust": self.lib.coll.dust, "archetypes": out, "source": "HSReplay.net, ranked Bronze to Gold, current patch"}

    def cover(self, cards: dict) -> str | None:
        """A deck's picture: its most expensive legendary minion (else legendary, else priciest card)."""
        best = None
        for dbf in cards:
            c = self.lib.db.dbf(int(dbf))
            if c:
                k = (c.get("rarity") == "LEGENDARY", c.get("type") == "MINION", c.get("cost", 0))
                if best is None or k > best[0]:
                    best = (k, c.get("id"))
        return best[1] if best else None

    def key_cards(self, cards: dict, n: int = 3) -> list[dict]:
        """The cards that define a list: legendaries and epics first, then the most expensive."""
        rank = {"LEGENDARY": 0, "EPIC": 1, "RARE": 2}
        cs = [self.lib.db.dbf(int(d)) for d in cards]
        cs = [c for c in cs if c]
        cs.sort(key=lambda c: (rank.get(c.get("rarity"), 3), -c.get("cost", 0)))
        return [{"name": c["name"], "card_id": c["id"]} for c in cs[:n]]

    def deck(self, fmt: str, deck_id: str) -> dict | None:
        """A meta deck as a builder deck (with its code and pricing)."""
        for d in self.decks(fmt).get("decks", []):
            if d["id"] == deck_id:
                deck = {"name": d["archetype"], "cls": d["cls"], "fmt": fmt, "cards": {str(k): v for k, v in d["cards"].items()}}
                code = deckcode.encode(deckcode.Deck(format=2 if fmt == "Standard" else 1, heroes=[HERO_DBF.get(d["cls"], 637)],
                                                     cards=dict(d["cards"])))
                return {**deck, "code": code, "win_rate": d["win_rate"], "games": d["games"], **self.price(d),
                        "analysis": self.lib.analyze(deck)}
        return None

    # ---- matchups and popularity (archetype level, the whole archetype rather than one list) -------
    def field(self, fmt: str = "Standard", force: bool = False) -> dict:
        """{"names", "stats": {id: {win_rate, games, share}}, "matchups": {id: {opp_id: [win_rate, games]}}}"""
        fmt = fmt if fmt in GAME_TYPES else "Standard"
        key = f"meta:field:{fmt}"
        saved = self.store.get(key) or {}
        if saved and not force and time.time() - saved.get("at", 0) < MAX_AGE:
            return saved
        if time.time() - self.failed.get(key, 0) < FAIL_BACKOFF:
            return saved
        try:
            names = {str(k): v for k, v in self.archetypes().items()}
            h2h = _get(MATCHUPS.format(gt=GAME_TYPES[fmt]))["series"]
            pop = _get(POPULARITY.format(gt=GAME_TYPES[fmt]))["series"]["data"]
            stats = {}
            for aid, m in (h2h.get("metadata") or {}).items():
                stats[aid] = {"win_rate": m.get("win_rate"), "games": m.get("total_games", 0), "share": 0.0}
            for cls, rows in pop.items():
                for r in rows:
                    aid = str(r.get("archetype_id"))
                    stats.setdefault(aid, {"win_rate": r.get("win_rate"), "games": r.get("total_games", 0)})["share"] = r.get("pct_of_total", 0.0)
            for aid in stats:
                if aid not in names and aid.lstrip("-").isdigit() and int(aid) < 0:
                    names[aid] = f"Other {CLASS_NAMES.get(CLASS_IDS.get(-int(aid), ''), 'deck')}"
            mus = {a: {o: [v.get("win_rate"), v.get("total_games", 0)] for o, v in row.items()}
                   for a, row in (h2h.get("data") or {}).items()}
            saved = {"at": time.time(), "names": names, "stats": stats, "matchups": mus}
            self.store.put(key, saved)
        except Exception as e:
            log.warning("matchups %s: %s", fmt, e)
            self.failed[key] = time.time()
        return saved

    def arch_id(self, name: str, fmt: str = "Standard") -> str | None:
        for aid, n in (self.field(fmt).get("names") or {}).items():
            if n == name:
                return aid
        return None

    def matchup(self, mine: str, theirs: str, fmt: str = "Standard") -> dict | None:
        f = self.field(fmt)
        a, b = self.arch_id(mine, fmt), self.arch_id(theirs, fmt)
        row = (f.get("matchups") or {}).get(a or "", {}).get(b or "")
        if not row or not row[1]:
            return None
        return {"win_rate": row[0], "games": row[1]}

    def vs_field(self, name: str, fmt: str = "Standard", top: int = 12) -> dict | None:
        """An archetype's expected win rate against the current field (matchups weighted by play rate), and its
        best and worst common matchups."""
        f = self.field(fmt)
        a = self.arch_id(name, fmt)
        row = (f.get("matchups") or {}).get(a or "")
        if not row:
            return None
        stats, names = f.get("stats") or {}, f.get("names") or {}
        common = sorted(((o, v) for o, v in row.items() if v[1] >= 150 and (stats.get(o) or {}).get("share")),
                        key=lambda x: -(stats[x[0]]["share"]))
        tot = sum(stats[o]["share"] for o, _ in common) or 1
        exp = sum(v[0] * stats[o]["share"] for o, v in common) / tot if common else None
        rows = [{"vs": names.get(o, o), "win_rate": v[0], "games": v[1], "share": stats[o]["share"]} for o, v in common[:top]]
        return {"archetype": name, "expected": round(exp, 1) if exp is not None else None,
                "overall": (stats.get(a) or {}).get("win_rate"), "games": (stats.get(a) or {}).get("games"),
                "share": (stats.get(a) or {}).get("share"), "common": rows,
                "best": sorted(rows, key=lambda r: -r["win_rate"])[:3], "worst": sorted(rows, key=lambda r: r["win_rate"])[:3]}

    def which_archetype(self, cards: dict[int, int], cls: str, fmt: str = "Standard") -> str | None:
        """Name your own deck: the meta archetype whose list shares the most cards with it (at least half)."""
        mine = {self.lib.db.dbf(d).get("name") for d in cards}
        best, score = None, 0
        for d in self.decks(fmt).get("decks", []):
            if d["cls"] != cls:
                continue
            n = len(mine & {self.lib.db.dbf(x).get("name") for x in d["cards"]})
            if n > score:
                best, score = d["archetype"], n
        return best if score >= max(8, len(mine) // 2) else None

    # ---- uses elsewhere -------------------------------------------------------------------------
    def class_decks(self, cls: str, fmt: str = "Standard", n: int = 3) -> list[dict]:
        """The best-performing meta decks of a class (enough games), for the AI deck builder."""
        rows = [d for d in self.decks(fmt).get("decks", []) if d["cls"] == cls and d["games"] >= 300]
        rows.sort(key=lambda d: -(d["win_rate"] + min(d["games"], 4000) / 1000))
        seen, out = set(), []
        for d in rows:
            if d["archetype"] in seen:
                continue
            seen.add(d["archetype"])
            out.append(d)
            if len(out) >= n:
                break
        return out

    def tribe_label(self, cls_name: str, card_ids: list[str]) -> str | None:
        """For a deck no meta list matches: "Murloc Paladin" when 3+ of the minions they played share a tribe."""
        from collections import Counter
        tribes = Counter()
        for cid in card_ids:
            c = self.lib.db.get(cid)
            for t in c.get("races") or ([c["race"]] if c.get("race") else []):
                if t not in ("ALL", "INVALID"):
                    tribes[t] += 1
        if tribes:
            t, n = tribes.most_common(1)[0]
            if n >= 3:
                return f"{t.title()} {cls_name} (off-meta)"
        return None

    def identify(self, cls: str, card_ids: list[str], fmt: str = "Standard") -> dict | None:
        """Name the opponent's deck from the cards they've shown: the archetype whose decks contain the most
        of them (needs 2+ shown cards and most of them matching)."""
        if not cls or len(card_ids) < 2:
            return None
        shown = set()
        for cid in card_ids:
            c = self.lib.db.get(cid)
            if c.get("collectible") and c.get("dbfId"):
                shown.add(c.get("name"))
        if len(shown) < 2:
            return None
        # Score archetypes, weighting each shown card by how specific it is (cards in every deck of the class
        # say little; a card only one archetype plays says a lot).
        decks = [d for d in self.decks(fmt).get("decks", []) if d["cls"] == cls]
        arch_names: dict[str, set] = {}
        arch_games: dict[str, int] = {}
        arch_deck: dict[str, dict] = {}
        for d in decks:
            names = {self.lib.db.dbf(x).get("name") for x in d["cards"]}
            arch_names.setdefault(d["archetype"], set()).update(names)
            arch_games[d["archetype"]] = arch_games.get(d["archetype"], 0) + d["games"]
            if d["games"] > arch_deck.get(d["archetype"], {}).get("games", -1):
                arch_deck[d["archetype"]] = d
        if not arch_names:
            return None
        import math
        n_arch = len(arch_names)
        idf = {nm: math.log(1 + n_arch / max(1, sum(1 for v in arch_names.values() if nm in v))) for nm in shown}
        best = None
        for d in decks:
            names = {self.lib.db.dbf(x).get("name") for x in d["cards"]}
            hit = shown & names
            # Per deck, not per archetype: a big archetype's combined card pool would match everything.
            key = (round(sum(idf[x] for x in hit), 6), d["games"])
            if best is None or key > best[0]:
                best = (key, d, names, len(hit))
        if not best or best[3] < 2 or best[3] < 0.5 * len(shown):
            return None
        best = ((best[3],), best[1], best[2])
        d, names = best[1], best[2]
        rest = sorted(names - shown, key=lambda n: (self.lib.db.collectible(n).get("cost", 0), n))
        return {"archetype": d["archetype"], "matched": best[0][0], "shown": len(shown), "win_rate": d["win_rate"],
                "likely_cards": rest[:20], "likely_ids": [(self.lib.db.collectible(n) or (self.lib.db.by_name.get((n or "").lower()) or [{}])[0]).get("id") for n in rest[:20]]}
