"""Turn the parsed game into plain data for the panel and the AI: both heroes, hands, boards, mana,
secrets, what's been played, and the decision the game is waiting on.

All numbers come from the game's own tags (ATK, HEALTH, DAMAGE, COST), so buffs, auras and cost
changes are already included; nothing is added on top."""
from __future__ import annotations

from . import modes
from .cards import CardDB, clean_text
from .power import Entity, Game

MINION_FLAGS = ("TAUNT", "DIVINE_SHIELD", "CHARGE", "RUSH", "WINDFURY", "MEGA_WINDFURY", "STEALTH", "POISONOUS",
                "VENOMOUS", "LIFESTEAL", "REBORN", "ELUSIVE", "FROZEN", "IMMUNE", "DORMANT", "SILENCED",
                "CANT_ATTACK", "DEATHRATTLE", "TRIGGER_VISUAL", "SPELLPOWER", "UNTOUCHABLE")
FLAG_NAMES = {"MEGA_WINDFURY": "Mega-Windfury", "DIVINE_SHIELD": "Divine Shield", "CANT_ATTACK": "Can't attack",
              "TRIGGER_VISUAL": "Trigger", "SPELLPOWER": "Spell Damage"}

CLASS_NAMES = {"DEATHKNIGHT": "Death Knight", "DEMONHUNTER": "Demon Hunter", "DRUID": "Druid", "HUNTER": "Hunter",
               "MAGE": "Mage", "PALADIN": "Paladin", "PRIEST": "Priest", "ROGUE": "Rogue", "SHAMAN": "Shaman",
               "WARLOCK": "Warlock", "WARRIOR": "Warrior", "NEUTRAL": "Neutral"}


def flag_name(tag: str) -> str:
    return FLAG_NAMES.get(tag, tag.replace("_", " ").title())


class Snapshotter:
    def __init__(self, db: CardDB):
        self.db = db

    # ---- single entities ------------------------------------------------------------------------
    def card(self, g: Game, ent: Entity, playable: dict | None = None) -> dict:
        c = self.db.get(ent.card_id)
        d = {"id": ent.id, "card_id": ent.card_id, "name": c.get("name") or ent.name or ("?" if not ent.card_id else ent.card_id),
             "type": ent.cardtype or c.get("type", ""), "cost": ent.get("COST", c.get("cost", 0))}
        if not ent.card_id:
            d["name"] = "hidden card"
            d["hidden"] = True
            for t in ("CREATOR", "DISPLAYED_CREATOR"):
                cr = g.e(ent.get(t) or None)
                if cr and cr.card_id:
                    d["created_by"] = self.db.name(cr.card_id)
                    d["created_by_id"] = cr.card_id
                    break
            return d
        if d["type"] in ("MINION", "HERO", "WEAPON", "LOCATION"):
            atk = ent.get("ATK", c.get("attack", 0))
            hp = ent.get("HEALTH", c.get("health", 0)) if d["type"] != "WEAPON" else ent.get("DURABILITY", c.get("durability", 0))
            dmg = ent.get("DAMAGE", 0)
            d.update(attack=atk, health=hp - dmg, max_health=hp)
        text = clean_text(c.get("text"))
        if text:
            d["text"] = text
        flags = [flag_name(t) for t in MINION_FLAGS if ent.get(t)]
        if flags:
            d["flags"] = flags
        if c.get("cardClass"):
            d["class"] = CLASS_NAMES.get(c["cardClass"], c["cardClass"].title())
        if c.get("race") or c.get("races"):
            d["tribe"] = "/".join(r.title() for r in (c.get("races") or [c.get("race")]))
        if c.get("spellSchool"):
            d["school"] = c["spellSchool"].title()
        if playable is not None and ent.id in playable:
            d["playable"] = playable[ent.id]
        for t in ("CREATOR", "DISPLAYED_CREATOR"):
            cr = g.e(ent.get(t) or None)
            if cr and cr.card_id and cr.card_id != ent.card_id:
                d["created_by"] = self.db.name(cr.card_id)
                d["created_by_id"] = cr.card_id
                break
        return d

    # ---- one side -------------------------------------------------------------------------------
    def side(self, g: Game, pid: int | None, playable: dict, mine: bool) -> dict:
        if pid is None:
            return {}
        hero = g.hero(pid)
        hc = self.db.get(hero.card_id) if hero else {}
        # A neutral hero card (Deathwing, Worldbreaker) has no class in the card data; the hero entity's
        # CLASS tag keeps the player's real class.
        cc = hc.get("cardClass") if hc.get("cardClass") not in (None, "", "NEUTRAL") else \
            (str(hero.get("CLASS", "")) if hero and hero.get("CLASS") else hc.get("cardClass"))
        out = {"player": pid, "name": g.names.get(pid, ""), "ai": g.account_lo.get(pid) == 0,
               "class": CLASS_NAMES.get(cc or "", (cc or "").title()),
               "hero_name": hc.get("name", ""), "mana": g.mana(pid)}
        if hero:
            hp = hero.get("HEALTH", 30)
            out.update(hero_id=hero.id, health=hp - hero.get("DAMAGE", 0), max_health=hp, armor=hero.get("ARMOR", 0),
                       attack=hero.get("ATK", 0), hero_flags=[flag_name(t) for t in ("IMMUNE", "FROZEN", "STEALTH") if hero.get(t)])
        hp_ent = g.hero_power(pid)
        if hp_ent:
            out["hero_power"] = {**self.card(g, hp_ent, playable), "used": bool(hp_ent.get("EXHAUSTED"))}
        w = g.weapon(pid)
        if w:
            out["weapon"] = self.card(g, w, playable)
        out["board"] = [self.card(g, m, playable) for m in g.minions(pid)]
        for m, ent in zip(out["board"], g.minions(pid)):
            # "Can't attack this turn" only matters for your own minions on your turn.
            m["exhausted"] = mine and bool(ent.get("EXHAUSTED")) and not ent.get("CHARGE")
            m["attacks_this_turn"] = ent.get("NUM_ATTACKS_THIS_TURN", 0)
        out["locations"] = [self.card(g, x, playable) for x in g.locations(pid)]
        hand = g.zone(pid, "HAND")
        out["hand_count"] = len(hand)
        out["deck_count"] = len(g.zone(pid, "DECK"))
        secrets = g.zone(pid, "SECRET")
        if mine:
            out["hand"] = [self.card(g, x, playable) for x in hand]
            out["secrets"] = [self.card(g, x) for x in secrets]
        else:
            # The opponent's hand: hidden, but how long each card has been held and what created it are known.
            out["hand"] = []
            for x in hand:
                d = self.card(g, x)
                if d.get("hidden"):
                    d["held_since_turn"] = x.get("TURN_IN_HAND", 0) or None
                out["hand"].append(d)
            out["secrets"] = [{"id": x.id, "name": self.db.name(x.card_id) if x.card_id else
                               ("Quest" if x.get("QUEST") else "secret"),
                               "class": CLASS_NAMES.get(x.get("CLASS", ""), "")} for x in secrets]
        pe = g.player_entity(pid)
        out["fatigue"] = int(pe.get("FATIGUE", 0) or 0) if pe else 0
        out["heralds"] = int(pe.get("HERALD_COLOSSAL_AMOUNT", 0) or 0) if pe else 0
        return out

    # ---- the decision -----------------------------------------------------------------------------
    def playable(self, g: Game) -> dict[int, dict]:
        """entity id -> {targets: [...]} for everything the game says can be done right now."""
        out: dict[int, dict] = {}
        for o in g.options:
            if o.type != "POWER" or o.entity is None or not o.ok:
                continue
            tg = [t.entity for t in o.targets if t.error in ("NONE", "")]
            subs = [{"id": s.entity, "name": self.db.name(g.e(s.entity).card_id if g.e(s.entity) else ""),
                     "targets": [t.entity for t in s.targets if t.error in ("NONE", "")]}
                    for s in o.sub if s.ok]
            out[o.entity] = {"targets": tg, **({"choose_one": subs} if subs else {})}
        return out

    def actions(self, g: Game, playable: dict) -> list[dict]:
        """The option list in words: play X (targets...), attack with Y (targets...), hero power, end turn."""
        out = []
        me = g.me
        for eid, info in playable.items():
            ent = g.e(eid)
            if ent is None:
                continue
            name = self.db.name(ent.card_id, ent.name)
            if ent.zone == "HAND":
                kind = "play"
            elif ent.cardtype == "HERO_POWER":
                kind = "hero power"
            elif ent.cardtype == "LOCATION":
                kind = "use location"
            elif ent.zone == "PLAY" and ent.cardtype in ("MINION", "HERO"):
                kind = "attack"
            else:
                kind = "use"
            targets = [self.label(g, t, me) for t in info["targets"]]
            a = {"kind": kind, "id": eid, "name": name, "targets": targets}
            if info.get("choose_one"):
                a["choose_one"] = [{"name": s["name"], "targets": [self.label(g, t, me) for t in s["targets"]]}
                                   for s in info["choose_one"]]
            out.append(a)
        order = {"play": 0, "use location": 1, "hero power": 2, "attack": 3, "use": 4}
        out.sort(key=lambda a: (order.get(a["kind"], 9), a["id"]))
        return out

    def label(self, g: Game, eid: int, me: int | None) -> str:
        ent = g.e(eid)
        if ent is None:
            return str(eid)
        side = "your" if ent.controller == me else "enemy"
        if ent.cardtype == "HERO":
            return f"{side} hero"
        name = self.db.name(ent.card_id, ent.name)
        if ent.cardtype == "MINION" and ent.zone == "PLAY":
            atk, hp = ent.get("ATK", 0), ent.get("HEALTH", 0) - ent.get("DAMAGE", 0)
            return f"{side} {name} {atk}/{hp} (#{ent.pos})"
        return f"{side} {name}"

    def choice(self, g: Game) -> dict | None:
        ch = g.choice
        if ch is None or (ch.player and ch.player != g.me):
            return None
        src = g.e(ch.source)
        return {"id": ch.id, "type": ch.type, "min": ch.count_min, "max": ch.count_max,
                "source": self.db.name(src.card_id) if src and src.card_id else "",
                "cards": [self.card(g, g.e(e)) for e in ch.entities if g.e(e)]}

    # ---- history --------------------------------------------------------------------------------
    def played(self, g: Game, pid: int | None) -> list[dict]:
        """Cards a player has played (from hand), in order, with the turn."""
        out = []
        for p in g.plays:
            if p.player == pid and p.kind == "PLAY":
                # The opponent's card is usually revealed just after its PLAY block starts: look it up now.
                cid = p.card_id or (g.e(p.entity).card_id if g.e(p.entity) else "")
                out.append({"turn": (p.turn + 1) // 2, "name": self.db.name(cid) if cid else "?", "card_id": cid})
        return out

    def timeline(self, g: Game) -> list[dict]:
        """Every card played, attack and hero power, in order: {round, who, kind, name, card_id, target}."""
        me = g.me
        out = []
        for p in g.plays:
            ent = g.e(p.entity)
            if ent is None:
                continue
            kind = {"PLAY": "play", "ATTACK": "attack"}.get(p.kind)
            if p.kind == "POWER":
                if ent.cardtype == "HERO_POWER":
                    kind = "hero power"
                elif ent.cardtype == "LOCATION":
                    kind = "location"
            if kind is None:
                continue
            cid = p.card_id or ent.card_id
            tgt = g.e(p.target) if p.target else None
            tname = ""
            if tgt is not None:
                if tgt.cardtype == "HERO":
                    tname = "your hero" if tgt.controller == me else "their hero"
                else:
                    tname = self.db.name(tgt.card_id or p.target_card, tgt.name) if (tgt.card_id or p.target_card) else ""
            out.append({"round": (p.turn + 1) // 2, "turn": p.turn, "who": "me" if p.player == me else "them", "kind": kind,
                        "name": self.db.name(cid, ent.name) if cid else "?", "card_id": cid, "target": tname})
        return out

    # ---- whole game -----------------------------------------------------------------------------
    def snapshot(self, g: Game) -> dict:
        me, them = g.me, g.them
        playable = self.playable(g)
        cur = g.current_player()
        # TURN counts both players' turns (1 = first player's turn 1, 2 = second player's turn 1, ...).
        s = {"turn": g.turn, "round": (g.turn + 1) // 2,
             "step": g.step, "current": "me" if cur == me else ("them" if cur == them else ""),
             "game_type": g.meta.get("GameType", ""), "format": g.meta.get("FormatType", ""),
             "mode": modes.label(g.meta.get("GameType"), g.meta.get("FormatType")),
             "mode_kind": modes.kind(g.meta.get("GameType")),
             "first": "me" if self._first(g) == me else ("them" if self._first(g) == them else ""),
             "me": self.side(g, me, playable, True), "them": self.side(g, them, playable, False),
             "actions": self.actions(g, playable) if cur == me else [],
             "can_end_turn": any(o.type == "END_TURN" for o in g.options) and cur == me,
             "choice": self.choice(g), "options_id": g.options_id,
             "played": {"me": self.played(g, me), "them": self.played(g, them)},
             "over": g.over, "result": g.result(me) if g.over else ""}
        return s

    @staticmethod
    def _first(g: Game) -> int | None:
        for pid, eid in g.players.items():
            ent = g.e(eid)
            if ent and ent.get("FIRST_PLAYER"):
                return pid
        return None
