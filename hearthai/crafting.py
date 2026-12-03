"""Collection advice: what to craft next, which packs to buy, and extra copies you can disenchant.

- Closest decks: the strong Standard meta decks you're fewest dust from.
- Best crafts: cards missing from several strong meta decks, scored by how strong and popular those decks are.
- Which packs: for each Standard set, the chance a card from one pack is one you still need for your target decks.
  Hearthstone packs have 5 cards (about 71.6% common, 22.9% rare, 4.4% epic, 1.1% legendary per card, at least
  one rare or better), and duplicate protection: you don't get a card you already have every copy of while other
  cards of that rarity in the set are still missing. So a card of a rarity comes from the copies you're missing.
"""
from __future__ import annotations

from collections import defaultdict

from .collection import CRAFT, DISENCHANT
from .library import set_name

NO_DUST = ("CORE", "LEGACY")    # free cards: they can't be disenchanted
RARITY_ODDS = {"COMMON": 0.716, "RARE": 0.229, "EPIC": 0.044, "LEGENDARY": 0.011}


def view(app, fmt: str = "Standard", n_targets: int = 12) -> dict:
    lib, meta = app.lib, app.meta
    try:
        mv = meta.view(fmt)
    except Exception as e:
        return {"error": str(e)}
    arch = mv.get("archetypes", [])
    strong = [g for g in arch if (g.get("field_win_rate") or g["win_rate"]) >= 50] or arch
    # Closest: decks you'd finish for the least dust (the cheapest list of each strong archetype).
    closest = sorted(({"archetype": g["archetype"], "cls": g["cls"], "dust": g["cheapest"]["dust"], "id": g["cheapest"]["id"],
                       "cover": g["cheapest"].get("cover"), "wr": g.get("field_win_rate") or g["win_rate"],
                       "missing": g["cheapest"]["missing"][:8]} for g in strong if g["cheapest"]["dust"] > 0), key=lambda x: x["dust"])[:4]
    ready = [g["archetype"] for g in strong if g["cheapest"]["dust"] == 0]
    # Best crafts across the strong decks you don't own yet.
    targets = [g for g in strong if g["best"]["dust"] > 0][:n_targets]
    score: dict[str, float] = defaultdict(float)
    info: dict[str, dict] = {}
    need_by_card: dict[str, int] = {}
    for g in targets:
        w = max(0.5, (g.get("field_win_rate") or g["win_rate"]) - 47) * (1 + g["share"] / 3)
        for m in g["best"]["missing"]:
            score[m["name"]] += w
            i = info.setdefault(m["name"], {"name": m["name"], "card_id": m.get("card_id"), "rarity": m["rarity"],
                                            "dust": CRAFT.get(m["rarity"].upper(), 0), "decks": []})
            i["decks"].append(g["archetype"])
            need_by_card[m["name"]] = max(need_by_card.get(m["name"], 0), m["missing"])
    # Impact first, then cost: a legendary needs about six times the impact of a common to rank level with it.
    crafts = sorted(info.values(), key=lambda i: -score[i["name"]] / max(1, i["dust"]) ** 0.5)
    for c in crafts:
        c["need"] = need_by_card[c["name"]]
        c["score"] = round(score[c["name"]], 1)
    uncraftable = [c for c in crafts if not c["dust"]]
    crafts = [c for c in crafts if c["dust"]][:12]
    # Packs: chance a card from a pack is one you need, per set.
    packs = []
    by_set: dict[str, dict] = {}
    for nm, k in need_by_card.items():
        c = lib.db.collectible(nm)
        st, r = c.get("set"), c.get("rarity")
        if not st or st in ("CORE", "EVENT") or r not in RARITY_ODDS:
            continue
        by_set.setdefault(st, defaultdict(int))[r] += k
    for st in lib.standard:
        if st in ("CORE", "EVENT"):
            continue
        missing = defaultdict(int)
        for c in lib.cards():
            if c.get("set") != st or c.get("rarity") not in RARITY_ODDS:
                continue
            cap = 1 if c["rarity"] == "LEGENDARY" else 2
            missing[c["rarity"]] += max(0, cap - lib.coll.owned(int(c["dbfId"])))
        need = by_set.get(st, {})
        p_card = sum(RARITY_ODDS[r] * (need.get(r, 0) / missing[r]) for r in RARITY_ODDS if missing[r])
        dust_card = sum(RARITY_ODDS[r] * (need.get(r, 0) / missing[r]) * CRAFT[r] for r in RARITY_ODDS if missing[r])
        if sum(missing.values()) == 0:
            continue
        packs.append({"set": st, "name": set_name(st), "needed": sum(need.values()), "per_pack": round(5 * p_card, 2),
                      "dust_per_pack": round(5 * dust_card), "missing": sum(missing.values()),
                      "by_rarity": {r.title(): need.get(r, 0) for r in RARITY_ODDS if need.get(r)}})
    packs.sort(key=lambda p: -p["dust_per_pack"])
    # Extra copies past a full playset: dust you can get without losing anything.
    extras = []
    for dbf, v in lib.coll.cards.items():
        c = lib.db.dbf(dbf)
        r = c.get("rarity", "")
        cap = 1 if r == "LEGENDARY" else 2
        n = sum(v.values()) if isinstance(v, dict) else int(v or 0)
        if n > cap and r in DISENCHANT and c.get("set") not in NO_DUST:
            extras.append({"name": c.get("name"), "card_id": c.get("id"), "extra": n - cap, "dust": (n - cap) * DISENCHANT[r],
                           "rarity": r.title()})
    extras.sort(key=lambda e: -e["dust"])
    return {"format": fmt, "dust": lib.coll.dust, "closest": closest, "ready": ready, "crafts": crafts, "uncraftable": uncraftable[:6], "packs": packs[:6],
            "extras": extras[:30], "extra_dust": sum(e["dust"] for e in extras),
            "note": "Golden and signature copies count toward a playset; disenchanting extras never loses a card you can play."}
