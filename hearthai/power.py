"""Hearthstone's Power.log: parse it into games, entities and decisions.

Each line looks like
    D 23:41:02.1234567 GameState.DebugPrintPower() -     tag=ZONE value=HAND
The GameState.* lines are the server's view, ahead of the animations, and are what the current list of
legal options (DebugPrintOptions) refers to, so HearthAI keeps state from those and ignores the
PowerTaskList.* copies (the same changes replayed as the animations play).

Power lines:
    CREATE_GAME / GameEntity EntityID=1 / Player EntityID=2 PlayerID=1 GameAccountId=[hi=.. lo=..]
    FULL_ENTITY - Creating ID=4 CardID=EX1_001      (followed by indented tag=X value=Y lines)
    SHOW_ENTITY - Updating Entity=<ref> CardID=X     (a hidden card is revealed; tag lines follow)
    CHANGE_ENTITY - Updating Entity=<ref> CardID=X   (a card transforms)
    HIDE_ENTITY - Entity=<ref> tag=ZONE value=DECK
    TAG_CHANGE Entity=<ref> tag=X value=Y [DEF CHANGE]
    BLOCK_START BlockType=PLAY Entity=<ref> EffectCardId=.. EffectIndex=.. Target=<ref> SubOption=.. ...
    BLOCK_END, META_DATA - ..., SUB_SPELL_START - ..., SHUFFLE_DECK ...
<ref> is a number, "GameEntity", a player's BattleTag, or [entityName=X id=N zone=Z zonePos=P cardId=C player=P].

No line may stop the parser: a line that fails is logged and skipped.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger("hearthai.power")

LINE = re.compile(r"^[DIWE] (\d\d:\d\d:\d\d(?:\.\d+)?) ([\w.]+)\(\) - (.*)$")
BRACKET_ID = re.compile(r"\bid=(\d+)")
BRACKET_CARD = re.compile(r"\bcardId=(\S*)")
BRACKET_NAME = re.compile(r"^\[entityName=(.*?) id=\d+")
BRACKET_PLAYER = re.compile(r"\bplayer=(\d+)")

UNKNOWN_NAMES = {"UNKNOWN HUMAN PLAYER", ""}


def _val(v: str):
    v = v.strip()
    if v.lstrip("-").isdigit():
        return int(v)
    return v


@dataclass
class Entity:
    id: int
    card_id: str = ""
    tags: dict = field(default_factory=dict)
    name: str = ""  # entityName from the log (localized card name, or a player's name)

    def get(self, tag: str, default=0):
        return self.tags.get(tag, default)

    @property
    def zone(self) -> str:
        return str(self.tags.get("ZONE", ""))

    @property
    def controller(self) -> int:
        return int(self.tags.get("CONTROLLER", 0) or 0)

    @property
    def cardtype(self) -> str:
        return str(self.tags.get("CARDTYPE", ""))

    @property
    def pos(self) -> int:
        return int(self.tags.get("ZONE_POSITION", 0) or 0)


@dataclass
class Target:
    entity: int
    error: str = "NONE"


@dataclass
class Option:
    index: int
    type: str              # END_TURN, PASS or POWER
    entity: int | None     # the card to play, the attacker, the hero power, the location...
    error: str = "NONE"    # NONE = can be done now; otherwise why not (REQ_ENOUGH_MANA, ...)
    targets: list[Target] = field(default_factory=list)
    sub: list["Option"] = field(default_factory=list)  # Choose One choices, each with its own targets

    @property
    def ok(self) -> bool:
        return self.error in ("NONE", "")


@dataclass
class Choice:
    id: int
    player: int
    type: str              # MULLIGAN or GENERAL (Discover, Adapt, ...)
    count_min: int
    count_max: int
    source: int | None
    entities: list[int] = field(default_factory=list)
    chosen: list[int] | None = None


@dataclass
class Play:
    """A card played, an attack, a hero power, a trigger: from BLOCK_START, kept for history and the AI."""
    turn: int
    kind: str              # PLAY, ATTACK, POWER, TRIGGER, DEATHS, FATIGUE, ...
    player: int
    entity: int
    card_id: str
    target: int | None
    target_card: str = ""


class Game:
    def __init__(self, started: str = ""):
        self.started = started
        self.entities: dict[int, Entity] = {}
        self.players: dict[int, int] = {}      # PlayerID -> entity id
        self.account_lo: dict[int, int] = {}   # PlayerID -> GameAccountId lo (0 = an AI opponent)
        self.names: dict[int, str] = {}        # PlayerID -> BattleTag
        self.meta: dict[str, object] = {}      # GameType, FormatType, ScenarioID from DebugPrintGame
        self.friendly: int | None = None       # PlayerID of the person at this computer
        self.options: list[Option] = []
        self.options_id: int | None = None
        self.options_turn: int | None = None   # TURN when the current option list was printed
        self.choice: Choice | None = None
        self.choices: dict[int, Choice] = {}  # every choice by id (both mulligans are printed, one after the other)
        self.mulligan: dict[int, list[int]] = {}   # PlayerID -> entity ids offered
        self.mulligan_kept: dict[int, list[int]] = {}
        self.plays: list[Play] = []
        self.ended: str = ""
        self.local_hint: int | None = None     # the named player when the other shows as UNKNOWN HUMAN PLAYER
        self.initial: dict[int, str] = {}      # entity id -> zone when the game was set up (DECK/HAND)
        self.health_log: list[dict] = []       # at each turn start: {"turn": TURN, "hp": {PlayerID: health + armor}}
        self.ended_ts: str = ""                # log time of the line that ended the game
        self.conceded: int | None = None       # PlayerID that conceded
        self.last_ts: str = started            # log time of the last line seen while it ran
        self.reconnected = False               # the log joined a game already under way (Hearthstone restarted)
        self._pending_names: dict[str, list[tuple[str, object]]] = {}

    # ---- lookups -------------------------------------------------------------------------------
    def e(self, eid: int | None) -> Entity | None:
        return self.entities.get(eid) if eid is not None else None

    @property
    def game_entity(self) -> Entity:
        return self.entities.setdefault(1, Entity(1, name="GameEntity"))

    @property
    def turn(self) -> int:
        return int(self.game_entity.get("TURN", 0) or 0)

    @property
    def step(self) -> str:
        return str(self.game_entity.get("STEP", ""))

    def player_entity(self, pid: int) -> Entity | None:
        return self.e(self.players.get(pid))

    def opponent_of(self, pid: int | None) -> int | None:
        for p in self.players:
            if p != pid:
                return p
        return None

    @property
    def me(self) -> int | None:
        if self.friendly is not None:
            return self.friendly
        # Before any playable option: in games against people, the game names the local player and shows
        # the opponent as UNKNOWN HUMAN PLAYER until later.
        if self.local_hint is not None:
            return self.local_hint
        # Otherwise: the player whose hand cards are revealed.
        counts: dict[int, int] = {}
        for ent in self.entities.values():
            if ent.zone == "HAND" and ent.card_id and ent.card_id != "GAME_005":
                counts[ent.controller] = counts.get(ent.controller, 0) + 1
        if counts:
            return max(counts, key=counts.get)
        return None

    @property
    def them(self) -> int | None:
        return self.opponent_of(self.me)

    def current_player(self) -> int | None:
        for pid, eid in self.players.items():
            if self.entities.get(eid) and self.entities[eid].get("CURRENT_PLAYER"):
                return pid
        return None

    def zone(self, pid: int | None, zone: str, cardtype: str | None = None) -> list[Entity]:
        out = [x for x in self.entities.values() if x.controller == pid and x.zone == zone
               and (cardtype is None or x.cardtype == cardtype)]
        return sorted(out, key=lambda x: (x.pos, x.id))

    def hero(self, pid: int | None) -> Entity | None:
        pe = self.player_entity(pid) if pid is not None else None
        if pe and pe.get("HERO_ENTITY"):
            return self.e(int(pe.get("HERO_ENTITY")))
        heroes = self.zone(pid, "PLAY", "HERO")
        return heroes[0] if heroes else None

    def hero_power(self, pid: int | None) -> Entity | None:
        hp = self.zone(pid, "PLAY", "HERO_POWER")
        return hp[0] if hp else None

    def weapon(self, pid: int | None) -> Entity | None:
        w = self.zone(pid, "PLAY", "WEAPON")
        return w[0] if w else None

    def minions(self, pid: int | None) -> list[Entity]:
        return self.zone(pid, "PLAY", "MINION")

    def locations(self, pid: int | None) -> list[Entity]:
        return self.zone(pid, "PLAY", "LOCATION")

    def mana(self, pid: int | None) -> dict:
        pe = self.player_entity(pid) if pid is not None else None
        if pe is None:
            return {"available": 0, "total": 0, "used": 0, "temp": 0, "locked": 0, "owed": 0}
        total = int(pe.get("RESOURCES", 0) or 0)
        used = int(pe.get("RESOURCES_USED", 0) or 0)
        temp = int(pe.get("TEMP_RESOURCES", 0) or 0)
        locked = int(pe.get("OVERLOAD_LOCKED", 0) or 0)
        return {"available": max(0, total + temp - used - locked), "total": total, "used": used, "temp": temp,
                "locked": locked, "owed": int(pe.get("OVERLOAD_OWED", 0) or 0)}

    def result(self, pid: int | None) -> str:
        pe = self.player_entity(pid) if pid is not None else None
        return str(pe.get("PLAYSTATE", "")) if pe else ""

    @property
    def over(self) -> bool:
        return bool(self.ended) or str(self.game_entity.get("STATE", "")) == "COMPLETE"


class PowerParser:
    """Feed it Power.log lines; it keeps the current game and calls on_event(kind, game, data).

    Events: game_start, meta (DebugPrintGame read), options (a new option list: the game waits on you),
    choice (mulligan/Discover offered), chosen, turn (TURN changed), play (BLOCK_START of a play/attack/power),
    game_end."""

    def __init__(self, on_event=None, source: str = "GameState"):
        self.on_event = on_event or (lambda kind, game, data=None: None)
        self.source = source
        self.game: Game | None = None
        self.games: list[Game] = []
        self.cur: Entity | None = None       # entity the indented tag= lines belong to
        self.blocks: list[Play | None] = []
        self._opt: Option | None = None
        self._sub: Option | None = None
        self._choice: Choice | None = None
        self._chosen: Choice | None = None
        self._early_meta: list[str] = []
        self._ts = ""     # DebugPrintGame lines seen before their CREATE_GAME
        self.errors = 0

    # ---- public ---------------------------------------------------------------------------------
    def feed(self, line: str) -> None:
        m = LINE.match(line.rstrip("\r\n"))
        if not m:
            return
        ts, method, body = m.groups()
        self._ts = ts
        if self.game is not None and not self.game.over:
            self.game.last_ts = ts
        try:
            self._dispatch(ts, method, body)
        except Exception:  # one bad line must never stop the watcher
            self.errors += 1
            if self.errors <= 20:
                log.exception("Power.log line failed: %s", line.rstrip()[:300])

    def _emit(self, kind: str, data=None) -> None:
        try:
            self.on_event(kind, self.game, data)
        except Exception:
            log.exception("handler for %s failed", kind)

    # ---- dispatch -------------------------------------------------------------------------------
    def _dispatch(self, ts: str, method: str, body: str) -> None:
        cls, _, fn = method.partition(".")
        if fn == "DebugPrintPower":
            if cls == self.source:
                self._power(ts, body)
        elif cls != "GameState":
            return
        elif fn == "DebugPrintGame":
            self._print_game(body)
        elif fn == "DebugPrintOptions":
            self._options(body)
        elif fn in ("DebugPrintEntityChoices", "DebugPrintChoices"):
            self._choices(body)
        elif fn == "DebugPrintEntitiesChosen":
            self._chosen_line(body)

    # ---- entity refs ------------------------------------------------------------------------------
    def _ref(self, s: str, name_tag: tuple[str, object] | None = None) -> int | None:
        s = s.strip()
        g = self.game
        if g is None or not s:
            return None
        if s.startswith("["):
            m = BRACKET_ID.search(s)
            if not m:
                return None
            eid = int(m.group(1))
            ent = g.entities.setdefault(eid, Entity(eid))
            c = BRACKET_CARD.search(s)
            if c and c.group(1) and not ent.card_id:
                ent.card_id = c.group(1)
            n = BRACKET_NAME.search(s)
            if n and not ent.name and not n.group(1).startswith("UNKNOWN ENTITY"):
                ent.name = n.group(1)
            return eid
        if s.isdigit():
            return int(s)
        if s == "GameEntity":
            return 1
        return self._player_by_name(s, name_tag)

    def _player_by_name(self, name: str, tag: tuple[str, object] | None) -> int | None:
        g = self.game
        for pid, n in g.names.items():
            if n == name:
                return g.players.get(pid)
        # An unseen name: give it to the only player without a real name.
        unnamed = [pid for pid in g.players if g.names.get(pid, "") in UNKNOWN_NAMES]
        if len(unnamed) == 1:
            g.names[unnamed[0]] = name
            return g.players[unnamed[0]]
        if len(unnamed) == 2 and tag is not None:
            # Neither is named yet (both shown as UNKNOWN): hold the change until one is resolved.
            g._pending_names.setdefault(name, []).append(tag)
        return None

    def _resolve_pending(self) -> None:
        g = self.game
        if not g._pending_names:
            return
        unnamed = [pid for pid in g.players if g.names.get(pid, "") in UNKNOWN_NAMES]
        if len(unnamed) == 1 and len(g._pending_names) == 1:
            name, tags = g._pending_names.popitem()
            g.names[unnamed[0]] = name
            ent = g.entities[g.players[unnamed[0]]]
            for t, v in tags:
                ent.tags[t] = v

    # ---- power ----------------------------------------------------------------------------------
    def _power(self, ts: str, body: str) -> None:
        s = body.strip()
        if s == "CREATE_GAME":
            self.game = Game(ts)
            self.games.append(self.game)
            self.cur = None
            self.blocks = []
            self._emit("game_start")
            early, self._early_meta = self._early_meta, []
            for b in early:
                self._print_game(b)
            return
        g = self.game
        if g is None:
            return
        if s.startswith("tag="):
            if self.cur is not None:
                m = re.match(r"tag=(\S+) value=(.*)$", s)
                if m:
                    self._set(self.cur, m.group(1), _val(m.group(2)), creating=True)
            return
        if s.startswith("GameEntity EntityID="):
            eid = int(s.split("=", 1)[1])
            self.cur = g.entities.setdefault(eid, Entity(eid, name="GameEntity"))
            return
        if s.startswith("Player EntityID="):
            m = re.match(r"Player EntityID=(\d+) PlayerID=(\d+)(?: GameAccountId=\[hi=(\d+) lo=(\d+)\])?", s)
            if m:
                eid, pid = int(m.group(1)), int(m.group(2))
                self.cur = g.entities.setdefault(eid, Entity(eid))
                g.players[pid] = eid
                if m.group(4) is not None:
                    g.account_lo[pid] = int(m.group(4))
            return
        if s.startswith("FULL_ENTITY"):
            m = re.match(r"FULL_ENTITY - (?:Creating ID=(\d+)|Updating (.+?)) CardID=(\S*)$", s)
            if m:
                eid = int(m.group(1)) if m.group(1) else self._ref(m.group(2))
                ent = g.entities.setdefault(eid, Entity(eid))
                if m.group(3):
                    ent.card_id = m.group(3)
                self.cur = ent
            return
        if s.startswith("SHOW_ENTITY") or s.startswith("CHANGE_ENTITY"):
            m = re.match(r"(?:SHOW|CHANGE)_ENTITY - Updating Entity=(.+) CardID=(\S*)$", s)
            if m:
                eid = self._ref(m.group(1))
                if eid is not None:
                    ent = g.entities.setdefault(eid, Entity(eid))
                    if m.group(2):
                        if s.startswith("SHOW_ENTITY"):
                            # A card played face-down is revealed right after its PLAY block starts.
                            for pl in reversed(g.plays[-6:]):
                                if pl.entity == eid and not pl.card_id:
                                    pl.card_id = m.group(2)
                        ent.card_id = m.group(2)
                    self.cur = ent
            return
        if s.startswith("HIDE_ENTITY"):
            m = re.match(r"HIDE_ENTITY - Entity=(.+) tag=(\S+) value=(\S*)", s)
            if m:
                eid = self._ref(m.group(1))
                if eid is not None:
                    self._set(g.entities.setdefault(eid, Entity(eid)), m.group(2), _val(m.group(3)))
            self.cur = None
            return
        if s.startswith("TAG_CHANGE"):
            m = re.match(r"TAG_CHANGE Entity=(.+) tag=(\S+) value=(\S*)", s)
            if m:
                tag, val = m.group(2), _val(m.group(3))
                eid = self._ref(m.group(1), (tag, val))
                if eid is not None:
                    self._set(g.entities.setdefault(eid, Entity(eid)), tag, val)
            self.cur = None
            return
        if s.startswith("BLOCK_START"):
            self.blocks.append(self._block(s))
            self.cur = None
            return
        if s.startswith("BLOCK_END"):
            if self.blocks:
                self.blocks.pop()
            self.cur = None
            return
        # META_DATA, SUB_SPELL_*, SHUFFLE_DECK, Info[n] lines, ...: not needed for state.
        if not s.startswith("Info[") and not s.startswith("Source") and not s.startswith("Targets"):
            self.cur = None

    def _block(self, s: str) -> Play | None:
        g = self.game
        m = re.match(r"BLOCK_START BlockType=(\S+) Entity=(.+?) EffectCardId=(.*?) EffectIndex=\S+ Target=(.+?)"
                     r"(?: SubOption=| ChooseOne=|$)", s)
        if not m:
            return None
        kind = m.group(1)
        eid = self._ref(m.group(2))
        tid = self._ref(m.group(4)) if m.group(4).strip() not in ("0", "") else None
        ent = g.e(eid)
        if ent is None:
            return None
        player = ent.controller
        if not player and eid in g.players.values():
            player = next(p for p, e in g.players.items() if e == eid)
        play = Play(g.turn, kind, player, eid, ent.card_id, tid, (g.e(tid).card_id if g.e(tid) else ""))
        if kind in ("PLAY", "ATTACK", "POWER", "TRIGGER") and eid != 1:
            if kind != "TRIGGER" or not self.blocks:
                g.plays.append(play)
            if kind in ("PLAY", "ATTACK"):
                self._emit("play", play)
        return play

    def _set(self, ent: Entity, tag: str, val, creating: bool = False) -> None:
        g = self.game
        old = ent.tags.get(tag)
        ent.tags[tag] = val
        if creating and tag == "ZONE" and not g.plays and not self.blocks and g.turn <= 1 and not g.options:
            g.initial.setdefault(ent.id, str(val))
        # The log has no "turn it entered the hand" tag: keep our own, for the opponent's hidden cards.
        if tag == "ZONE" and val == "HAND" and old != "HAND":
            ent.tags["TURN_IN_HAND"] = g.turn or 1
        if creating and ent.id == 1 and tag == "TURN":
            try:
                g.reconnected = g.reconnected or int(val) > 1
            except (TypeError, ValueError):
                pass
        if creating or old == val:
            return
        if ent.id == 1 and tag == "TURN":
            try:
                hp = {}
                for pid in g.players:
                    h = g.hero(pid)
                    if h is not None:
                        hp[pid] = int(h.get("HEALTH", 30) or 30) - int(h.get("DAMAGE", 0) or 0) + int(h.get("ARMOR", 0) or 0)
                g.health_log.append({"turn": int(val), "hp": hp})
            except (TypeError, ValueError):
                pass
            self._emit("turn", val)
        elif ent.id == 1 and tag == "STATE" and val == "COMPLETE":
            if not g.ended:
                g.ended = "complete"
                g.ended_ts = self._ts
                try:
                    g.health_log.append({"turn": g.turn + 1, "hp": {pid: int(g.hero(pid).get("HEALTH", 30) or 30) - int(g.hero(pid).get("DAMAGE", 0) or 0)
                                                                     + int(g.hero(pid).get("ARMOR", 0) or 0) for pid in g.players if g.hero(pid)}})
                except (TypeError, ValueError, AttributeError):
                    pass
                self._emit("game_end")
        elif tag == "PLAYSTATE" and val == "CONCEDED":
            g.conceded = next((p for p, e in g.players.items() if e == ent.id), None)
        elif ent.id == 1 and tag == "STEP":
            self._emit("step", val)

    # ---- DebugPrintGame -------------------------------------------------------------------------
    def _print_game(self, body: str) -> None:
        g = self.game
        if g is None or g.over:
            self._early_meta.append(body)
            return
        s = body.strip()
        m = re.match(r"PlayerID=(\d+), PlayerName=(.*)$", s)
        if m:
            pid, name = int(m.group(1)), m.group(2).strip()
            if name not in UNKNOWN_NAMES or pid not in g.names:
                g.names[pid] = name
            unknown = [p for p, n in g.names.items() if n == "UNKNOWN HUMAN PLAYER"]
            if len(unknown) == 1 and len(g.names) == 2 and g.local_hint is None:
                g.local_hint = next(p for p in g.names if p != unknown[0])
            self._resolve_pending()
            self._emit("meta")
            return
        m = re.match(r"(\w+)=(.*)$", s)
        if m:
            g.meta[m.group(1)] = _val(m.group(2))

    # ---- options --------------------------------------------------------------------------------
    def _options(self, body: str) -> None:
        g = self.game
        if g is None:
            return
        s = body.strip()
        m = re.match(r"id=(\d+)$", s)
        if m:
            if self.game.options and self._opt is not None:
                pass
            g.options_id = int(m.group(1))
            g.options_turn = g.turn
            g.options = []
            self._opt = self._sub = None
            return
        m = re.match(r"option (\d+) type=(\S+) mainEntity=(.*?)(?: error=(\S*) errorParam=\S*)?$", s)
        if m:
            eid = self._ref(m.group(3)) if m.group(3).strip() else None
            self._opt = Option(int(m.group(1)), m.group(2), eid, m.group(4) or "NONE")
            self._sub = None
            g.options.append(self._opt)
            # The list also names the opponent's hero and hero power (error=REQ_YOUR_TURN), so only an
            # option that can actually be done tells us who is sitting here.
            if eid is not None and self._opt.ok and g.e(eid) and g.e(eid).controller:
                g.friendly = g.e(eid).controller
            self._emit_options_soon()
            return
        m = re.match(r"(target|subOption) (\d+) entity=(.*?)(?: error=(\S*) errorParam=\S*)?$", s)
        if m and self._opt is not None:
            eid = self._ref(m.group(3))
            if m.group(1) == "subOption":
                self._sub = Option(int(m.group(2)), "SUBOPTION", eid, m.group(4) or "NONE")
                self._opt.sub.append(self._sub)
            else:
                # Targets indented under a sub-option belong to it.
                indent = len(body) - len(body.lstrip())
                owner = self._sub if (self._sub is not None and indent >= 6) else self._opt
                if eid is not None:
                    owner.targets.append(Target(eid, m.group(4) or "NONE"))

    def _emit_options_soon(self) -> None:
        # The option list arrives one line at a time; the app debounces on "options".
        self._emit("options", self.game.options_id)

    # ---- choices --------------------------------------------------------------------------------
    def _choices(self, body: str) -> None:
        g = self.game
        if g is None:
            return
        s = body.strip()
        m = re.match(r"id=(\d+) Player=(.+?) TaskList=\S* ChoiceType=(\S+) CountMin=(\d+) CountMax=(\d+)", s)
        if m:
            peid = self._ref(m.group(2))
            pid = next((p for p, e in g.players.items() if e == peid), 0)
            self._choice = Choice(int(m.group(1)), pid, m.group(3), int(m.group(4)), int(m.group(5)), None)
            g.choices[self._choice.id] = self._choice
            # The opponent's mulligan is printed right after yours; keep showing yours.
            if not (g.choice and g.choice.type == "MULLIGAN" and g.choice.chosen is None and g.choice.player == g.me
                    and pid != g.me):
                g.choice = self._choice
            if m.group(3) == "MULLIGAN" and pid:
                g.mulligan[pid] = []
            return
        if self._choice is None:
            return
        m = re.match(r"Source=(.+)$", s)
        if m:
            self._choice.source = self._ref(m.group(1))
            return
        m = re.match(r"Entities\[(\d+)\]=(.+)$", s)
        if m:
            eid = self._ref(m.group(2))
            if eid is not None:
                self._choice.entities.append(eid)
                if self._choice.type == "MULLIGAN" and self._choice.player:
                    g.mulligan.setdefault(self._choice.player, []).append(eid)
            self._emit("choice", self._choice)

    def _chosen_line(self, body: str) -> None:
        g = self.game
        if g is None:
            return
        s = body.strip()
        m = re.match(r"id=(\d+) Player=(.+?) EntitiesCount=(\d+)", s)
        if m:
            cid = int(m.group(1))
            ch = g.choices.get(cid) or Choice(cid, 0, "", 0, 0, None)
            ch.chosen = []
            self._chosen = ch
            if int(m.group(3)) == 0:
                self._finish_chosen()
            return
        m = re.match(r"Entities\[(\d+)\]=(.+)$", s)
        if m and self._chosen is not None:
            eid = self._ref(m.group(2))
            if eid is not None:
                self._chosen.chosen.append(eid)
            # Emit after each entity; the app only cares that the choice is settled.
            self._finish_chosen()

    def _finish_chosen(self) -> None:
        g = self.game
        ch = self._chosen
        if ch is None:
            return
        if ch.type == "MULLIGAN" and ch.player:
            g.mulligan_kept[ch.player] = list(ch.chosen or [])
        if g.choice is ch:
            g.choice = None
        self._emit("chosen", ch)


def parse_file(path, source: str = "GameState") -> PowerParser:
    p = PowerParser(source=source)
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            p.feed(line)
    return p
