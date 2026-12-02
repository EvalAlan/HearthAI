"""The instant, rules-based read of the board, before any AI: lethal, trades and what the opponent
can hit back with. Combat in Hearthstone is fully known (no blocks), so the board maths is exact; spell
damage from hand is an estimate read from card text.

Works on a snapshot (snapshot.Snapshotter.snapshot), so the numbers include every buff already."""
from __future__ import annotations

import itertools
import re

DMG_RE = re.compile(r"\bDeal (\d+) damage(?! to all)(?! to each)(?! randomly)", re.I)
HERO_POWER_FACE = {"Mage": 1, "Hunter": 2}  # basic hero powers that hit face; upgraded ones read from text


def _flags(c: dict) -> set[str]:
    return set(c.get("flags") or [])


def can_kill(atk: int, poisonous: bool, target: dict) -> bool:
    if "Divine Shield" in _flags(target) or "Immune" in _flags(target):
        return False
    return poisonous and atk > 0 or atk >= target.get("health", 0)


def fight(att: dict, dfn: dict) -> dict:
    """One attack: does the attacker kill the defender, and does it survive?"""
    af, df = _flags(att), _flags(dfn)
    a_atk, d_atk = att.get("attack", 0), dfn.get("attack", 0)
    kills = can_kill(a_atk, bool(af & {"Poisonous", "Venomous"}), dfn)
    if "Divine Shield" in af or "Immune" in af or d_atk <= 0:
        survives = True
    elif df & {"Poisonous", "Venomous"}:
        survives = False
    else:
        survives = d_atk < att.get("health", 0)
    return {"kills": kills, "survives": survives}


def attackers(snap: dict) -> list[dict]:
    """My minions and hero that the game says can attack now, with their legal targets."""
    me = snap.get("me", {})
    out = []
    by_id = {c["id"]: c for c in me.get("board", [])}
    for a in snap.get("actions", []):
        if a["kind"] != "attack":
            continue
        unit = by_id.get(a["id"])
        if unit is None and a["id"] == me.get("hero_id"):
            unit = {"id": a["id"], "name": "your hero", "attack": me.get("attack", 0), "health": me.get("health", 0),
                    "flags": []}
        if unit is None:
            continue
        hits = 2 if ("Windfury" in _flags(unit) and unit.get("attacks_this_turn", 0) == 0) else 1
        if "Mega-Windfury" in _flags(unit):
            hits = 4 - unit.get("attacks_this_turn", 0)
        out.append({**unit, "can_face": "enemy hero" in a["targets"], "hits": hits, "targets": a["targets"]})
    return out


def _taunts(snap: dict) -> list[dict]:
    return [m for m in snap.get("them", {}).get("board", []) if "Taunt" in _flags(m) and "Stealth" not in _flags(m)]


def board_face_damage(snap: dict) -> dict:
    """Most damage my attackers can deal to the enemy hero this turn, clearing Taunts first if needed.
    Tries every way of sending attackers into the Taunts (boards are small)."""
    atk = [a for a in attackers(snap) if a.get("attack", 0) > 0]
    taunts = _taunts(snap)
    them = snap.get("them", {})
    if them.get("hero_flags") and "Immune" in them["hero_flags"]:
        return {"damage": 0, "plan": [], "note": "enemy hero is Immune"}
    if not taunts:
        dmg = sum(a["attack"] * a["hits"] for a in atk if a["can_face"] or a.get("name") == "your hero")
        plan = [f"{a['name']} → face" + (f" ×{a['hits']}" if a["hits"] > 1 else "") for a in atk if a["can_face"]]
        return {"damage": dmg, "plan": plan}
    best = {"damage": 0, "plan": ["can't get through the Taunts with attacks alone"]}
    # Assign each attacker to a taunt index or to "face" (None).
    if len(atk) > 8:
        atk = sorted(atk, key=lambda a: -a["attack"])[:8]
    for assign in itertools.product([None, *range(len(taunts))], repeat=len(atk)):
        left = {i: dict(t) for i, t in enumerate(taunts)}
        plan = []
        ok = True
        for a, ti in zip(atk, assign):
            if ti is None:
                continue
            t = left.get(ti)
            if t is None or t.get("health", 0) <= 0:
                ok = False
                break
            if "Divine Shield" in _flags(t):
                t["flags"] = [f for f in t.get("flags", []) if f != "Divine Shield"]
            elif a.get("flags") and set(a["flags"]) & {"Poisonous", "Venomous"}:
                t["health"] = 0
            else:
                t["health"] -= a["attack"]
            plan.append(f"{a['name']} → {t['name']}")
        if not ok or any(t.get("health", 0) > 0 for t in left.values()):
            continue
        face = [a for a, ti in zip(atk, assign) if ti is None]
        # Rush minions played this turn can't hit heroes; can_face from the options is only true
        # when no Taunt stands, so trust the card: Rush-only minions that are exhausted can't go face.
        face = [a for a in face if not ("Rush" in _flags(a) and a.get("exhausted"))]
        dmg = sum(a["attack"] * a["hits"] for a in face)
        if dmg > best["damage"]:
            best = {"damage": dmg, "plan": plan + [f"{a['name']} → face" for a in face]}
    return best


def burn_in_hand(snap: dict) -> list[dict]:
    """Playable cards whose text deals damage that can hit the enemy hero (estimate from text)."""
    me = snap.get("me", {})
    enemy_hero = snap.get("them", {}).get("hero_id")
    spell_power = sum(1 for m in me.get("board", []) if "Spell Damage" in (m.get("flags") or []))
    out = []
    for c in me.get("hand", []):
        p = c.get("playable")
        if not p or enemy_hero not in p.get("targets", []):
            continue
        m = DMG_RE.search(c.get("text", ""))
        if not m:
            continue
        dmg = int(m.group(1)) + (spell_power if c.get("type") == "SPELL" else 0)
        out.append({"name": c["name"], "cost": c.get("cost", 0), "damage": dmg})
    return out


def hero_power_face(snap: dict) -> int:
    me = snap.get("me", {})
    hp = me.get("hero_power") or {}
    if not hp or hp.get("used") or "playable" not in hp:
        return 0
    if snap.get("them", {}).get("hero_id") not in hp["playable"].get("targets", []) and me.get("class") != "Hunter":
        return 0
    m = DMG_RE.search(hp.get("text", ""))
    if m:
        return int(m.group(1))
    return HERO_POWER_FACE.get(me.get("class", ""), 0)


def lethal(snap: dict) -> dict:
    """Can I win this turn? Board damage (exact) + burn and hero power that fit the mana (estimate)."""
    them = snap.get("them", {})
    need = them.get("health", 0) + them.get("armor", 0)
    board = board_face_damage(snap)
    mana = snap.get("me", {}).get("mana", {}).get("available", 0)
    burn = sorted(burn_in_hand(snap), key=lambda b: -b["damage"] / max(1, b["cost"]))
    hp_dmg = hero_power_face(snap)
    hp_cost = (snap.get("me", {}).get("hero_power") or {}).get("cost", 2)
    # Best use of mana for face damage: small knapsack over burn cards and the hero power.
    items = [(b["cost"], b["damage"], b["name"]) for b in burn]
    if hp_dmg:
        items.append((hp_cost, hp_dmg, "hero power"))
    best_dmg, best_set = 0, []
    for r in range(1, min(len(items), 6) + 1):
        for combo in itertools.combinations(items, r):
            cost = sum(c for c, _, _ in combo)
            dmg = sum(d for _, d, _ in combo)
            if cost <= mana and dmg > best_dmg:
                best_dmg, best_set = dmg, [n for _, _, n in combo]
    total = board["damage"] + best_dmg
    secrets = len(them.get("secrets", []))
    return {"need": need, "board": board["damage"], "board_plan": board["plan"], "burn": best_dmg, "burn_cards": best_set,
            "total": total, "lethal": total >= need > 0, "board_lethal": board["damage"] >= need > 0,
            "warning": f"opponent has {secrets} secret{'s' if secrets != 1 else ''}" if secrets else ""}


def trades(snap: dict) -> list[dict]:
    """For each attacker and enemy minion it may hit: the outcome, best first.
    good = kills and survives; even = both die; chump = dies without killing."""
    out = []
    them = {m["id"]: m for m in snap.get("them", {}).get("board", [])}
    for a in attackers(snap):
        if a.get("name") == "your hero":
            continue
        for m in them.values():
            label_ok = any(m["name"] in t for t in a["targets"])
            if not label_ok:
                continue
            f = fight(a, m)
            kind = "good" if f["kills"] and f["survives"] else "even" if f["kills"] else "free hit" if f["survives"] else "bad"
            value = (m.get("attack", 0) + m.get("health", 0)) - (0 if f["survives"] else a.get("attack", 0) + a.get("health", 0))
            out.append({"attacker": a["name"], "attacker_id": a["id"], "target": m["name"], "target_id": m["id"],
                        "result": kind, "value": value})
    rank = {"good": 0, "even": 1, "free hit": 2, "bad": 3}
    out.sort(key=lambda t: (rank[t["result"]], -t["value"]))
    return out


def their_swing(snap: dict) -> dict:
    """What the opponent's current board can hit me for next turn (if nothing changes), against my Taunts."""
    them, me = snap.get("them", {}), snap.get("me", {})
    units = [m for m in them.get("board", []) if m.get("attack", 0) > 0 and not (set(m.get("flags") or []) & {"Frozen", "Dormant", "Can't attack"})]
    dmg = 0
    for m in units:
        hits = 2 if "Windfury" in (m.get("flags") or []) else 1
        dmg += m["attack"] * hits
    weapon = them.get("weapon")
    if weapon:
        dmg += weapon.get("attack", 0)
    # Their hero power, if it hits face (Steady Shot, Fireblast, ...): they'll have mana for it next turn.
    hp = them.get("hero_power") or {}
    m = DMG_RE.search(hp.get("text", "") or "")
    hp_dmg = int(m.group(1)) if m else HERO_POWER_FACE.get(them.get("class", ""), 0)
    my_hp = me.get("health", 0) + me.get("armor", 0)
    taunts = [x for x in me.get("board", []) if "Taunt" in (x.get("flags") or [])]
    total = dmg + hp_dmg
    return {"damage": total, "board": dmg, "hero_power": hp_dmg, "my_health": my_hp, "taunts": len(taunts),
            "danger": total >= my_hp and not taunts, "close": total >= my_hp - 4 and not taunts}


def quick_read(snap: dict) -> dict:
    """Everything above in one dict, plus short sentences for the panel."""
    if not snap or not snap.get("me"):
        return {}
    out = {"lethal": lethal(snap), "trades": trades(snap)[:8], "swing": their_swing(snap)}
    notes = []
    L = out["lethal"]
    if snap.get("current") == "me":
        if L["board_lethal"]:
            notes.append(f"LETHAL on board: {L['board']} damage vs {L['need']} — " + "; ".join(L["board_plan"]))
        elif L["lethal"]:
            notes.append(f"Possible LETHAL: board {L['board']} + {', '.join(L['burn_cards'])} {L['burn']} = {L['total']} vs {L['need']}")
        elif L["need"] and L["total"] >= L["need"] - 3 and L["total"]:
            notes.append(f"Close to lethal: {L['total']} of {L['need']} damage available")
        if L["warning"] and (L["lethal"] or L["board_lethal"]):
            notes.append(f"Careful: {L['warning']}")
    S = out["swing"]
    if S["danger"]:
        notes.append(f"DANGER: their board{' + hero power' if S['hero_power'] else ''} hits for {S['damage']} and you have "
                     f"{S['my_health']} with no Taunt: prioritise survival (Taunt, removal, healing) over damage")
    elif S["close"]:
        notes.append(f"Their board{' + hero power' if S['hero_power'] else ''} hits for {S['damage']} of your {S['my_health']}: "
                     "keep a Taunt or clear their attackers")
    good = [t for t in out["trades"] if t["result"] == "good"]
    if good and snap.get("current") == "me":
        notes.append("Free trades: " + "; ".join(f"{t['attacker']} into {t['target']}" for t in good[:3]))
    out["notes"] = notes
    return out


PLAY_RE = re.compile(r"^(?:play|cast|use|equip)\s+(?:the\s+)?(.+?)(?:\s+(?:on|at|targeting|into|to|with|,|→|->)\b.*)?$", re.I)


def check_plan(snap: dict, steps: list[str], do: str = "") -> list[str]:
    """Problems with a turn plan that the game state proves: it spends more mana than you have, plays a card you
    don't hold (or more copies than you hold), or attacks with something that can't attack. [] if none found."""
    me = snap.get("me", {})
    if snap.get("current") != "me" or snap.get("choice"):
        return []
    hand = [c for c in me.get("hand", []) if c.get("name")]
    avail = (me.get("mana") or {}).get("available", 0)
    actions = snap.get("actions", [])
    can_attack = {a["name"].lower() for a in actions if a["kind"] == "attack"}
    issues = []
    spent = 0
    left = {}
    for c in hand:
        left[c["name"].lower()] = left.get(c["name"].lower(), 0) + 1
    costs = {c["name"].lower(): c.get("cost", 0) for c in hand}
    hp = me.get("hero_power") or {}
    for st in steps or ([do] if do else []):
        s = st.strip().rstrip(".")
        low = s.lower()
        if low.startswith(("attack", "end turn", "don't", "do not", "keep", "pick", "hold")):
            if low.startswith("attack"):
                m = re.search(r"\bwith (?:your |their )?(.+?)(?:\s*\(.*\))?$", s, re.I)
                who = (m.group(1) if m else "").lower().strip()
                board = {b["name"].lower() for b in me.get("board", []) if b.get("name")}
                on_board = who in board or any(who in b or b in who for b in board)
                # Only judge minions already on the board: ones played earlier in the plan (Rush) or generated
                # mid-turn can't be checked from here.
                if who and on_board and not any(who in x or x in who for x in can_attack) and "hero" not in who:
                    issues.append(f"'{s}': {m.group(1)} can't attack this turn")
            continue
        if hp.get("name") and hp["name"].lower() in low and not any(n in low for n in costs):
            spent += hp.get("cost", 2)
            continue
        m = PLAY_RE.match(s)
        if not m:
            continue
        name = m.group(1).strip().lower()
        hit = next((n for n in sorted(costs, key=len, reverse=True) if n in name or name in n), None)
        if hit is None:
            continue  # might be a card generated mid-turn; can't judge
        if left.get(hit, 0) <= 0:
            issues.append(f"'{s}': you don't have another {hit.title()} in hand")
            continue
        left[hit] -= 1
        spent += costs[hit]
    if spent > avail:
        issues.append(f"the plan costs {spent} mana but you have {avail}")
    return issues
