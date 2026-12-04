"""Tests: python3 -m unittest discover -s tests"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hearthai import analysis, deckcode, prompts  # noqa: E402
from hearthai.cards import CardDB, clean_text  # noqa: E402
from hearthai.decks import DecksParser  # noqa: E402
from hearthai.power import PowerParser, parse_file  # noqa: E402
from hearthai.snapshot import Snapshotter  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
SYN = FIX / "synthetic_game.log"

# A tiny card set so tests don't need the 10 MB download.
CARDS = [
    {"id": "CORE_CS2_029", "dbfId": 69501, "name": "Fireball", "cost": 4, "type": "SPELL", "cardClass": "MAGE", "text": "Deal $6 damage.", "collectible": True, "set": "CORE", "rarity": "COMMON"},
    {"id": "CORE_CS2_120", "dbfId": 69580, "name": "River Crocolisk", "cost": 2, "type": "MINION", "attack": 2, "health": 3, "cardClass": "NEUTRAL", "collectible": True, "set": "CORE", "rarity": "COMMON"},
    {"id": "CORE_CS2_023", "dbfId": 69489, "name": "Arcane Intellect", "cost": 3, "type": "SPELL", "cardClass": "MAGE", "text": "Draw 2 cards.", "collectible": True, "set": "CORE", "rarity": "COMMON"},
    {"id": "CORE_CS2_172", "dbfId": 69620, "name": "Bloodfen Raptor", "cost": 2, "type": "MINION", "attack": 3, "health": 2, "cardClass": "NEUTRAL", "collectible": True, "set": "CORE", "rarity": "COMMON"},
    {"id": "HERO_08", "dbfId": 637, "name": "Jaina Proudmoore", "type": "HERO", "cardClass": "MAGE", "health": 30},
    {"id": "HERO_08bp", "dbfId": 807, "name": "Fireblast", "cost": 2, "type": "HERO_POWER", "cardClass": "MAGE", "text": "<b>Hero Power</b>\nDeal $1 damage."},
    {"id": "HERO_01", "dbfId": 7, "name": "Garrosh Hellscream", "type": "HERO", "cardClass": "WARRIOR", "health": 30},
    {"id": "HERO_01bp", "dbfId": 725, "name": "Armor Up!", "cost": 2, "type": "HERO_POWER", "cardClass": "WARRIOR", "text": "<b>Hero Power</b>\nGain $d2 Armor."},
]


def test_db() -> CardDB:
    import json
    d = Path(tempfile.mkdtemp()) / "cards.json"
    d.write_text(json.dumps(CARDS))
    return CardDB(d)


def live(game):
    """The fixture ends the game; reopen it to look at the mid-game state."""
    game.ended = ""
    game.game_entity.tags["STATE"] = "RUNNING"
    return game


class PowerTests(unittest.TestCase):
    def setUp(self):
        self.p = parse_file(SYN)
        self.g = self.p.games[-1]

    def test_parses_without_errors(self):
        self.assertEqual(self.p.errors, 0)
        self.assertEqual(len(self.p.games), 1)

    def test_players_and_names(self):
        g = self.g
        self.assertEqual(g.me, 1)
        self.assertEqual(g.them, 2)
        # The opponent shows as UNKNOWN HUMAN PLAYER at first; the first TAG_CHANGE with a new name is theirs.
        self.assertEqual(g.names, {1: "Alice#1111", 2: "Bob#2222"})
        self.assertEqual(g.meta["FormatType"], "FT_STANDARD")

    def test_zones_and_reveals(self):
        g = self.g
        self.assertEqual([e.card_id for e in g.zone(1, "HAND")], ["CORE_CS2_029", "CORE_CS2_023"])
        self.assertEqual([e.card_id for e in g.minions(1)], ["CORE_CS2_120"])
        self.assertEqual([(e.card_id, e.get("ATK"), e.get("HEALTH")) for e in g.minions(2)], [("CORE_CS2_172", 3, 2)])
        self.assertEqual(len(g.zone(2, "HAND")), 4)
        self.assertEqual(g.mana(1)["used"], 2)

    def test_options(self):
        g = self.g
        self.assertEqual([o.type for o in g.options], ["END_TURN", "POWER", "POWER", "POWER"])
        self.assertFalse(g.options[1].ok)          # Fireball: not enough mana
        self.assertEqual([t.entity for t in g.options[3].targets], [40, 66])

    def test_mulligan_and_result(self):
        g = self.g
        self.assertEqual(g.mulligan[1], [4, 5, 6])
        self.assertEqual(g.mulligan_kept[1], [5, 6])
        self.assertEqual(g.result(1), "WON")
        self.assertTrue(g.over)
        self.assertEqual([(p.kind, p.card_id) for p in g.plays], [("PLAY", "CORE_CS2_120")])

    def test_bad_line_does_not_stop_parser(self):
        p = PowerParser()
        p.feed("D 10:00:00.0 GameState.DebugPrintPower() - CREATE_GAME")
        p.feed("D 10:00:00.0 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=x CardID=")  # bad id
        p.feed("D 10:00:00.0 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=TURN value=2 ")
        self.assertEqual(p.game.turn, 2)

    def test_events(self):
        seen = []
        p = PowerParser(lambda kind, g, d=None: seen.append(kind))
        for line in SYN.read_text().splitlines():
            p.feed(line)
        for k in ("game_start", "choice", "chosen", "options", "turn", "play", "game_end"):
            self.assertIn(k, seen)

    def test_power_task_list_ignored(self):
        p = PowerParser()
        p.feed("D 10:00:00.0 GameState.DebugPrintPower() - CREATE_GAME")
        p.feed("D 10:00:00.0 PowerTaskList.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=TURN value=9 ")
        self.assertEqual(p.game.turn, 0)


REAL = FIX / "real_ranked_shaman.log"


@unittest.skipUnless(REAL.is_file(), "real game log not present (git-ignored, has player names)")
class RealGameTests(unittest.TestCase):
    """A real ranked game (2026-12-02). The option lists name the opponent's hero and hero power too
    (error=REQ_YOUR_TURN); that once flipped who HearthAI thought was playing."""

    def test_me_stays_me(self):
        p = PowerParser()
        lines = REAL.read_text(encoding="utf-8", errors="replace").splitlines()
        checked = 0
        for i, line in enumerate(lines):
            p.feed(line)
            if "DebugPrintOptions" in line and (i + 1 == len(lines) or "DebugPrintOptions" not in lines[i + 1]):
                checked += 1
                self.assertEqual(p.game.me, 1, f"line {i}")
        self.assertGreater(checked, 20)
        self.assertEqual(p.errors, 0)

    def test_opponent_plays_are_named(self):
        p = parse_file(REAL)
        s = Snapshotter(CardDB()).snapshot(p.games[-1])
        names = [x["name"] for x in s["played"]["them"]]
        self.assertTrue(names)
        self.assertNotIn("?", names)


def make_app():
    from hearthai.app import App, DEFAULTS
    from hearthai.store import Store
    import copy
    tmp = Path(tempfile.mkdtemp())
    cfg = copy.deepcopy(DEFAULTS)
    cfg["provider"] = "none"
    cfg["knowledge_dir"] = str(tmp / "k")
    app = App(cfg, log_dir=tmp, store=Store(tmp / "t.db"), db=test_db())
    app.catching_up = False
    return app


def half_game() -> PowerParser:
    """The synthetic game cut off after its first turn plan (as if Hearthstone closed mid-game)."""
    pp = PowerParser()
    lines = SYN.read_text().splitlines()
    for line in lines[: len(lines) * 2 // 3]:
        pp.feed(line)
    assert pp.game is not None and not pp.game.over
    return pp


class InterruptTests(unittest.TestCase):
    def test_closed_mid_game_is_saved_unfinished(self):
        app = make_app()
        app.power = half_game()
        app.fixed_dir = None          # interruption checks are off when replaying a fixed folder
        app.last_power = 0
        app._hs = (9e18, None)        # Hearthstone isn't running
        app.refresh(advise=False)
        app._check_interrupted()
        self.assertTrue(app.interrupted)
        self.assertEqual(app.state["status"], "interrupted")
        rows = app.store.games()
        self.assertEqual([r["result"] for r in rows], ["UNFINISHED"])
        self.assertNotIn(rows[0]["result"], ("WON", "LOST"))

    def test_reconnect_joins_the_cut_off_game(self):
        app = make_app()
        cut = half_game().game
        app.session_name = "Hearthstone_A"
        app.power = PowerParser()
        app.power.game = cut
        app._on_reset(Path("Hearthstone_B"))      # Hearthstone restarted mid-game
        self.assertEqual(app.store.games()[0]["result"], "UNFINISHED")
        again = parse_file(SYN).games[-1]          # the reconnect: same players, finished this time
        again.reconnected = True
        again.started = "23:59:59.0000000"
        app._save_game(again, session="Hearthstone_B")
        rows = app.store.games()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key"], f"Hearthstone_A/{cut.started}")
        self.assertEqual(rows[0]["result"], "WON")

    def test_chained_picks(self):
        app = make_app()
        g = live(parse_file(SYN).games[-1])
        app.power.game = g
        snap = app.snap.snapshot(g)
        jobs = []
        app.submit = lambda job: jobs.append(job)
        cards = [{"name": n, "card_id": ""} for n in ("Dragon's Reign", "Topple", "Raze", "Enthrall")]
        for i, n in enumerate((4, 3, 1)):
            snap["choice"] = {"type": "GENERAL", "id": 10 + i, "source": "Deathwing, Worldbreaker", "cards": cards[4 - n:],
                              "min": 1, "max": 1}
            app.maybe_advise(g, snap, {}, None)
        self.assertEqual(len(jobs), 2)
        self.assertIn("you already picked Dragon's Reign", jobs[1].prompt)
        self.assertEqual(app.advice["provider"], "rules (no AI call)")   # one option left: no AI call
        self.assertIn("Enthrall", app.advice["answer"]["do"])

    def test_neutral_hero_card_keeps_class(self):
        db = test_db()
        db.by_id["CATA_190h"] = {"id": "CATA_190h", "name": "Deathwing, Worldbreaker", "type": "HERO", "cardClass": None}
        g = live(parse_file(SYN).games[-1])
        hero = g.hero(g.me)
        hero.card_id = "CATA_190h"
        hero.tags["CLASS"] = "MAGE"
        self.assertEqual(Snapshotter(db).snapshot(g)["me"]["class"], "Mage")


class ModeTests(unittest.TestCase):
    def test_labels_and_meta(self):
        from hearthai import modes
        self.assertEqual(modes.label("GT_RANKED", "FT_WILD"), "Ranked Wild")
        self.assertEqual(modes.label("GT_ARENA", "FT_WILD"), "Arena")
        self.assertEqual(modes.label("GT_BATTLEGROUNDS_DUO", "FT_WILD"), "Battlegrounds Duos")
        self.assertEqual(modes.meta_format("GT_CASUAL", "FT_STANDARD"), "Standard")
        self.assertIsNone(modes.meta_format("GT_ARENA", "FT_WILD"))
        self.assertIsNone(modes.meta_format("GT_RANKED", "FT_TWIST"))
        self.assertFalse(modes.supported("GT_MERCENARIES_PVP"))
        self.assertTrue(modes.supported("GT_TAVERNBRAWL"))
        self.assertIn("Twist", modes.rules("GT_RANKED", "FT_TWIST"))

    def _game(self, game_type):
        pp = PowerParser()
        for line in SYN.read_text().splitlines():
            pp.feed(line.replace("GameType=GT_RANKED", f"GameType={game_type}"))
        return live(pp.games[-1])

    def test_arena_game_is_read_with_its_rules(self):
        app = make_app()
        app.power.game = self._game("GT_ARENA")
        app.refresh(advise=False)
        snap = app.state["snapshot"]
        self.assertEqual(app.state["status"], "game")
        self.assertEqual(snap["mode"], "Arena")
        self.assertIn("MODE: Arena", prompts.game_prompt(snap, {}))

    def test_battlegrounds_is_not_read_as_a_normal_game(self):
        app = make_app()
        g = self._game("GT_BATTLEGROUNDS")
        app.power.game = g
        jobs = []
        app.submit = lambda job: jobs.append(job)
        app.refresh(advise=True)
        self.assertEqual(app.state["status"], "unsupported")
        self.assertEqual(app.state["snapshot"]["mode"], "Battlegrounds")
        g.ended = "complete"
        app._save_game(g)
        self.assertEqual(app.store.games(), [])
        self.assertEqual(jobs, [])

    def test_tracker_ignores_another_deck(self):
        app = make_app()
        g = live(parse_file(SYN).games[-1])
        mine = deckcode.encode(deckcode.Deck(heroes=[637], cards={69501: 2, 69580: 2, 69489: 2, 69620: 24}))
        other = deckcode.encode(deckcode.Deck(heroes=[637], cards={69620: 30}))   # same class, other cards (an Arena deck)
        self.assertIsNotNone(app.deck_tracker(g, {"name": "Mine", "code": mine}))
        self.assertIsNone(app.deck_tracker(g, {"name": "Other", "code": other}))

    def test_opponent_hand_hold_times(self):
        g = live(parse_file(SYN).games[-1])
        hand = Snapshotter(test_db()).snapshot(g)["them"]["hand"]
        self.assertTrue(hand and all(c.get("held_since_turn") for c in hand if c.get("hidden")))


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.db = test_db()
        self.g = live(parse_file(SYN).games[-1])
        self.s = Snapshotter(self.db).snapshot(self.g)

    def test_sides(self):
        s = self.s
        self.assertEqual(s["me"]["class"], "Mage")
        self.assertEqual(s["them"]["class"], "Warrior")
        self.assertEqual(s["me"]["health"], 30)
        self.assertEqual(s["round"], 2)
        self.assertEqual(s["current"], "me")
        self.assertEqual(s["me"]["hero_power"]["text"], "Deal 1 damage.")

    def test_actions_only_legal(self):
        names = [(a["kind"], a["name"]) for a in self.s["actions"]]
        self.assertNotIn(("play", "Fireball"), names)
        self.assertIn(("hero power", "Fireblast"), names)

    def test_prompt(self):
        read = analysis.quick_read(self.s)
        text = prompts.game_prompt(self.s, read)
        self.assertIn("YOUR HAND: Fireball (4 mana, spell): Deal 6 damage.", text)
        self.assertIn("hero power Fireblast → any enemy minion or the enemy hero", text)
        self.assertIn("Hand: 4 cards: held since the start x4. Deck: 25", text)
        self.assertNotIn("Fireball →", text)


def unit(name, atk, hp, flags=(), uid=1, **kw):
    return {"id": uid, "name": name, "attack": atk, "health": hp, "flags": list(flags), "type": "MINION", **kw}


class AnalysisTests(unittest.TestCase):
    def snap(self, mine, theirs, their_hp=30, armor=0, hand=(), mana=0, extra_targets=None):
        actions = []
        for m in mine:
            tg = [f"enemy {t['name']} {t['attack']}/{t['health']} (#1)" for t in theirs]
            if not any("Taunt" in t["flags"] for t in theirs):
                tg.append("enemy hero")
            actions.append({"kind": "attack", "id": m["id"], "name": m["name"], "targets": tg})
        return {"current": "me", "actions": actions,
                "me": {"board": mine, "hand": list(hand), "mana": {"available": mana}, "health": 30, "hero_id": 100},
                "them": {"board": theirs, "health": their_hp, "armor": armor, "hero_id": 200, "secrets": []}}

    def test_fight(self):
        self.assertEqual(analysis.fight(unit("A", 3, 3), unit("B", 2, 3)), {"kills": True, "survives": True})
        self.assertEqual(analysis.fight(unit("A", 3, 3), unit("B", 2, 3, ["Divine Shield"])), {"kills": False, "survives": True})
        self.assertEqual(analysis.fight(unit("A", 1, 5, ["Poisonous"]), unit("B", 9, 9)), {"kills": True, "survives": False})

    def test_board_lethal_no_taunt(self):
        s = self.snap([unit("A", 5, 1, uid=1), unit("B", 4, 1, ["Windfury"], uid=2)], [], their_hp=12)
        L = analysis.lethal(s)
        self.assertEqual(L["board"], 13)
        self.assertTrue(L["board_lethal"])

    def test_taunt_must_die_first(self):
        s = self.snap([unit("A", 3, 3, uid=1), unit("B", 6, 6, uid=2)], [unit("Wall", 0, 3, ["Taunt"], uid=9)], their_hp=6)
        r = analysis.board_face_damage(s)
        self.assertEqual(r["damage"], 6)        # A kills the Taunt, B goes face
        self.assertIn("A → Wall", r["plan"])

    def test_armor_counts(self):
        s = self.snap([unit("A", 5, 1)], [], their_hp=3, armor=3)
        self.assertFalse(analysis.lethal(s)["lethal"])

    def test_burn(self):
        burn = {"id": 50, "name": "Fireball", "cost": 4, "type": "SPELL", "text": "Deal 6 damage.", "playable": {"targets": [200]}}
        s = self.snap([unit("A", 2, 2)], [], their_hp=8, hand=[burn], mana=4)
        L = analysis.lethal(s)
        self.assertEqual(L["burn"], 6)
        self.assertTrue(L["lethal"])

    def test_swing_danger(self):
        s = self.snap([], [unit("Big", 10, 10)])
        s["me"]["health"] = 8
        self.assertTrue(analysis.their_swing(s)["danger"])


class DeckTests(unittest.TestCase):
    CODE = "AAECAaoIBPmfBNC/B4LUB5vUBw2vnwT9nwTmlgf1rAexsAe8sQePvgfDwAfGwAfJwAf3wAf2wQfm/QcAAA=="
    SB = "AAEBAZ8FCK8E1AXm5AXI+AWN/gXHpAbTqQbRvwYLyaAEy8QFuMUF2MYFuf4F+JUGzpwGtJ4G0KkG0akGm8sGAAED8rMGx6QG9bMGx6QG6N4Gx6QGAAA="

    def test_roundtrip(self):
        for code in (self.CODE, self.SB):
            d = deckcode.decode(code)
            self.assertEqual(d.size, 30)
            self.assertEqual(deckcode.encode(d), code)
        self.assertEqual(len(deckcode.decode(self.SB).sideboard), 3)

    def test_decks_log(self):
        got = {}
        p = DecksParser(lambda decks: got.setdefault("list", decks), lambda d, how: got.setdefault("queue", (d, how)))
        for line in ["I 23:40:13.3 Deck Contents Received:", "I 23:40:13.3 ### Ladder Ready Shaman",
                     "I 23:40:13.3 # Deck ID: 3377824573", f"I 23:40:13.3 {self.CODE}",
                     "I 23:41:00.1 Finding Game With Deck:", "I 23:41:00.1 ### Ladder Ready Shaman",
                     "I 23:41:00.1 # Deck ID: 3377824573", f"I 23:41:00.1 {self.CODE}"]:
            p.feed(line)
        self.assertEqual(got["list"][0]["name"], "Ladder Ready Shaman")
        self.assertEqual(got["queue"][0]["deck_id"], 3377824573)
        self.assertEqual(got["queue"][1], "Finding Game")


class TextTests(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(clean_text("<b>Taunt</b>\n<b>Battlecry:</b> Deal $3 damage."), "Taunt Battlecry: Deal 3 damage.")
        self.assertEqual(clean_text("<b>Hero Power</b>\nGain $d2 Armor."), "Gain 2 Armor.")
        self.assertEqual(clean_text("<b>Battlecry:</b>& Add 2 random Mage spells."), "Battlecry: Add 2 random Mage spells.")

    def test_parse_answer(self):
        a = prompts.parse_answer("DO: 1. Play Raptor 2. Fireblast their Wisp 3. End turn\nWHY: tempo.\nWATCH: Flamestrike.\nNEXT: Fireball.\nLEARN: trade first.")
        self.assertEqual(a["steps"], ["Play Raptor", "Fireblast their Wisp", "End turn"])
        self.assertEqual(a["learn"], "trade first.")


class AppTests(unittest.TestCase):
    def test_live_triggers(self):
        """Feeding the fixture line by line asks for mulligan advice, then a turn plan, and saves the game."""
        from hearthai.app import App, DEFAULTS
        from hearthai.store import Store
        import copy
        tmp = Path(tempfile.mkdtemp())
        cfg = copy.deepcopy(DEFAULTS)
        cfg["provider"] = "none"
        cfg["knowledge_dir"] = str(tmp / "k")
        app = App(cfg, log_dir=tmp, store=Store(tmp / "t.db"), db=test_db())
        app.catching_up = False
        jobs = []
        app.submit = lambda job: jobs.append(job)
        lines = SYN.read_text().splitlines()
        for i, line in enumerate(lines):
            app.power.feed(line)
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            # refresh when the next line starts a different kind of block (what the watcher sees at end of file)
            if "DebugPrintEntityChoices" in line and "EntitiesChosen" in nxt or "error=NONE errorParam=" in line and "BLOCK_START" in nxt:
                app.refresh()
        app.refresh()
        labels = [j.label for j in jobs]
        self.assertEqual(labels[0], "Mulligan")
        self.assertIn("Turn 2", labels)
        self.assertEqual(len(app.store.games()), 1)
        self.assertEqual(app.store.games()[0]["result"], "WON")


class FakeColl:
    def __init__(self, cards=None, dust=1000):
        self.cards = cards or {}
        self.dust = dust

    def owned(self, dbf):
        return sum(self.cards.get(int(dbf), {}).values())


class BuilderTests(unittest.TestCase):
    def setUp(self):
        from hearthai.library import Library
        self.db = test_db()
        self.coll = FakeColl({69501: {"normal": 2}, 69580: {"normal": 1, "golden": 1}})
        self.lib = Library(self.db, self.coll, ["CORE"])

    def test_analyze_missing_and_rules(self):
        deck = {"cls": "MAGE", "fmt": "Standard", "cards": {"69501": 2, "69580": 2, "69489": 3}}
        a = self.lib.analyze(deck)
        self.assertEqual(a["size"], 7)
        self.assertTrue(any("max 2" in i for i in a["issues"]))
        self.assertEqual([m["name"] for m in a["missing"]], ["Arcane Intellect"])
        self.assertEqual(a["dust"], 3 * 40)
        self.assertEqual(a["curve"][4], 2)

    def test_wrong_class(self):
        a = self.lib.analyze({"cls": "WARRIOR", "fmt": "Standard", "cards": {"69501": 1}})
        self.assertTrue(any("Mage card" in i for i in a["issues"]))

    def test_code_roundtrip(self):
        deck = {"cls": "MAGE", "fmt": "Standard", "cards": {"69501": 2, "69580": 1}}
        back = self.lib.from_code(self.lib.to_code(deck))
        self.assertEqual(back["cards"], {"69501": 2, "69580": 1})
        self.assertEqual(back["cls"], "MAGE")

    def test_search(self):
        r = self.lib.search({"cls": "MAGE", "fmt": "Standard", "owned": "yes"})
        self.assertEqual({c["name"] for c in r["cards"]}, {"Fireball", "River Crocolisk"})
        r = self.lib.search({"q": "draw", "fmt": "Standard"})
        self.assertEqual([c["name"] for c in r["cards"]], ["Arcane Intellect"])

    def test_parse_ai_deck(self):
        from hearthai import autobuild
        text = "NAME: Burn\nDECK:\n2 Fireball\n2x River Crocolisk\n1 Not A Card\nCRAFT: none\nDO: burn face"
        r = autobuild.parse(self.lib, text, "MAGE", "Standard")
        self.assertEqual(r["deck"]["name"], "Burn")
        self.assertEqual(r["deck"]["cards"], {"69501": 2, "69580": 2})
        self.assertIn("not a card: Not A Card", r["issues"])


class MetaTests(unittest.TestCase):
    def setUp(self):
        from hearthai.library import Library
        from hearthai.meta import Meta
        from hearthai.store import Store
        import time as _t
        self.store = Store(Path(tempfile.mkdtemp()) / "m.db")
        self.lib = Library(test_db(), FakeColl({69501: {"normal": 2}}, dust=100), ["CORE"])
        self.meta = Meta(self.store, self.lib)
        decks = [{"id": "a", "cls": "MAGE", "archetype": "Burn Mage", "games": 900, "win_rate": 56.0, "turns": 7,
                  "cards": {"69501": 2, "69489": 2}, "sideboard": []},
                 {"id": "b", "cls": "MAGE", "archetype": "Minion Mage", "games": 900, "win_rate": 52.0, "turns": 8,
                  "cards": {"69580": 2, "69620": 2}, "sideboard": []}]
        self.store.put("meta:Standard", {"at": _t.time(), "as_of": "now", "decks": decks})

    def test_price_and_view(self):
        v = self.meta.view("Standard")
        burn = next(g for g in v["archetypes"] if g["archetype"] == "Burn Mage")["best"]
        self.assertEqual(burn["dust"], 80)            # 2 Arcane Intellect (common)
        self.assertEqual(burn["owned_pct"], 50)
        self.assertTrue(burn["craftable"])

    def test_identify(self):
        r = self.meta.identify("MAGE", ["CORE_CS2_120", "CORE_CS2_172"])
        self.assertEqual(r["archetype"], "Minion Mage")
        self.assertIsNone(self.meta.identify("MAGE", ["CORE_CS2_120"]))   # one card is not enough

    def test_deck_export(self):
        d = self.meta.deck("Standard", "a")
        self.assertEqual(self.lib.from_code(d["code"])["cards"], {"69501": 2, "69489": 2})


class EconomyTests(unittest.TestCase):
    def test_quest_classes(self):
        from hearthai.economy import Economy
        self.assertEqual(Economy.quest_classes("Play 3 games as Demon Hunter, Paladin, or Warrior."),
                         ["DEMONHUNTER", "PALADIN", "WARRIOR"])
        self.assertEqual(Economy.quest_classes("Play 3 games as Hunter."), ["HUNTER"])

    def test_plan_lines_parse(self):
        a = prompts.parse_answer("DO: play ranked\nWHY: xp\nQUESTS: 1) a | 2) b\nGOLD: bank it\nNEXT: x\nWATCH: y")
        self.assertEqual(a["why"], "xp")
        self.assertEqual(a["quests"], "1) a | 2) b")
        self.assertEqual(a["gold"], "bank it")


class CollectionTests(unittest.TestCase):
    def test_diff_finds_pulls(self):
        from hearthai.collection import Collection
        from hearthai.store import Store
        tmp = Path(tempfile.mkdtemp())
        c = Collection(Store(tmp / "c.db"), test_db())
        new = c._diff({69501: {"normal": 1}}, {69501: {"normal": 2, "golden": 1}, 69620: {"normal": 1}})
        got = {(x["name"], x["kind"], x["count"], x["was_new"]) for x in new}
        self.assertEqual(got, {("Fireball", "normal", 1, False), ("Fireball", "golden", 1, False), ("Bloodfen Raptor", "normal", 1, True)})

    def test_dust_from_net_log(self):
        from hearthai.collection import read_dust
        d = Path(tempfile.mkdtemp())
        (d / "Net.log").write_text("D 1 Auth: secret\nD 2 Caching currency state: {\n  ArcaneDustBalance: 2630\n  BgTokenBalance: 2\n}\nD 3 x\n")
        self.assertEqual(read_dust(d), 2630)


class NightTests(unittest.TestCase):
    """2026-12-02 overnight: advice timing, keywords, plan checks, history."""

    def test_no_turn_advice_before_this_turns_options(self):
        g = parse_file(SYN).games[-1]
        self.assertEqual(g.options_turn, 3)       # the option list was printed during TURN 3

    def test_keywords_from_game_strings(self):
        from hearthai.keywords import parse_global
        d = Path(tempfile.mkdtemp()) / "GLOBAL.txt"
        d.write_text("TAG\tTEXT\tCOMMENT\nGLOBAL_KEYWORD_HERALD\tHerald\nGLOBAL_KEYWORD_HERALD_TEXT\tSummon your colossal's appendage.\n"
                     "GLOBAL_KEYWORD_HERALD_SHAMAN_TEXT\tSummon Al'Akir's appendage as a soldier.\n"
                     "GLOBAL_KEYWORD_TAUNT\tTaunt\nGLOBAL_KEYWORD_TAUNT_TEXT\tEnemies must attack this.\n")
        data = parse_global(d)
        self.assertIn("Herald", data)
        self.assertNotIn("Taunt", data)            # well known: not worth the tokens
        from hearthai.keywords import Keywords
        k = Keywords.__new__(Keywords)
        k.data, k._re = data, None
        self.assertIn("Al'Akir", k.explain("Battlecry: Herald.", "Shaman"))
        self.assertEqual(k.explain("Deal 3 damage.", "Shaman"), "")

    def test_card_text_placeholders(self):
        self.assertEqual(clean_text("<b>Battlecry:</b> <b>Herald</b> {0}.\nReduce Deathwing's Cost by ({1})."),
                         "Battlecry: Herald. Reduce Deathwing's Cost by (X).")
        self.assertEqual(clean_text("Choose {0}\n|4(Cataclysm,Cataclysms)!@Later text"), "Choose X Cataclysms!")

    def test_check_plan(self):
        snap = {"current": "me", "me": {"mana": {"available": 3}, "board": [{"name": "Wailing Vapor"}],
                                        "hand": [{"name": "Ultraxion", "cost": 6}, {"name": "Twilight Egg", "cost": 1}]},
                "actions": []}
        issues = analysis.check_plan(snap, ["Play Ultraxion", "Play Twilight Egg", "Attack face with Wailing Vapor"])
        self.assertTrue(any("costs 7 mana" in i for i in issues))
        self.assertTrue(any("can't attack" in i for i in issues))
        self.assertEqual(analysis.check_plan(snap, ["Play Twilight Egg", "End turn"]), [])

    def test_target_lists_are_shortened(self):
        snap = {"them": {"board": [{"name": "A"}, {"name": "B"}]}, "me": {"board": [{"name": "C"}]}}
        self.assertEqual(prompts._targets(["enemy A 1/1 (#1)", "enemy B 2/2 (#2)", "enemy hero"], snap),
                         "any enemy minion or the enemy hero")

    def test_history_view(self):
        from hearthai import history
        games = [{"key": "a", "result": "WON", "first": 1, "turns": 5, "my_class": "Shaman", "opp_class": "Hunter",
                  "opp_archetype": "Face Hunter", "deck_name": "Herald", "started": 1796000000, "game_type": "GT_RANKED",
                  "format": "FT_STANDARD", "mulligan": {"offered": ["x", "y", "z"], "kept": ["x"]}},
                 {"key": "b", "result": "LOST", "first": 0, "turns": 12, "my_class": "Shaman", "opp_class": "Paladin",
                  "conceded": "me", "health": [{"me": 25, "them": 30}], "started": 1796000500, "game_type": "GT_RANKED",
                  "format": "FT_STANDARD"}]
        v = history.view(games, [])
        self.assertEqual(v["overall"]["games"], 2)
        self.assertEqual(v["ranked"]["won"], 1)
        self.assertEqual({r["name"] for r in v["by_length"]}, {"short (≤6 turns)", "long (11+)"})
        self.assertEqual(v["concessions"]["at_full_health"], 1)
        self.assertIn("result", history.to_csv(games).splitlines()[0])

    def test_epoch_rolls_over_midnight(self):
        from hearthai.app import App
        a = App._epoch("Hearthstone_2026_12_01_23_46_32", "23:50:00.0")
        b = App._epoch("Hearthstone_2026_12_01_23_46_32", "00:10:00.0")
        self.assertAlmostEqual(b - a, 20 * 60, delta=1)


class MyDecksTests(unittest.TestCase):
    def test_listing_detail_and_stats(self):
        from hearthai import mydecks
        app = make_app()
        lib = app.lib
        v1 = lib.to_code({"cls": "MAGE", "fmt": "Standard", "cards": {"69501": 2, "69580": 2}})
        v2 = lib.to_code({"cls": "MAGE", "fmt": "Standard", "cards": {"69501": 2, "69489": 2}})
        app.store.save_deck(11, "Fire Mage", v2)
        app.store.save_deck(12, "Unplayed", v1)
        def game(i, result, played, code, turns=8):
            return {"key": f"g{i}", "started": 1796000000 + i, "result": result, "deck_id": 11, "deck_name": "Fire Mage",
                    "deck_code": code, "first": i % 2, "turns": turns, "opp_class": "Hunter", "opp_archetype": "Face Hunter",
                    "my_played": [{"turn": 4, "name": n, "card_id": ""} for n in played],
                    "opp_played": [{"turn": 1, "name": "Bloodfen Raptor", "card_id": "CORE_CS2_172"}],
                    "mulligan": {"offered": ["Fireball"], "kept": ["Fireball"] if "Fireball" in played else []}}
        for i, (res, pl) in enumerate([("WON", ["Fireball"]), ("WON", ["Fireball"]), ("LOST", []), ("LOST", [])]):
            app.store.save_game(game(i, res, pl, v1))
        app.store.save_game(game(9, "WON", ["Fireball", "Arcane Intellect"], v2))
        rows = mydecks.listing(app.store, lib)
        self.assertEqual(rows[0]["name"], "Fire Mage")
        self.assertEqual((rows[0]["won"], rows[0]["lost"]), (3, 2))
        self.assertEqual(rows[1]["games"], 0)
        d = mydecks.detail(app, 11)
        fb = next(c for c in d["cards"] if c["name"] == "Fireball")
        self.assertEqual((fb["played"]["won"], fb["not_played"]["lost"]), (3, 2))
        self.assertEqual(fb["gap"], 100)
        self.assertEqual(fb["kept"]["games"], 3)
        self.assertEqual(len(d["versions"]), 2)
        self.assertEqual({(x["name"], x["n"]) for x in d["versions"][0]["changes"]},
                         {("Arcane Intellect", 2), ("River Crocolisk", -2)})
        self.assertEqual(d["faced"][0]["name"], "Bloodfen Raptor")
        self.assertIn("Fireball: 3-0 / 0-2", mydecks.review_prompt(lib, d))

    def test_cmh(self):
        from hearthai.mydecks import _cmh
        gap, p = _cmh([(20, 5, 5, 20)])
        self.assertEqual(gap, 60)
        self.assertLess(p, 0.001)
        self.assertEqual(_cmh([(3, 0, 0, 0)]), (None, None))


class LogConfigTests(unittest.TestCase):
    def test_size_limit_is_lifted(self):
        import tempfile
        from hearthai import paths
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "log.config"
            old = paths.log_config_text().replace(paths.LOG_LIMIT, "")   # an older HearthAI's config
            cfg.write_text(old)
            self.assertFalse(paths.log_config_ok(cfg))
            self.assertTrue(paths.ensure_log_config(cfg))
            self.assertTrue(paths.log_config_ok(cfg))
            self.assertIn("FileSizeLimit.Int=-1", cfg.read_text())
            self.assertNotIn("[Zone]", cfg.read_text())
            self.assertTrue((Path(d) / "log.config.bak").is_file())


class LearningTests(unittest.TestCase):
    PB = """PLAY:
- Trade into Face Hunter's minions before going face.
- Keep Twilight Egg going second.
MATCHUPS:
- Against Holy Paladin, save Hex for the Egg.
DECKS:
- Herald Shaman wants two Heralds before Deathwing."""

    def test_sections_and_relevant(self):
        from hearthai import learning
        secs = learning.sections(self.PB)
        self.assertEqual(len(secs["PLAY"]), 2)
        self.assertEqual(secs["DECKS"], ["Herald Shaman wants two Heralds before Deathwing."])
        game = learning.relevant(self.PB, "game", "Opponent: Holy Paladin. Your hand: Hex, Twilight Egg")
        self.assertIn("Twilight Egg", game)
        self.assertIn("save Hex", game)                 # names two things in this game
        self.assertNotIn("Deathwing", game)
        deck = learning.relevant(self.PB, "deck", "Deck: Herald Shaman")
        self.assertIn("Deathwing", deck)
        self.assertIn("Holy Paladin", deck)

    def test_reviews_feed_the_playbook(self):
        from hearthai import learning
        app = make_app()
        app.store.save_game({"key": "g1", "result": "LOST", "my_class": "Shaman", "opp_archetype": "Face Hunter", "started": 1})
        for i in range(learning.EVERY):
            app.learning.add_review("g1" if i == 0 else f"x{i}", {"result": "MISPLAY. Traded badly.", "lesson": f"Lesson {i}"})
        self.assertEqual(len(app.learning.lessons()), learning.EVERY)
        self.assertEqual(app.learning.lessons()[0]["vs"], "Face Hunter")
        self.assertEqual(app.reports["playbook"]["status"], "queued")
        self.assertIn("Lesson 4", app.side_q[-1].prompt)
        rep = {"raw": self.PB + "\nCHANGED: first version"}
        app.learning.finish(rep, time_now := 1e12)
        v = app.learning.view()
        self.assertEqual(v["version"], 1)
        self.assertEqual(v["changed"], "first version")
        self.assertEqual(v["pending"], 0)
        self.assertIn("Trade into", app.learning.prompt_text("game", "Face Hunter"))
        self.assertEqual(app.learning.prompt_text("review", "x"), "")
        bad = {"raw": "nonsense"}
        app.learning.finish(bad, time_now)
        self.assertEqual(bad["status"], "error")
        self.assertEqual(app.learning.view()["version"], 1)

    def test_listed_mistakes_count_even_in_wins(self):
        from hearthai import learning
        self.assertTrue(learning.has_mistake({"mistakes": "Turn 5 - Bolt went into a minion with lethal on board."}))
        for none in ("none", "None confirmed.", "none clearly supported by the log.", ""):
            self.assertFalse(learning.has_mistake({"mistakes": none}))
        app = make_app()
        app.store.put("lessons", [{"ts": 1, "game": "g", "verdict": "OPPONENT", "won": True, "lesson": "Count burn before trading.",
                                   "mistakes": "T5: Bolt on a minion with them at 1."}])
        self.assertIn("Count burn", app.learning.prompt_text("game", ""))

    def test_old_lesson_list_is_migrated(self):
        app = make_app()
        app.store.put("playbook", [{"game": "g", "lesson": "Old lesson", "verdict": "MISPLAY", "at": 5}])
        from hearthai.learning import Learning
        L = Learning(app)
        self.assertEqual(L.lessons()[0]["lesson"], "Old lesson")
        self.assertIsNone(app.store.get("playbook"))


class HistoryExtrasTests(unittest.TestCase):
    def test_concession_kinds(self):
        from hearthai.history import concession_kind
        self.assertEqual(concession_kind({"turns": 3, "final": {"me_hp": 30}}), "very early")
        self.assertEqual(concession_kind({"turns": 8, "final": {"dead": True, "me_hp": 5}}), "dead on board")
        self.assertEqual(concession_kind({"turns": 8, "final": {"me_hp": 12, "them_hp": 30, "swing": 7, "me_power": 2, "them_power": 7}}), "far behind")
        self.assertEqual(concession_kind({"turns": 8, "final": {"me_hp": 25, "them_hp": 20, "swing": 3, "me_power": 6, "them_power": 3}}), "not clearly lost")
        self.assertEqual(concession_kind({"turns": 8}), "unknown")

    def test_mulligan_advice_is_not_a_deviation(self):
        from hearthai import history
        g = {"key": "a", "result": "WON", "advice": [{"label": "Mulligan", "do": "Keep none", "rate": 0, "turn": 1},
                                                    {"label": "Turn 3", "do": "Play Fireball", "rate": 0, "turn": 3}]}
        v = history.view([g], [])
        self.assertEqual([d["do"] for d in v["advice"]["deviations"]], ["Play Fireball"])
        self.assertEqual(v["advice"]["steps"], 1)

    def test_card_detail_and_opponent_history(self):
        from hearthai import mydecks
        app = make_app()
        app.store.save_game({"key": "g1", "result": "WON", "started": 1, "opp_name": "Bob#1", "opp_archetype": "Face Hunter",
                             "my_played": [{"turn": 4, "name": "Fireball", "card_id": "CORE_CS2_029"}],
                             "opp_played": [{"turn": 2, "name": "Bloodfen Raptor", "card_id": "CORE_CS2_172"}]})
        c = mydecks.card_detail(app, "CORE_CS2_029")
        self.assertEqual(c["played"]["won"], 1)
        r = mydecks.card_detail(app, "CORE_CS2_172")
        self.assertEqual((r["faced"]["games"], r["faced"]["their_lost"]), (1, 1))

        class G:   # just enough of a Game for game_key
            started = "now"
        app.session_name = "s"
        app.follower.dir = None
        snap = {"them": {"name": "Bob#1"}, "played": {"them": []}}
        past = app.opponent_history(G(), snap, {"archetype": "Face Hunter"})
        self.assertEqual(past["player"]["won"], 1)
        self.assertEqual(past["deck"]["likely"][0]["name"], "Bloodfen Raptor")


@unittest.skipUnless((FIX / "real_ranked_shaman2.log").is_file(), "second real game log not present")
class RealGame2Tests(unittest.TestCase):
    def test_turn_advice_sees_the_full_option_list(self):
        """The first replay asked on turn 4 with only "end turn" (the option list wasn't written yet)."""
        sys.path.insert(0, str(ROOT / "tools"))
        from replay import replay
        app, jobs = replay(FIX / "real_ranked_shaman2.log")
        t4 = next(j for j in jobs if j.label == "Turn 4")
        self.assertIn("play Lightning Storm", t4.prompt)
        self.assertLess(len(jobs), 16)              # 22 questions were asked live before the fixes


if __name__ == "__main__":
    unittest.main()
