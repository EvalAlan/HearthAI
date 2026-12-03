"""Your Hearthstone decks (from Decks.log) with how they've done: the Decks tab.

listing(): every deck you have in game, plus decks you've played that are gone from the game now.
detail():  one deck: record, first/second, matchups by class and opponent deck, curve and missing cards,
           card performance (win rate in games you played each card vs games you didn't, compared within
           similar game lengths, with a Cochran-Mantel-Haenszel test), mulligan keeps, versions, the cards
           you face most, and the AI's game plan for it if one was made.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict

from .history import by, length, rec
from .snapshot import CLASS_NAMES

DONE = ("WON", "LOST", "TIED")


def _decode(lib, code: str) -> dict | None:
    try:
        return lib.from_code(code)
    except Exception:
        return None


def _games_by_deck(store) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = defaultdict(list)
    for g in store.games(5000):
        if g.get("deck_id") is not None:
            out[int(g["deck_id"])].append(g)
    return out


def _cover(lib, deck: dict) -> str | None:
    """The card to show as the deck's picture: its most expensive legendary, else its most expensive card."""
    best = None
    for dbf in deck.get("cards", {}):
        c = lib.db.dbf(int(dbf))
        if not c:
            continue
        key = (c.get("rarity") == "LEGENDARY", c.get("cost", 0), c.get("type") == "MINION")
        if best is None or key > best[0]:
            best = (key, c.get("id"))
    return best[1] if best else None


def listing(store, lib) -> list[dict]:
    games = _games_by_deck(store)
    rows, seen = [], set()
    saved = store.decks()
    # Decks you've played that aren't in the game any more: use the newest game's list.
    for did, gs in games.items():
        if not any(d["deck_id"] == did for d in saved):
            g = next((x for x in gs if x.get("deck_code")), None)
            if g:
                saved.append({"deck_id": did, "name": g.get("deck_name") or "", "code": g["deck_code"], "updated": None, "gone": True})
    for d in saved:
        did = d["deck_id"]
        if did in seen:
            continue
        seen.add(did)
        deck = _decode(lib, d.get("code") or "")
        if not deck:
            continue
        gs = games.get(did, [])
        done = [g for g in gs if g.get("result") in DONE]
        a = lib.analyze(deck)
        rows.append({"id": did, "name": d.get("name") or "(unnamed)", "cls": deck["cls"],
                     "class": CLASS_NAMES.get(deck["cls"], deck["cls"].title()), "fmt": deck["fmt"],
                     "size": a["size"], "dust": a["dust"], "cover": _cover(lib, deck), "gone": bool(d.get("gone")),
                     "last_played": max((g.get("started") or 0 for g in gs), default=None) or None,
                     **rec(done)})
    rows.sort(key=lambda r: (-(r["last_played"] or 0), r["name"].lower()))
    return rows


# ---- statistics -----------------------------------------------------------------------------------
def _cmh(strata: list[tuple[int, int, int, int]]) -> tuple[float | None, float | None]:
    """strata: (wins with, losses with, wins without, losses without) per game-length group.
    Returns (gap in win-rate points adjusted for length, p-value) or (None, None) if there's nothing to compare."""
    num = den = 0.0
    sa = se = sv = 0.0
    for a, b, c, d in strata:
        n1, n0 = a + b, c + d
        n = n1 + n0
        if not n1 or not n0:
            continue
        w = n1 * n0 / n
        num += w * (a / n1 - c / n0)
        den += w
        if n > 1:
            sa += a
            se += n1 * (a + c) / n
            sv += n1 * n0 * (a + c) * (b + d) / (n * n * (n - 1))
    if not den:
        return None, None
    gap = 100 * num / den
    if sv <= 0:
        return round(gap), None
    chi = max(0.0, abs(sa - se) - 0.5) ** 2 / sv
    return round(gap), math.erfc(math.sqrt(chi / 2))


def _verdict(p: float | None) -> str:
    if p is None:
        return ""
    return "likely real" if p < 0.05 else "maybe" if p < 0.2 else "probably noise"


def card_stats(games: list[dict], names: list[str]) -> list[dict]:
    """Per card: record in games where you played it vs games you didn't (adjusted for game length), the
    record when it was in your kept opening hand, and the average turn you played it."""
    done = [g for g in games if g.get("result") in ("WON", "LOST")]
    out = []
    for nm in names:
        strata: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
        with_, without, kept, turns = [], [], [], []
        for g in done:
            plays = [p for p in (g.get("my_played") or []) if p.get("name") == nm]
            won = g["result"] == "WON"
            s = strata[length(g)]
            if plays:
                with_.append(g)
                turns.append(plays[0].get("turn") or 0)
                s[0 if won else 1] += 1
            else:
                without.append(g)
                s[2 if won else 3] += 1
            if nm in ((g.get("mulligan") or {}).get("kept") or []):
                kept.append(g)
        gap, p = _cmh([tuple(v) for v in strata.values()])
        out.append({"name": nm, "played": rec(with_), "not_played": rec(without), "kept": rec(kept),
                    "avg_turn": round(sum(turns) / len(turns), 1) if turns else None,
                    "gap": gap, "p": round(p, 3) if p is not None else None, "verdict": _verdict(p)})
    out.sort(key=lambda r: (-(r["played"]["games"]), r["name"]))
    return out


def versions(lib, games: list[dict]) -> list[dict]:
    """Each list you played the deck with (newest first), its record and what changed from the list before."""
    order: list[str] = []
    groups: dict[str, list[dict]] = defaultdict(list)
    for g in sorted(games, key=lambda x: x.get("started") or 0):
        code = g.get("deck_code")
        if not code:
            continue
        if code not in groups:
            order.append(code)
        groups[code].append(g)
    out, prev = [], None
    for code in order:
        deck = _decode(lib, code)
        if not deck:
            continue
        cards = Counter({int(k): v for k, v in deck["cards"].items()})
        changes = []
        if prev is not None:
            for dbf in sorted(set(cards) | set(prev), key=lambda x: lib.db.dbf(x).get("cost", 0)):
                diff = cards.get(dbf, 0) - prev.get(dbf, 0)
                if diff:
                    changes.append({"name": lib.db.dbf(dbf).get("name", str(dbf)), "n": diff})
        gs = groups[code]
        out.append({"code": code, "first": gs[0].get("started"), "last": gs[-1].get("started"),
                    **rec([g for g in gs if g.get("result") in DONE]), "changes": changes})
        prev = cards
    out.reverse()
    return out


def faced(games: list[dict], db=None, top: int = 15) -> list[dict]:
    """The opponent's cards you see most often with this deck (collectible cards only: no Coin or hero powers)."""
    n = Counter()
    ids = {}
    for g in games:
        seen = set()
        for p in g.get("opp_played") or []:
            nm, cid = p.get("name"), p.get("card_id")
            if not nm or nm == "?" or (db is not None and cid and not db.get(cid).get("collectible")):
                continue
            seen.add(nm)
            if cid:
                ids[nm] = cid
        n.update(seen)
    return [{"name": k, "games": v, "card_id": ids.get(k)} for k, v in n.most_common(top)]


def detail(app, deck_id: int) -> dict | None:
    lib, store = app.lib, app.store
    row = next((d for d in listing(store, lib) if d["id"] == int(deck_id)), None)
    if not row:
        return None
    saved = next((d for d in store.decks() if d["deck_id"] == int(deck_id)), None)
    games = _games_by_deck(store).get(int(deck_id), [])
    code = (saved or {}).get("code") or next((g["deck_code"] for g in games if g.get("deck_code")), "")
    deck = _decode(lib, code) or {"cards": {}}
    deck["name"] = row["name"]
    a = lib.analyze(deck)
    done = [g for g in games if g.get("result") in DONE]
    names = [c["name"] for c in a["cards"]]
    out = {**row, "code": code, "deck": deck, "analysis": a,
           "record": rec(done), "first": rec([g for g in done if g.get("first") == 1]),
           "second": rec([g for g in done if g.get("first") == 0]),
           "by_opp_class": by(done, "opp_class"),
           "by_archetype": by(done, lambda g: g.get("opp_archetype") or f"{g.get('opp_class')} (unnamed)"),
           "by_mode": by(done, lambda g: g.get("mode")), "by_length": by(done, length),
           "cards": card_stats(done, names), "versions": versions(lib, games), "faced": faced(done, lib.db),
           "games": [{k: g.get(k) for k in ("key", "started", "result", "opp_class", "opp_archetype", "turns", "first", "mode")}
                     for g in games[:30]],
           "report": app.report(f"deckreview:{deck_id}")}
    out["standouts"] = [c for c in out["cards"] if c["verdict"] == "likely real"]
    brief = store.get(f"deckbrief:{code}") if code else None
    out["plan"] = (brief or {}).get("text")
    try:
        fmt = deck.get("fmt") if deck.get("fmt") in ("Standard", "Wild") else None
        arch = app.meta.which_archetype({int(k): v for k, v in deck["cards"].items()}, deck.get("cls", ""), fmt) if fmt else None
        vf = app.meta.vs_field(arch, fmt) if arch else None
    except Exception:
        arch, vf = None, None
    out["archetype"] = arch
    out["meta"] = {"overall": vf.get("overall"), "expected": vf.get("expected"), "best": vf.get("best", []),
                   "worst": vf.get("worst", [])} if vf else None
    return out


def review_prompt(lib, d: dict) -> str:
    """The deck review prompt with this deck's own results added."""
    from . import autobuild
    lines = [autobuild.review_prompt(lib, d["deck"]), "\nYOUR RESULTS WITH THIS DECK:"]
    r = d["record"]
    lines.append(f"Record {r['won']}-{r['lost']}; going first {d['first']['won']}-{d['first']['lost']}, "
                 f"second {d['second']['won']}-{d['second']['lost']}.")
    if d.get("archetype"):
        lines.append(f"Looks like the meta archetype {d['archetype']}"
                     + (f" ({d['meta']['expected']:.1f}% vs the current field)" if d.get("meta") and d["meta"].get("expected") is not None else "") + ".")
    if d["by_archetype"]:
        lines.append("Vs opponent decks: " + ", ".join(f"{x['name']} {x['won']}-{x['lost']}" for x in d["by_archetype"][:10]))
    cs = [c for c in d["cards"] if c["played"]["games"]]
    if cs:
        lines.append("Card performance (record when played / when not played; length-adjusted gap; how sure):")
        for c in cs:
            lines.append(f"- {c['name']}: {c['played']['won']}-{c['played']['lost']} / {c['not_played']['won']}-{c['not_played']['lost']}"
                         + (f"; gap {c['gap']:+d} pts, {c['verdict']}" if c["gap"] is not None else "")
                         + (f"; kept in mulligan {c['kept']['won']}-{c['kept']['lost']}" if c["kept"]["games"] else ""))
    if d["faced"]:
        lines.append("Cards you face most: " + ", ".join(f"{f['name']} ({f['games']})" for f in d["faced"][:10]))
    lines.append("Small samples are noisy: weigh the card text and the matchups more than a gap marked noise.")
    return "\n".join(lines)



def card_detail(app, cid: str) -> dict | None:
    """The card inspector: the card, copies you own, your record in games you played it, opponents' record
    against you in games they played it, and your decks that run it."""
    db, lib, store = app.db, app.lib, app.store
    c = db.get(cid) or (db.dbf(int(cid)) if str(cid).isdigit() else {})
    if not c:
        return None
    name = c.get("name")
    best = lib.best_printing(name, "Wild") if c.get("collectible") else None
    base = best or c
    e = lib.entry(base) if base.get("collectible") else {"card_id": c.get("id"), "name": name, "cost": c.get("cost"),
                                                            "type": (c.get("type") or "").title(), "text": clean(c.get("text")),
                                                            "rarity": (c.get("rarity") or "").title(), "set_name": ""}
    owned = sum(lib.coll.owned(int(x["dbfId"])) for x in db.by_name.get((name or "").lower(), []) if x.get("collectible"))
    mine = [g for g in store.games(5000) if g.get("result") in ("WON", "LOST")]
    played = [g for g in mine if any(p.get("name") == name for p in g.get("my_played") or [])]
    faced_g = [g for g in mine if any(p.get("name") == name for p in g.get("opp_played") or [])]
    kept = [g for g in mine if name in ((g.get("mulligan") or {}).get("kept") or [])]
    decks = []
    for d in store.decks():
        deck = _decode(lib, d.get("code") or "")
        if deck:
            n = sum(v for k, v in deck["cards"].items() if db.dbf(int(k)).get("name") == name)
            if n:
                decks.append({"id": d["deck_id"], "name": d.get("name") or "(unnamed)", "count": n, "where": "in game"})
    for b in app.builds.list():
        n = sum(v for k, v in b["cards"].items() if db.dbf(int(k)).get("name") == name)
        if n:
            decks.append({"id": b["id"], "name": b["name"], "count": n, "where": "builder"})
    opp = rec(faced_g)
    return {**e, "flavor": clean(c.get("flavor")), "artist": c.get("artist"), "owned_total": owned,
            "legal": {"Standard": base.get("set") in lib.standard, "Wild": True},
            "played": rec(played), "kept": rec(kept), "faced": {"games": opp["games"], "their_won": opp["lost"], "their_lost": opp["won"],
                                                               "their_pct": (100 - opp["pct"]) if opp["pct"] is not None else None},
            "decks": decks, "tribe": e.get("tribe"), "school": e.get("school")}


def clean(t):
    from .cards import clean_text
    return clean_text(t) if t else ""
