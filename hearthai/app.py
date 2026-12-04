"""HearthAI's core: follows the logs, keeps the game state, decides when to ask the AI, and feeds the panel."""
from __future__ import annotations

import copy
import json
import logging
import shutil
import subprocess
import threading
import time
import urllib.request
from collections import Counter, deque
from pathlib import Path

from . import modes
from . import analysis, autobuild, deckcode, llm, prompts
from .cards import CardDB
from .collection import Collection
from .library import Builds, Library
from .meta import Meta
from .keywords import Keywords
from .economy import PLAN_SYSTEM, Economy
from .decks import DecksParser
from .logtail import SessionFollower
from .paths import CACHE, CONFIG, LOG_FULL_BYTES, STATE, current_log_dir, ensure_log_config, find_game_dir, find_log_config, log_config_ok
from .power import PowerParser
from .snapshot import Snapshotter
from .store import Store

log = logging.getLogger("hearthai.app")
ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "provider": "codex",
    "codex": {"effort": "low"},
    "claude": {"model": "sonnet", "effort": "low"},
    "agy": {},
    "port": 47390,
    "auto": True,                 # ask the AI automatically at each decision
    "mode": "normal",             # learn (explains as it goes), normal, quiet (short, for experienced players)
    "triggers": {"mulligan": True, "turn": True, "choice": True},
    "auto_review": True,          # review every finished game automatically (feeds the playbook)
    "knowledge_dir": str(ROOT / "knowledge"),
    "timeout": 90,
    "hard_effort": "medium",      # lethal or a deadly swing back
    "replans_per_turn": 2,        # new plan in the same turn when the hand changed (draw, Discover)
    "build_effort": "medium",     # deck builds and reviews: no clock
    "standard_sets": None,        # override library.STANDARD_SETS after a rotation
    "poll_minutes": 5,            # how often the collection and Gold & rewards are re-read while the game runs
    "meta_min_games": 200,        # meta lists with fewer games are hidden
    "overlay": {"edge": "right", "width": 400, "output": None, "opacity": 0.96, "mode": "overlay"},  # Pop out; see overlay.py
}

EFFORTS = ["low", "medium", "high"]
# Settings the panel may change: key -> (kind, allowed values or (min, max)). Dotted keys are nested.
SETTINGS = {
    "auto": ("bool", None), "auto_review": ("bool", None), "mode": ("enum", ["learn", "normal", "quiet"]),
    "triggers.mulligan": ("bool", None), "triggers.turn": ("bool", None), "triggers.choice": ("bool", None),
    "replans_per_turn": ("int", (0, 5)), "provider": ("enum", ["codex", "claude", "agy", "none"]),
    "codex.model": ("str", None), "codex.effort": ("enum", EFFORTS), "claude.model": ("str", None),
    "claude.effort": ("enum", EFFORTS), "agy.model": ("str", None), "hard_effort": ("enum", EFFORTS),
    "build_effort": ("enum", EFFORTS), "timeout": ("int", (20, 600)), "standard_sets": ("sets", None),
    "poll_minutes": ("int", (1, 60)), "meta_min_games": ("int", (0, 5000)), "port": ("int", (1024, 65535)),
    "overlay.mode": ("enum", ["overlay", "window"]), "overlay.output": ("str", None),
}


def load_config(path: Path | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    p = path or CONFIG
    if p.is_file():
        user = json.loads(p.read_text())
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


def save_config(cfg: dict, path: Path | None = None) -> None:
    p = path or CONFIG
    p.parent.mkdir(parents=True, exist_ok=True)
    keep = {k: cfg[k] for k in ("provider", "codex", "claude", "agy", "auto", "mode", "triggers", "port",
                                "auto_review", "replans_per_turn", "hard_effort", "build_effort", "timeout",
                                "standard_sets", "poll_minutes", "meta_min_games", "overlay") if k in cfg}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(keep, indent=2))
    tmp.replace(p)


class Hub:
    """Fan-out of panel updates to every connected browser (Server-Sent Events)."""

    def __init__(self):
        self.clients: list[deque] = []
        self.cv = threading.Condition()

    def subscribe(self) -> deque:
        q: deque = deque(maxlen=50)
        with self.cv:
            self.clients.append(q)
        return q

    def unsubscribe(self, q) -> None:
        with self.cv:
            if q in self.clients:
                self.clients.remove(q)

    def publish(self, kind: str, data) -> None:
        msg = json.dumps({"kind": kind, "data": data}, default=str)
        with self.cv:
            for q in self.clients:
                q.append(msg)
            self.cv.notify_all()

    def wait(self, q, timeout: float) -> list[str]:
        with self.cv:
            if not q:
                self.cv.wait(timeout)
            out = list(q)
            q.clear()
        return out


class Job:
    def __init__(self, key, kind: str, label: str, prompt: str, system: str, context: dict | None = None):
        self.key, self.kind, self.label, self.prompt, self.system = key, kind, label, prompt, system
        self.context = context or {}
        self.cancel = threading.Event()


class App:
    def __init__(self, cfg: dict, log_dir: Path | None = None, config_path: Path | None = None,
                 store: Store | None = None, db: CardDB | None = None):
        self.cfg = cfg
        self.config_path = config_path
        self.fixed_dir = Path(log_dir) if log_dir else None
        self.game_dir = None if log_dir else find_game_dir()
        self.log_config = None if log_dir else find_log_config(self.game_dir)
        self.db = db or CardDB()
        self.snap = Snapshotter(self.db)
        self.store = store or Store()
        self.hub = Hub()
        self.lock = threading.RLock()
        self.provider = llm.make(cfg)
        self.power = PowerParser(self._on_power)
        self.decks = DecksParser(self._on_deck_list, self._on_queue)
        self.follower = SessionFollower(self._log_dir, on_reset=self._on_reset)
        self.catching_up = True
        self.dirty = False
        self.pending_advice = False
        self.last_power = 0.0
        self.state: dict = {}
        self.advice: dict = {}
        self.history: deque = deque(maxlen=30)
        self.done_keys: set = set()
        self.turn_plans: dict = {}          # (game key, turn) -> {"hand": set of card ids, "n": replans}
        self.reports: dict = {}
        self.saved_games: set = set()
        self.interrupted = False    # Hearthstone closed (or lost its connection) during the game on screen
        self.unfinished: list = []  # (session, Game) cut off by a Hearthstone restart, for merging a reconnect
        self.session_name: str | None = None
        self.choice_chain: dict = {}  # (game, turn, source) -> names offered at the last pick, for chained picks
        self.stop = threading.Event()
        self.job_cv = threading.Condition()
        self.next_job: Job | None = None
        self.current: Job | None = None
        self.advice_log = STATE / "advice.jsonl"
        STATE.mkdir(parents=True, exist_ok=True)
        self.queued_deck: dict | None = self.store.get("queued_deck")
        self.session_dir: Path | None = None
        self.collection = Collection(self.store, self.db, self._log_dir, self._on_collection)
        self.lib = Library(self.db, self.collection, cfg.get("standard_sets"))
        self.builds = Builds(self.store)
        self.keywords = Keywords(self.game_dir)
        self.meta = Meta(self.store, self.lib)
        self.meta.min_games = int(cfg.get("meta_min_games", 200))
        self.economy = Economy(self.store, self.lib, self.meta, self._on_account)
        self._opp_deck = (None, None)       # (key of shown cards, identify result)
        self.side_q: deque = deque()
        self.side_cv = threading.Condition()
        from .learning import Learning
        self.learning = Learning(self)

    # ---- logs -----------------------------------------------------------------------------------
    def _log_dir(self) -> Path | None:
        return self.fixed_dir or current_log_dir(self.game_dir)

    def _on_reset(self, d: Path) -> None:
        log.info("new Hearthstone session: %s", d)
        old = getattr(self, "power", None)
        g = old.game if old is not None else None
        if g is not None and not g.over and g.me is not None and self.session_name:
            # Hearthstone restarted mid-game (crash or lost connection): keep the game so a reconnect can join it.
            self.unfinished = (self.unfinished + [(self.session_name, g)])[-3:]
            self._save_game(g, session=self.session_name, unfinished=True)
        self.session_name = d.name
        self.interrupted = False
        self.power = PowerParser(self._on_power)
        self.decks = DecksParser(self._on_deck_list, self._on_queue)
        self.catching_up = True

    def setup_logging(self) -> dict:
        """Make sure log.config asks Hearthstone for the logs HearthAI needs."""
        if self.log_config is None:
            return {"ok": False, "error": "Hearthstone's settings folder wasn't found"}
        changed = ensure_log_config(self.log_config)
        return {"ok": True, "changed": changed, "path": str(self.log_config)}

    def watch(self) -> None:
        while not self.stop.is_set():
            try:
                got = self.follower.read()
                if self.session_name is None and self.follower.dir is not None:
                    self.session_name = self.follower.dir.name
                for line in got.get("Decks.log", []):
                    self.decks.feed(line)
                lines = got.get("Power.log", [])
                for line in lines:
                    self.power.feed(line)
                if lines:
                    self.dirty = True
                    self.pending_advice = True
                    self.last_power = time.time()
                    if self.interrupted:
                        self.interrupted = False
                elif not self.catching_up:
                    self._check_interrupted()
                    if self.interrupted and self.state.get("status") == "interrupted" and self._stale():
                        self.refresh(advise=False)
                    if time.time() - getattr(self, "_full_checked", 0) > 30:
                        self._full_checked = time.time()
                        full = self._log_full()
                        if full != getattr(self, "_was_full", False):
                            self._was_full = full
                            if full:
                                log.warning("Hearthstone stopped logging: a log file reached its size limit")
                            self.hub.publish("state", self.full())
                if self.follower.at_end():
                    if self.catching_up:
                        self.catching_up = False
                        self.dirty = True
                        self.pending_advice = True
                    # The panel updates at once; advice waits until the log has been quiet for a moment, because
                    # Hearthstone writes a turn's option list a few lines at a time (asking early saw only "end turn").
                    quiet = time.time() - self.last_power >= self.cfg.get("settle_seconds", 0.35)
                    if self.dirty or (self.pending_advice and quiet):
                        advise = self.pending_advice and quiet
                        self.dirty = False
                        if advise:
                            self.pending_advice = False
                        self.refresh(advise=advise)
            except Exception:  # never let one bad snapshot stop the watcher
                log.exception("watch loop")
            self.stop.wait(0.15 if not self.catching_up else 0)

    def _check_interrupted(self) -> None:
        """A game on screen, no new log lines for a while and Hearthstone gone: it closed or lost its connection
        mid-game. Show that instead of a frozen board, and keep the game in History as unfinished."""
        g = self.power.game
        if self.interrupted or g is None or g.over or g.me is None or self.fixed_dir:
            return
        try:
            old_file = time.time() - (self.follower.dir / "Power.log").stat().st_mtime > 900 if self.follower.dir else False
        except OSError:
            old_file = False
        # last_power is "now" right after a restart reads the log; an old log file says it's been over for a while.
        if (time.time() - self.last_power < self.cfg.get("interrupt_seconds", 20) and not old_file) or self._hs_pid():
            return
        self.interrupted = True
        log.info("Hearthstone closed during a game (%s)", self.game_key(g))
        self._save_game(g, unfinished=True)
        self.refresh(advise=False)

    def _stale(self) -> bool:
        """An interrupted game whose log hasn't been written to for 15 minutes: show the home screen again."""
        try:
            return time.time() - (self.follower.dir / "Power.log").stat().st_mtime > self.cfg.get("stale_seconds", 900)
        except (OSError, TypeError):
            return False

    # ---- events from the parsers ----------------------------------------------------------------
    def _on_power(self, kind: str, game, data=None) -> None:
        if kind == "game_end" and game is not None:
            self._save_game(game)

    def _on_deck_list(self, decks: list[dict]) -> None:
        for d in decks:
            if d.get("deck_id") is not None and d.get("code"):
                self.store.save_deck(d["deck_id"], d.get("name", ""), d["code"])

    def _on_queue(self, deck: dict, how: str) -> None:
        self.queued_deck = {**deck, "how": how, "at": time.time()}
        if deck.get("deck_id") is not None and deck.get("code"):
            self.store.save_deck(deck["deck_id"], deck.get("name", ""), deck["code"])   # newest list, for the Decks tab
        self.store.put("queued_deck", self.queued_deck)
        if not self.catching_up and self.cfg.get("deck_briefs", True):
            self.deck_brief(self.queued_deck)

    # ---- state ----------------------------------------------------------------------------------
    def game_key(self, g) -> str:
        d = self.follower.dir.name if self.follower.dir else "log"
        return f"{d}/{g.started}"

    def refresh(self, advise: bool = True) -> None:
        g = self.power.game
        if g is None or (self.interrupted and self._stale()):
            self.state = {"status": "idle"}
            self.hub.publish("state", self.full())
            return
        gt, ft = g.meta.get("GameType"), g.meta.get("FormatType")
        if not modes.supported(gt):
            # Battlegrounds or Mercenaries: a different game. Say so instead of reading it as a normal game.
            with self.lock:
                self.state = {"status": "unsupported", "key": self.game_key(g),
                              "snapshot": {"game_type": gt, "format": ft, "mode": modes.label(gt, ft), "mode_kind": modes.kind(gt),
                                           "over": g.over}}
            self.hub.publish("state", self.full())
            return
        snap = self.snap.snapshot(g)
        read = analysis.quick_read(snap) if not snap.get("over") else {}
        tracker = self.deck_tracker(g)
        opp = self.opponent_deck(g, snap)
        if opp and read:
            read["opponent_deck"] = opp
        if read:
            try:
                read["past"] = self.opponent_history(g, snap, opp)
            except Exception:
                log.exception("opponent history failed")
        status = "over" if snap.get("over") else "interrupted" if self.interrupted else "game"
        glog = None
        if not self.catching_up:
            try:
                glog = {"timeline": self.snap.timeline(g),
                        "health": [{"round": (h["turn"] + 1) // 2, "me": h["hp"].get(g.me), "them": h["hp"].get(g.them)} for h in g.health_log]}
            except Exception:
                log.exception("game log failed")
        with self.lock:
            self.state = {"status": status, "key": self.game_key(g),
                          "snapshot": snap, "read": read, "tracker": tracker, "log": glog}
        self.hub.publish("state", self.full())
        if advise and not self.catching_up and not snap.get("over") and not self.interrupted:
            self.maybe_advise(g, snap, read, tracker)

    def opponent_history(self, g, snap: dict, opp: dict | None) -> dict | None:
        """Your earlier games against this player (by BattleTag) and against this deck: record, what they played."""
        them = snap.get("them") or {}
        name = them.get("name") or ""
        arch = (opp or {}).get("archetype")
        key = (self.game_key(g), name, arch)
        if getattr(self, "_past", (None,))[0] == key:
            return self._past[1]
        games = [x for x in self.store.games(2000) if x.get("key") != self.game_key(g) and x.get("result") in ("WON", "LOST", "TIED")]
        out: dict = {}
        if name and "UNKNOWN" not in name.upper() and not them.get("ai"):
            same = [x for x in games if x.get("opp_name") == name]
            if same:
                from .history import rec
                out["player"] = {"name": name, **rec(same), "games": [
                    {"key": x["key"], "started": x.get("started"), "result": x.get("result"), "deck": x.get("opp_archetype") or x.get("opp_class"),
                     "cards": sorted({p.get("name") for p in x.get("opp_played") or [] if p.get("name") and p.get("name") != "?"})[:25]}
                    for x in same[:5]]}
        if arch:
            vs = [x for x in games if x.get("opp_archetype") == arch]
            if vs:
                from collections import Counter
                from .history import rec
                seen = {p.get("name") for p in (snap.get("played") or {}).get("them", [])}
                cnt = Counter(n for x in vs for n in {p.get("name") for p in x.get("opp_played") or []
                                                     if p.get("card_id") and self.db.get(p["card_id"]).get("collectible")} if n not in seen)
                ids = {p.get("name"): p.get("card_id") for x in vs for p in x.get("opp_played") or [] if p.get("card_id")}
                out["deck"] = {"archetype": arch, **rec(vs),
                               "likely": [{"name": n, "games": k, "card_id": ids.get(n)} for n, k in cnt.most_common(10)]}
        res = out or None
        self._past = (key, res)
        return res

    def opponent_deck(self, g, snap: dict) -> dict | None:
        """Name the opponent's meta archetype from the cards they've played (cached until they show more)."""
        them = snap.get("them") or {}
        cls = next((k for k, v in {"DEATHKNIGHT": "Death Knight", "DEMONHUNTER": "Demon Hunter"}.items() if v == them.get("class")),
                   (them.get("class") or "").upper())
        ids = sorted({p["card_id"] for p in snap.get("played", {}).get("them", []) if p.get("card_id")})
        key = (self.game_key(g), cls, tuple(ids))
        if self._opp_deck[0] == key:
            return self._opp_deck[1]
        fmt = modes.meta_format(g.meta.get("GameType"), g.meta.get("FormatType"))
        try:
            res = self.meta.identify(cls, ids, fmt) if fmt and (self.store.get(f"meta:{fmt}") or {}).get("decks") else None
        except Exception:
            log.exception("identify failed")
            res = None
        self._opp_deck = (key, res)
        return res

    def deck_tracker(self, g, queued: dict | None = None) -> dict | None:
        """Cards left in my deck: the queued deck list minus the starting cards I've drawn."""
        dq = queued if queued is not None else self.queued_deck
        if not dq or not dq.get("code") or g.me is None:
            return None
        try:
            deck = deckcode.decode(dq["code"])
        except Exception:
            return None
        hero_class = (self.db.get(g.hero(g.me).card_id) if g.hero(g.me) else {}).get("cardClass")
        deck_class = self.db.dbf(deck.heroes[0]).get("cardClass") if deck.heroes else None
        if hero_class and deck_class and hero_class != deck_class:
            return None  # not the deck in this game (e.g. a practice game with another deck)
        left: Counter = Counter()
        info = {}
        for dbf, n in deck.cards.items():
            c = self.db.dbf(dbf)
            left[c.get("name", str(dbf))] += n
            info[c.get("name", str(dbf))] = c
        # The last queued deck isn't always the one in play (Arena, Tavern Brawl, a Practice game with another
        # deck of the same class): cards from the starting deck that aren't in the list mean it's another deck.
        # One stray is allowed, for a card transformed while still in the deck.
        strays = 0
        for eid, zone in g.initial.items():
            ent = g.e(eid)
            if ent is None or ent.controller != g.me or zone not in ("DECK", "HAND"):
                continue
            if ent.card_id and ent.card_id != "GAME_005":
                nm = self.db.name(ent.card_id)
                if nm not in left:
                    strays += 1
                elif zone == "DECK" and ent.zone != "DECK" and left[nm] > 0:
                    left[nm] -= 1
        if strays >= 2:
            return None
        in_deck = len(g.zone(g.me, "DECK"))
        cards = []
        for nm, n in left.items():
            c = info.get(nm, {})
            cards.append({"name": nm, "card_id": c.get("id"), "cost": c.get("cost", 0), "left": n,
                          "total": next((k for d, k in deck.cards.items() if self.db.dbf(d).get("name") == nm), n),
                          "chance": round(100 * n / in_deck) if in_deck else 0})
        cards.sort(key=lambda x: (x["cost"], x["name"]))
        return {"deck": dq.get("name"), "in_deck": in_deck, "cards": cards}

    def full(self) -> dict:
        with self.lock:
            return {**self.state, "advice": self.advice, "history": list(self.history), "status_info": self.status()}

    def status(self) -> dict:
        return {"download": getattr(self, "download", None), "provider": self.provider.label(), "provider_name": self.provider.name, "auto": self.cfg.get("auto"),
                "mode": self.cfg.get("mode"), "log_dir": str(self._log_dir() or ""), "game_dir": str(self.game_dir or ""),
                "log_config_ok": log_config_ok(self.log_config) if self.log_config else None, "log_full": self._log_full(),
                "cards": len(self.db.by_id), "queued_deck": (self.queued_deck or {}).get("name"),
                "catching_up": self.catching_up, "collection": len(self.collection.cards),
                "collection_at": self.collection.read_at, "collection_error": self.collection.error,
                "dust": self.collection.dust, "hs_running": bool(self._hs_pid()), "wallet": self._wallet()}

    def _log_full(self) -> bool:
        """Hearthstone is running but stopped writing Power.log for a minute while some log file sits at the size
        limit: it has stopped logging until it restarts."""
        d = self._log_dir()
        if not d or not self._hs_pid():
            return False
        try:
            if time.time() - (d / "Power.log").stat().st_mtime < 60:
                return False
            return any(f.stat().st_size >= LOG_FULL_BYTES for f in d.glob("*.log"))
        except OSError:
            return False

    def _wallet(self) -> dict:
        """Header chips: gold, dust, rewards-track level and today's quests."""
        d = self.economy.data or {}
        cur = d.get("currencies") or {}
        t = next((x for x in d.get("tracks", []) if x.get("type") == 1), {}) or {}
        daily = [q for q in d.get("quests", []) if q.get("track") == 1 and q.get("status") in ("new", "active")]
        return {"gold": cur.get("gold"), "dust": cur.get("dust", self.collection.dust), "level": t.get("level"),
                "xp": t.get("xp"), "xp_needed": t.get("xp_needed"), "quests": len(daily),
                "quest_xp": sum(q.get("xp", 0) for q in daily)}

    _hs = (0.0, None)

    def _hs_pid(self):
        """Hearthstone's process id, rechecked at most every 10 s (it scans /proc)."""
        from .memreader import find_pid
        t, pid = self._hs
        if time.time() - t > 10:
            try:
                pid = find_pid()
            except Exception:
                pid = None
            self._hs = (time.time(), pid)
        return pid

    # ---- when to ask ----------------------------------------------------------------------------
    def maybe_advise(self, g, snap: dict, read: dict, tracker: dict | None) -> None:
        if not self.cfg.get("auto"):
            return
        trig = self.cfg.get("triggers", {})
        key = self.game_key(g)
        ch = snap.get("choice")
        if ch:
            if ch["type"] == "MULLIGAN":
                if trig.get("mulligan", True) and len(ch["cards"]) >= 3:
                    self.submit_game(("mull", key), "Mulligan", g, snap, read, tracker)
            elif trig.get("choice", True):
                label = f"Pick: {ch.get('source') or 'choice'}"
                names = [c.get("name") or "?" for c in ch.get("cards", [])]
                if len(names) == 1:
                    self.local_advice(("choice", key, ch["id"]), label, g, f"Pick {names[0]}", "It's the only option.")
                    return
                # Some cards make you pick again and again from what's left (Deathwing, Worldbreaker): tell the AI
                # what's already been picked, so the picks follow one plan.
                ckey = (key, g.turn, ch.get("source"))
                prev = self.choice_chain.get(ckey)
                self.choice_chain[ckey] = names
                extra = None
                if prev and set(names) < set(prev):
                    picked = [n for n in prev if n not in names]
                    done = self.choice_chain.setdefault(ckey + ("picked",), [])
                    done.extend(picked)
                    extra = [f"NOTE: this is pick {len(done) + 1} in a row from {ch.get('source')}; you already picked "
                             f"{', '.join(done)} (in that order) and they have happened. Choose the best of what's left."]
                self.submit_game(("choice", key, ch["id"]), label, g, snap, read, tracker, extra=extra)
            return
        if snap.get("current") != "me" or not (snap.get("actions") or snap.get("can_end_turn")) or not trig.get("turn", True):
            return
        if snap.get("step") not in ("MAIN_ACTION", "MAIN_START", "MAIN_START_TRIGGERS", "MAIN_READY", ""):
            return
        if getattr(g, "options_turn", None) != g.turn:
            return  # this turn's option list hasn't been printed yet
        hand = {c.get("card_id") for c in snap["me"].get("hand", [])}
        tkey = (key, g.turn)
        plan = self.turn_plans.get(tkey)
        if plan is None:
            self.turn_plans[tkey] = {"hand": hand, "n": 0}
            if not snap.get("actions"):
                # Nothing can be played or attacked with: no need to ask the AI.
                self.local_advice(("turn", key, g.turn, 0), f"Turn {snap.get('round')}", g,
                                  "End turn", "Nothing in your hand is playable and nothing can attack this turn.")
                return
            self.submit_game(("turn", key, g.turn, 0), f"Turn {snap.get('round')}", g, snap, read, tracker)
            return
        new_cards = hand - plan["hand"]
        playable_new = [a for a in snap.get("actions", []) if a["kind"] == "play"
                        and any(c.get("id") == a["id"] and c.get("card_id") in new_cards for c in snap["me"].get("hand", []))]
        if new_cards and not playable_new:
            plan["hand"] |= hand   # new cards you can't play this turn don't change the plan: no AI call
            return
        if new_cards and plan["n"] < self.cfg.get("replans_per_turn", 2):
            plan["n"] += 1
            plan["hand"] = hand
            names = ", ".join(self.db.name(c) for c in new_cards if c)
            self.submit_game(("turn", key, g.turn, plan["n"]), f"Turn {snap.get('round')} (new: {names})", g, snap, read,
                             tracker, extra=[f"NOTE: the turn is under way; you just got {names}. Re-plan from here."])
        else:
            plan["hand"] |= hand

    def local_advice(self, key, label: str, g, do: str, why: str) -> None:
        """An answer that needs no AI (e.g. nothing is playable)."""
        if key in self.done_keys:
            return
        self.done_keys.add(key)
        adv = {"label": label, "kind": "game", "status": "done", "started": time.time(), "seconds": 0,
               "provider": "rules (no AI call)", "answer": {"do": do, "why": why, "raw": f"DO: {do}\nWHY: {why}", "steps": []},
               "context": {"game": self.game_key(g), "turn": g.turn}}
        self.set_advice(adv, final=True)

    def submit_game(self, key, label: str, g, snap: dict, read: dict, tracker: dict | None, extra: list | None = None,
                    force: bool = False) -> None:
        if key in self.done_keys and not force:
            return
        self.done_keys.add(key)
        lines = list(extra or [])
        if snap.get("current") != "me" and not snap.get("choice"):
            lines.append("NOTE: it's the OPPONENT's turn, so you can't act now. In DO, say what they will most likely do "
                         "this turn; in NEXT, plan your coming turn.")
        if tracker and tracker.get("cards"):
            left = [c for c in tracker["cards"] if c["left"] > 0]
            lines.append("YOUR DECK (cards left): " + ", ".join(f"{c['left']}x {c['name']} ({c['cost']})" for c in left))
        earlier = [h for h in self.history if (h.get("context") or {}).get("game") == self.game_key(g)
                   and (h.get("context") or {}).get("turn") == g.turn and h.get("status") == "done"
                   and str(h.get("label", "")).startswith(("Turn", "Asked")) and h.get("provider") != "rules (no AI call)"]
        if earlier:
            lines.append("EARLIER ADVICE THIS TURN (say what changed if you change the plan): "
                         + " | ".join((h.get("answer") or {}).get("do", "") for h in earlier[:3]))
        opp = (read or {}).get("opponent_deck")
        mine = self._my_archetype()
        if opp and mine:
            mu = self.meta.matchup(mine, opp["archetype"])
            if mu:
                lines.append(f"MATCHUP (HSReplay Bronze-Gold): {mine} vs {opp['archetype']}: you win {mu['win_rate']:.0f}% "
                             f"over {mu['games']} games" + (" (favoured: play to your plan)" if mu["win_rate"] >= 53 else
                             " (unfavoured: look for the line that beats their plan)" if mu["win_rate"] <= 47 else " (even)"))
        if opp:
            lines.append(f"OPPONENT'S LIKELY DECK: {opp['archetype']} (HSReplay meta; {opp['matched']} of {opp['shown']} shown cards match). "
                         f"Cards that deck also runs: {', '.join(opp['likely_cards'][:15])}")
        past = (read or {}).get("past") or {}
        if past.get("player"):
            pl = past["player"]
            lines.append(f"YOU'VE PLAYED THIS OPPONENT BEFORE: {pl['won']}-{pl['lost']}; " + "; ".join(
                f"{x['result'].lower()} vs their {x['deck']} ({', '.join(x['cards'][:10])})" for x in pl["games"][:3]))
        if past.get("deck") and past["deck"]["games"] >= 2:
            dk = past["deck"]
            lines.append(f"YOUR RECORD VS {dk['archetype']}: {dk['won']}-{dk['lost']}" + (
                "; in your games it also played: " + ", ".join(f"{x['name']} ({x['games']})" for x in dk["likely"][:8]) if dk["likely"] else ""))
        pb = self.playbook_text(prompts.game_prompt(snap, read, lines) + " " + (self.queued_deck or {}).get("name", ""))
        prefix = [self.deck_plan_text(tracker), pb]
        prompt = prompts.game_prompt(snap, read, lines, prefix=prefix)
        kw = self.keywords.explain(prompt, snap.get("me", {}).get("class", ""))
        if kw:
            prompt = prompts.game_prompt(snap, read, lines, prefix=prefix + [kw])
        names = sorted({c["name"] for c in snap.get("me", {}).get("hand", []) + snap.get("me", {}).get("board", [])
                        if c.get("name") and not c.get("hidden")} | ({(snap["me"].get("hero_power") or {}).get("name")} - {None}))
        hard = bool(read.get("lethal", {}).get("lethal") or read.get("swing", {}).get("danger"))
        system = prompts.system(self.cfg.get("mode", "normal"), prompts.knowledge(Path(self.cfg["knowledge_dir"])))
        self.submit(Job(key, "game", label, prompt, system, {"game": self.game_key(g), "turn": g.turn, "hard": hard,
                                                             "cards": names, "snap": snap}))

    def ask_again(self) -> None:
        g = self.power.game
        if g is None:
            return
        if self.interrupted:
            self.local_advice(("interrupted", self.game_key(g), time.time()), "Asked", g, "Nothing to play right now",
                              "Hearthstone closed during this game. Start it again: it puts you back in the game if "
                              "it's still running, and the advice picks up from there.")
            return
        s = self.state
        if s.get("status") == "unsupported":
            return
        self.submit_game(("manual", time.time()), "Asked", g, s.get("snapshot", {}), s.get("read", {}), s.get("tracker"),
                         force=True)

    def submit(self, job: Job) -> None:
        with self.job_cv:
            if self.current is not None:
                self.current.cancel.set()   # the newest decision wins
            self.next_job = job
            self.job_cv.notify()

    def worker(self) -> None:
        while not self.stop.is_set():
            with self.job_cv:
                while self.next_job is None and not self.stop.is_set():
                    self.job_cv.wait(0.5)
                if self.stop.is_set():
                    return
                job, self.next_job = self.next_job, None
                self.current = job
            try:
                self.run_job(job)
            except Exception:
                log.exception("job failed")
            finally:
                with self.job_cv:
                    self.current = None

    def run_job(self, job: Job) -> None:
        t0 = time.time()
        hard = job.context.get("hard")
        ctx = {k: v for k, v in job.context.items() if k != "snap"}   # the snapshot is big: keep it out of the panel feed
        adv = {"label": job.label, "kind": job.kind, "status": "thinking", "started": t0, "context": ctx,
               "provider": self.provider.label() + (f" · {self.cfg.get('hard_effort')} for a hard spot" if hard else "")}
        self.set_advice(adv)
        try:
            llm._usage.value = None
            text = self.provider.ask(job.system, job.prompt, cancel=job.cancel, timeout=self.cfg.get("timeout", 90),
                                     effort=self.cfg.get("hard_effort") if hard else None)
            ans = prompts.parse_answer(text)
            snap = job.context.get("snap")
            issues = analysis.check_plan(snap, ans.get("steps") or [], ans.get("do", "")) if snap and job.kind == "game" else []
            if issues and not job.cancel.is_set():
                # One correction round: the game state proves the plan can't be done as written.
                fix = (job.prompt + "\n\nYOUR PREVIOUS ANSWER:\n" + text + "\n\nPROBLEM: " + "; ".join(issues)
                       + ". Give a corrected answer in the same format.")
                text = self.provider.ask(job.system, fix, cancel=job.cancel, timeout=self.cfg.get("timeout", 90))
                ans = prompts.parse_answer(text)
                adv["corrected"] = issues
            adv.update(status="done", answer=ans, seconds=round(time.time() - t0, 1), usage=llm.last_usage())
            do = (adv["answer"].get("do") or "").lower()
            if job.context.get("cards"):
                # Which of your cards the advice told you to use (skipping "don't play X").
                ctx["named"] = [n for n in job.context["cards"] if n.lower() in do
                                and f"don't {n.lower()}" not in do and f"not {n.lower()}" not in do]
        except llm.Cancelled:
            adv.update(status="superseded", seconds=round(time.time() - t0, 1))
        except Exception as e:
            adv.update(status="error", error=str(e), seconds=round(time.time() - t0, 1))
        self.set_advice(adv, final=True)
        self._log_advice(job, adv)

    def set_advice(self, adv: dict, final: bool = False) -> None:
        with self.lock:
            self.advice = dict(adv)
            if final and adv["status"] in ("done", "error"):
                self.history.appendleft(dict(adv))
        self.hub.publish("advice", {"advice": self.advice, "history": list(self.history)})

    def _log_advice(self, job: Job, adv: dict) -> None:
        try:
            with open(self.advice_log, "a") as fh:
                fh.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "label": job.label, "prompt": job.prompt,
                                     "status": adv["status"], "answer": (adv.get("answer") or {}).get("raw"),
                                     "error": adv.get("error"), "seconds": adv.get("seconds"),
                                     "provider": adv["provider"], "usage": adv.get("usage")}) + "\n")
        except OSError:
            pass

    # ---- history --------------------------------------------------------------------------------
    @staticmethod
    def _epoch(session: str, ts: str, after: float | None = None) -> float | None:
        """A log time (HH:MM:SS.fffffff, local) as a Unix time, using the session folder's date
        (Hearthstone_YYYY_MM_DD_HH_MM_SS). Rolls over midnight when the time is before the session start."""
        import datetime as dt
        import re as _re
        m = _re.search(r"(\d{4})_(\d\d)_(\d\d)_(\d\d)_(\d\d)_(\d\d)", session or "")
        t = _re.match(r"(\d\d):(\d\d):(\d\d)(?:\.(\d+))?", ts or "")
        if not m or not t:
            return None
        start = dt.datetime(*map(int, m.groups()))
        when = start.replace(hour=int(t.group(1)), minute=int(t.group(2)), second=int(t.group(3)))
        if when < start - dt.timedelta(minutes=1):
            when += dt.timedelta(days=1)
        e = when.timestamp()
        if after is not None and e < after:
            e += 86400
        return e

    def adherence(self, key: str, g) -> list[dict]:
        """Turn advice in this game and whether you played the cards it named, that turn."""
        played_by_turn: dict[int, set] = {}
        for p in g.plays:
            if p.player == g.me and p.kind in ("PLAY", "ATTACK", "POWER"):
                ent = g.e(p.entity)
                cid = p.card_id or (ent.card_id if ent else "")
                if cid:
                    played_by_turn.setdefault(p.turn, set()).add(self.db.name(cid))
        out = []
        for h in reversed(list(self.history)):
            c = h.get("context") or {}
            if c.get("game") != key or h.get("status") != "done" or h.get("kind") != "game" or not c.get("named"):
                continue
            named = c["named"]
            names = played_by_turn.get(c.get("turn"), set())
            done = {n.lower() for n in names}
            hit = [n for n in named if n.lower() in done]
            out.append({"turn": (int(c.get("turn") or 0) + 1) // 2, "label": h.get("label"),
                        "do": (h.get("answer") or {}).get("do", ""), "named": named, "followed": hit,
                        "played": sorted(names),
                        "rate": round(len(hit) / len(named), 2)})
        return out

    def _original(self, g, session: str):
        """For a game the log joined mid-way (a reconnect after Hearthstone restarted): the same game from the
        session before, cut off unfinished. Returns (session, Game) or None."""
        def cls(x, pid):
            h = x.hero(pid)
            return str(h.get("CLASS", "")) if h is not None else ""

        def match(o):
            if o.over or o.me is None or o.names.get(o.me) != g.names.get(g.me):
                return False
            a, b = o.names.get(o.them, ""), g.names.get(g.them, "")
            if a and b and "UNKNOWN" not in a and "UNKNOWN" not in b:
                return a == b
            return cls(o, o.them) == cls(g, g.them)  # the opponent's name may not be known yet
        for sess, o in reversed(self.unfinished):
            if sess != session and match(o):
                return sess, o
        from .paths import log_sessions
        dirs = [d for d in log_sessions(self.game_dir) if d.name < session] if not self.fixed_dir else []
        if not dirs or not (dirs[-1] / "Power.log").is_file():
            return None
        pp = PowerParser()
        try:
            with open(dirs[-1] / "Power.log", encoding="utf-8", errors="replace") as f:
                for line in f:
                    pp.feed(line)
        except OSError:
            return None
        o = pp.game
        return (dirs[-1].name, o) if o is not None and match(o) else None

    def _save_game(self, g, session: str | None = None, queued: dict | None = None, backfill: bool = False,
                   unfinished: bool = False) -> None:
        """Save a finished game to History. unfinished: Hearthstone closed mid-game; saved as UNFINISHED (not in the
        win/loss record) and replaced if the game is finished later after a reconnect."""
        session = session or (self.follower.dir.name if self.follower.dir else "log")
        key = f"{session}/{g.started}"
        if key in self.saved_games or g.me is None or not modes.supported(g.meta.get("GameType")):
            return
        if unfinished:
            old = self.store.game(key)
            if old and old.get("result") in ("WON", "LOST", "TIED"):
                return
        else:
            self.saved_games.add(key)
        try:
            orig = self._original(g, session) if g.reconnected and not unfinished else None
            if orig is not None:
                # One History entry for the whole game: the start, mulligan and early turns come from the session
                # that was cut off, the end from the reconnect.
                osess, og = orig
                okey = f"{osess}/{og.started}"
                if self.store.game(key):
                    self.store.delete_game(key)
                log.info("reconnected game %s joined to %s", key, okey)
            elif (backfill or self.catching_up) and not unfinished and self.store.game(key):
                return
            snap = self.snap.snapshot(g)
            me, them = snap.get("me", {}), snap.get("them", {})
            dq = self.queued_deck if queued is None else queued
            dq = dq or {}
            tracker_ok = self.deck_tracker(g, dq) is not None
            started = self._epoch(session, g.started)
            ended = self._epoch(session, g.ended_ts, after=started) if g.ended_ts else None
            if unfinished and not ended and g.last_ts:
                ended = self._epoch(session, g.last_ts, after=started)
            fmt = modes.meta_format(g.meta.get("GameType"), g.meta.get("FormatType"))
            cls = next((k for k, v in {"DEATHKNIGHT": "Death Knight", "DEMONHUNTER": "Demon Hunter"}.items() if v == them.get("class")),
                       (them.get("class") or "").upper())
            try:
                arch = self.meta.identify(cls, [p["card_id"] for p in snap["played"]["them"] if p.get("card_id")], fmt) if fmt else None
            except Exception:
                arch = None
            hp = []
            for h in g.health_log:
                hp.append({"round": (h["turn"] + 1) // 2, "turn": h["turn"], "me": h["hp"].get(g.me), "them": h["hp"].get(g.them)})
            row = {"key": key, "session": session, "started": started, "ended": ended,
                   "duration": int(ended - started) if started and ended else None,
                   "game_type": str(g.meta.get("GameType", "")), "format": str(g.meta.get("FormatType", "")),
                   "my_class": me.get("class"), "my_hero": me.get("hero_name"), "opp_class": them.get("class"),
                   "opp_hero": them.get("hero_name"), "opp_name": them.get("name"), "opp_ai": int(bool(them.get("ai"))),
                   "deck_name": dq.get("name") if tracker_ok else None, "deck_code": dq.get("code") if tracker_ok else None,
                   "deck_id": dq.get("deck_id") if tracker_ok else None,
                   "first": 1 if snap.get("first") == "me" else 0, "result": g.result(g.me), "turns": snap.get("round"),
                   "mulligan": {"offered": [self.db.name(g.e(e).card_id) for e in g.mulligan.get(g.me, []) if g.e(e)],
                                "kept": [self.db.name(g.e(e).card_id) for e in g.mulligan_kept.get(g.me, []) if g.e(e)]},
                   "my_played": snap["played"]["me"], "opp_played": snap["played"]["them"],
                   "timeline": self.snap.timeline(g), "health": hp,
                   "opp_archetype": (arch or {}).get("archetype") or self.meta.tribe_label(
                       them.get("class") or "", [p["card_id"] for p in snap["played"]["them"] if p.get("card_id")]),
                   "advice": self.adherence(key, g) if not backfill else [],
                   "conceded": "me" if g.conceded == g.me else "them" if g.conceded is not None else None}
            row["final"] = self._final_state(snap)
            if unfinished:
                row["result"] = "UNFINISHED"
            if orig is not None:
                osnap = self.snap.snapshot(og)
                ohp = [{"round": (h["turn"] + 1) // 2, "turn": h["turn"], "me": h["hp"].get(og.me), "them": h["hp"].get(og.them)}
                       for h in og.health_log]
                ostart = self._epoch(osess, og.started)
                opp_ids = [p["card_id"] for p in osnap["played"]["them"] + snap["played"]["them"] if p.get("card_id")]
                try:
                    arch = self.meta.identify(cls, opp_ids, fmt)
                except Exception:
                    arch = None
                row.update(key=okey, session=osess, started=ostart,
                           duration=int(ended - ostart) if ostart and ended else None,
                           my_class=row["my_class"] or (osnap.get("me") or {}).get("class"),
                           first=1 if osnap.get("first") == "me" else 0,
                           mulligan={"offered": [self.db.name(og.e(e).card_id) for e in og.mulligan.get(og.me, []) if og.e(e)],
                                     "kept": [self.db.name(og.e(e).card_id) for e in og.mulligan_kept.get(og.me, []) if og.e(e)]},
                           my_played=osnap["played"]["me"] + snap["played"]["me"],
                           opp_played=osnap["played"]["them"] + snap["played"]["them"],
                           timeline=self.snap.timeline(og) + self.snap.timeline(g), health=ohp + hp,
                           opp_archetype=(arch or {}).get("archetype") or self.meta.tribe_label(them.get("class") or "", opp_ids),
                           advice=(self.adherence(okey, og) + self.adherence(key, g)) if not backfill else [])
                self.saved_games.add(okey)
            self.store.save_game(row)
            self.hub.publish("history", {"saved": key})
            if self.cfg.get("auto_review") and not self.catching_up and not backfill:
                self.review(key)
        except Exception:
            log.exception("saving the game failed")

    @staticmethod
    def _final_state(snap: dict) -> dict:
        """The board when the game ended (for the concession breakdown): health, board power, cards in hand."""
        me, them = snap.get("me") or {}, snap.get("them") or {}
        power = lambda sd: sum(m.get("attack", 0) for m in sd.get("board") or [])
        try:
            sw = analysis.their_swing(snap)
        except Exception:
            sw = {}
        return {"me_hp": (me.get("health") or 0) + (me.get("armor") or 0), "them_hp": (them.get("health") or 0) + (them.get("armor") or 0),
                "me_power": power(me), "them_power": power(them), "me_minions": len(me.get("board") or []),
                "them_minions": len(them.get("board") or []), "me_hand": me.get("hand_count"), "them_hand": them.get("hand_count"),
                "swing": sw.get("damage"), "dead": bool(sw.get("danger")), "round": snap.get("round")}

    def backfill(self) -> int:
        """Save games from older Hearthstone sessions (their Power.log files) that aren't in the history yet."""
        from .logtail import LineTailer  # noqa: F401  (same reader family; plain file reads here)
        from .paths import log_sessions
        from .power import PowerParser
        n = 0
        cur = self.follower.dir
        for d in log_sessions(self.game_dir) if not self.fixed_dir else []:
            if d == cur or self.store.get(f"backfilled:{d.name}") or not (d / "Power.log").is_file():
                continue
            queued: dict = {}
            dp = DecksParser(on_queue=lambda deck, how, q=queued: q.update(deck))
            games: list = []
            pp = PowerParser(lambda kind, game, data=None: games.append((game, dict(queued))) if kind == "game_end" else None)
            try:
                if (d / "Decks.log").is_file():
                    for line in open(d / "Decks.log", encoding="utf-8", errors="replace"):
                        dp.feed(line)
                # Decks.log and Power.log are separate files; the deck queued last before each game is the best guess.
                for line in open(d / "Power.log", encoding="utf-8", errors="replace"):
                    pp.feed(line)
                for game, q in games:
                    before = len(self.saved_games)
                    self._save_game(game, session=d.name, queued=q or None, backfill=True)
                    n += len(self.saved_games) - before
                last = pp.game
                if last is not None and not last.over and last.me is not None:
                    # The session ended mid-game (Hearthstone closed or lost its connection).
                    self._save_game(last, session=d.name, queued=dict(queued) or None, backfill=True, unfinished=True)
                self.store.put(f"backfilled:{d.name}", True)
            except OSError:
                continue
        return n

    def review(self, key: str) -> None:
        g = self.store.game(key)
        if not g:
            return
        tl = g.get("timeline") or []
        lines = [f"Game: {modes.label(g.get('game_type'), g.get('format'))}, {g.get('my_class')} ({g.get('deck_name') or 'deck'}) vs "
                 f"{g.get('opp_class')}{' (' + g['opp_archetype'] + ')' if g.get('opp_archetype') else ''}, "
                 f"{'went first' if g.get('first') else 'went second'}, result {g.get('result')} after {g.get('turns')} turns"
                 + (" (you conceded)" if g.get("conceded") == "me" else " (they conceded)" if g.get("conceded") == "them" else "") + ".",
                 f"Mulligan: offered {', '.join((g.get('mulligan') or {}).get('offered', []))}; kept {', '.join((g.get('mulligan') or {}).get('kept', []))}."]
        if tl:
            by: dict = {}
            for e in tl:
                by.setdefault((e["round"], e["who"]), []).append(e["kind"].replace("play", "").strip() + (" " if e["kind"] != "play" else "") + e["name"]
                                                                  + (f" → {e['target']}" if e.get("target") else ""))
            for (rnd, who), evs in sorted(by.items(), key=lambda x: (x[0][0], x[0][1] != ("me" if g.get("first") else "them"))):
                lines.append(f"T{rnd} {'You' if who == 'me' else 'Opp'}: " + "; ".join(evs))
        else:
            lines.append("Your plays: " + ", ".join(f"T{p['turn']} {p['name']}" for p in g.get("my_played") or []))
            lines.append("Opponent's plays: " + ", ".join(f"T{p['turn']} {p['name']}" for p in g.get("opp_played") or []))
        hp = g.get("health") or []
        if hp:
            lines.append("Health by turn (you/them): " + ", ".join(f"T{h['round']} {h['me']}/{h['them']}" for h in hp[1::2]))
        adv = g.get("advice") or []
        if adv:
            lines.append("Advice given: " + " | ".join(f"T{a['turn']}: {a['do']} (followed {int(100 * a['rate'])}%)" for a in adv[:10]))
        self.submit_side(f"gamereview:{key}", f"Review: {g.get('my_class')} vs {g.get('opp_class')}", "\n".join(lines),
                         prompts.REVIEW_SYSTEM, {"review": key})

    def unreviewed(self) -> list[str]:
        """Finished games with a timeline and no review yet, newest first."""
        with self.store.lock:
            done = {r[0] for r in self.store.db.execute("SELECT key FROM reports WHERE key LIKE 'gamereview:%'")}
        return [g["key"] for g in self.store.games(500) if g.get("result") in ("WON", "LOST") and g.get("timeline")
                and f"gamereview:{g['key']}" not in done]

    def review_backlog(self, limit: int = 10) -> int:
        keys = self.unreviewed()[:limit]
        for k in keys:
            self.review(k)
        return len(keys)

    # ---- playbook: see learning.py ----------------------------------------------------------------
    def playbook_text(self, prompt: str = "") -> str:
        return self.learning.prompt_text("game", prompt)

    def deck_plan_text(self, tracker: dict | None) -> str:
        """The researched game plan for the deck you're playing (see deck_brief), if there is one."""
        dq = self.queued_deck or {}
        if not tracker or not dq.get("code"):
            return ""
        b = self.store.get(f"deckbrief:{dq['code']}")
        if not b or not b.get("text"):
            self.deck_brief(dq)          # make one in the background for next time
            return ""
        return "YOUR DECK'S GAME PLAN (researched):\n" + b["text"]

    def _my_archetype(self) -> str | None:
        dq = self.queued_deck or {}
        if not dq.get("code"):
            return None
        if dq.get("_arch_code") != dq["code"]:
            try:
                d = deckcode.decode(dq["code"])
                cls = self.db.dbf(d.heroes[0]).get("cardClass", "") if d.heroes else ""
                dq["_arch"] = self.meta.which_archetype(d.cards, cls)
            except Exception:
                dq["_arch"] = None
            dq["_arch_code"] = dq["code"]
        return dq.get("_arch")

    def meta_note(self, archetype: str | None, fmt: str = "Standard") -> str:
        """Statistics for your archetype: overall and vs-field win rate, best and worst common matchups."""
        if not archetype:
            return ""
        try:
            v = self.meta.vs_field(archetype, fmt)
        except Exception:
            v = None
        if not v:
            return ""
        fmtm = lambda rows: ", ".join(f"{r['vs']} {r['win_rate']:.0f}%" for r in rows)
        common = ", ".join(f"{r['vs']} ({r['share']:.1f}% of games, you win {r['win_rate']:.0f}%)" for r in v["common"][:8])
        return (f"STATISTICS (HSReplay, ranked Bronze-Gold): {archetype} wins {v['overall']:.1f}% overall, {v['expected']:.1f}% vs the "
                f"current field. Best matchups: {fmtm(v['best'])}. Worst: {fmtm(v['worst'])}. Most common opponents: {common}.")

    def deck_brief(self, dq: dict, force: bool = False) -> str | None:
        """Ask the AI once per deck for a compact game plan (side lane), using the deck, keywords and matchup stats."""
        code = dq.get("code")
        if not code or (not force and self.store.get(f"deckbrief:{code}")):
            return None
        key = f"deckbrief:{code}"
        if key in self.reports and self.reports[key].get("status") in ("queued", "thinking"):
            return key
        try:
            deck = self.lib.from_code(code)
            deck["name"] = dq.get("name") or deck.get("name") or "deck"
            arch = self.meta.which_archetype({int(k): v for k, v in deck["cards"].items()}, deck["cls"], deck.get("fmt", "Standard"))
            text = " ".join(e["text"] for e in self.lib.analyze(deck)["cards"])
            from .snapshot import CLASS_NAMES as _CN
            prompt = autobuild.brief_prompt(self.lib, deck, self.meta_note(arch, deck.get("fmt", "Standard")),
                                            self.keywords.explain(text, _CN.get(deck["cls"], "")))
        except Exception:
            log.exception("deck brief prompt failed")
            return None
        self.submit_side(key, f"Game plan: {deck['name']}", prompt, autobuild.BRIEF_SYSTEM,
                         {"brief": {"code": code, "archetype": arch}})
        return key

    def _advice_lines(self) -> list[str]:
        try:
            return self.advice_log.read_text().splitlines()[-400:]
        except OSError:
            return []

    # ---- settings -------------------------------------------------------------------------------
    def set_provider(self, name: str) -> None:
        self.cfg["provider"] = name
        self.provider = llm.make(self.cfg)
        save_config(self.cfg, self.config_path)
        self.hub.publish("state", self.full())

    def set_option(self, key: str, value) -> None:
        self.set_setting(key, value)

    def set_setting(self, key: str, value) -> dict:
        """Change one setting from the panel (validated), save the config and apply it."""
        if key not in SETTINGS:
            return {"ok": False, "error": f"unknown setting {key}"}
        kind, allowed = SETTINGS[key]
        try:
            if kind == "bool":
                value = bool(value)
            elif kind == "int":
                value = int(value)
                if not allowed[0] <= value <= allowed[1]:
                    raise ValueError(f"must be {allowed[0]}-{allowed[1]}")
            elif kind == "enum":
                if value not in allowed:
                    raise ValueError(f"must be one of {', '.join(allowed)}")
            elif kind == "str":
                value = (str(value or "").strip() or None)
            elif kind == "sets":
                value = [str(x) for x in value] if value else None
        except (TypeError, ValueError) as e:
            return {"ok": False, "error": str(e)}
        if "." in key:
            top, sub = key.split(".", 1)
            self.cfg.setdefault(top, {})[sub] = value
        else:
            self.cfg[key] = value
        if key == "provider" or key.split(".")[0] in ("codex", "claude", "agy"):
            self.provider = llm.make(self.cfg)
        if key == "meta_min_games":
            self.meta.min_games = value
        if key == "standard_sets":
            from .library import STANDARD_SETS
            self.lib.standard = list(value or STANDARD_SETS)
        save_config(self.cfg, self.config_path)
        self.hub.publish("state", self.full())
        if key.startswith("overlay.") and self._overlay_open():
            self.overlay("open")  # reopen it the new way
        return {"ok": True, "restart": key == "port"}

    def _overlay_open(self) -> bool:
        from .overlay import UNIT
        return bool(shutil.which("systemctl")) and \
            subprocess.run(["systemctl", "--user", "is-active", "--quiet", UNIT]).returncode == 0

    def overlay(self, action: str = "toggle") -> dict:
        """Pop out ("open": a fresh mini panel), close ("close") or hide/show ("toggle")."""
        from .overlay import toggle
        return toggle(self.cfg, action if action in ("open", "close", "toggle") else "toggle")

    def settings_view(self) -> dict:
        from .library import STANDARD_SETS
        from .paths import CACHE as _C, DATA as _D
        vals = {}
        for k in SETTINGS:
            if "." in k:
                top, sub = k.split(".", 1)
                vals[k] = (self.cfg.get(top) or {}).get(sub)
            else:
                vals[k] = self.cfg.get(k)
        vals["standard_sets"] = self.lib.standard
        meta = {f: (self.store.get(f"meta:{f}") or {}).get("at") for f in ("Standard", "Wild")}
        notes = Path(self.cfg["knowledge_dir"]) / "player.md"
        return {"values": vals, "schema": {k: [v[0], v[1]] for k, v in SETTINGS.items()}, "default_standard": STANDARD_SETS,
                "sets": self.lib.sets(), "status": self.status(), "meta_fetched": meta,
                "card_db": {"cards": len(self.db.by_id), "path": str(self.db.path),
                            "updated": self.db.path.stat().st_mtime if self.db.path.is_file() else None},
                "paths": {"game": str(self.game_dir or ""), "logs": str(self._log_dir() or ""), "log_config": str(self.log_config or ""),
                          "database": str(self.store.path), "cache": str(_C), "advice_log": str(self.advice_log),
                          "notes": str(notes), "config": str(self.config_path or CONFIG)},
                "notes": notes.read_text() if notes.is_file() else "",
                "home": str(Path.home()),
                "notes_example": (notes.parent / "player.example.md").read_text() if (notes.parent / "player.example.md").is_file() else ""}

    def save_notes(self, text: str) -> dict:
        notes = Path(self.cfg["knowledge_dir"]) / "player.md"
        notes.parent.mkdir(parents=True, exist_ok=True)
        if len(text) > 20000:
            return {"ok": False, "error": "notes are limited to 20,000 characters (they go into every AI question)"}
        notes.write_text(text)
        return {"ok": True}

    def action(self, name: str, arg=None) -> dict:
        """Settings-page buttons."""
        if name == "card_db":
            ok = self.db.refresh()
            self.lib._cards = None
            return {"ok": ok, "cards": len(self.db.by_id)}
        if name == "meta":
            v = self.meta.view(str(arg or "Standard"), force=True)
            return {"ok": not v.get("error"), "error": v.get("error"), "archetypes": len(v.get("archetypes", []))}
        if name == "collection":
            return self.collection.refresh()
        if name == "account":
            return self.economy.refresh()
        if name == "logs":
            return self.setup_logging()
        if name == "images":
            return self.download_images(str(arg or "decks"))
        if name == "images_stop":
            self._dl_stop = True
            return {"ok": True}
        if name == "test_ai":
            t0 = time.time()
            try:
                text = self.provider.ask("Reply with exactly: OK", "Say OK.", timeout=60)
                return {"ok": True, "answer": text[:200], "seconds": round(time.time() - t0, 1), "provider": self.provider.label()}
            except Exception as e:
                return {"ok": False, "error": str(e), "provider": self.provider.label()}
        return {"ok": False, "error": f"unknown action {name}"}

    # ---- card images ----------------------------------------------------------------------------
    def download_images(self, which: str) -> dict:
        """Fetch card pictures ahead of time (your decks, the meta decks, or every card you own) in the background,
        so tabs open without waiting. One download at a time; progress in status()['download']."""
        if (getattr(self, "download", None) or {}).get("running"):
            return {"ok": False, "error": "a download is already running"}
        ids: list[str] = []
        if which in ("decks", "all"):
            for d in self.store.decks():
                try:
                    ids += [self.db.dbf(int(k)).get("id") for k in self.lib.from_code(d["code"])["cards"]]
                except Exception:
                    pass
            for b in self.builds.list():
                ids += [self.db.dbf(int(k)).get("id") for k in b["cards"]]
        if which in ("meta", "all"):
            for fmt in ("Standard", "Wild"):
                for d in (self.store.get(f"meta:{fmt}") or {}).get("decks", []):
                    ids += [self.db.dbf(int(k)).get("id") for k in d["cards"]]
        if which in ("owned", "all"):
            ids += [self.db.dbf(int(k)).get("id") for k in self.lib.coll.cards]
        ids = [i for i in dict.fromkeys(ids) if i and not (CACHE / "images" / f"{i}.png").is_file()]
        self._dl_stop = False
        self.download = {"running": True, "which": which, "done": 0, "total": len(ids), "failed": 0}

        def run():
            for i in ids:
                if self._dl_stop or self.stop.is_set():
                    break
                if self.image(i) is None:
                    self.download["failed"] += 1
                self.download["done"] += 1
                if i in ids[::8]:
                    self.hub.publish("download", self.download)
            self.download["running"] = False
            self.hub.publish("download", self.download)
        threading.Thread(target=run, daemon=True, name="images").start()
        return {"ok": True, "total": len(ids)}


    def image(self, card_id: str, art: bool = False) -> bytes | None:
        """Card render (or, with art=True, just the card's artwork) from HearthstoneJSON's art CDN
        (only the card id is sent), cached on disk."""
        if not card_id or not all(ch.isalnum() or ch in "_-" for ch in card_id):
            return None
        p = CACHE / ("art" if art else "images") / f"{card_id}.{'jpg' if art else 'png'}"
        if p.is_file():
            return p.read_bytes()
        url = (f"https://art.hearthstonejson.com/v1/256x/{card_id}.jpg" if art else
               f"https://art.hearthstonejson.com/v1/render/latest/enUS/256x/{card_id}.png")
        try:
            req = urllib.request.Request(url,
                                         headers={"User-Agent": "HearthAI"})
            with urllib.request.urlopen(req, timeout=15) as r:
                body = r.read()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(body)
            return body
        except Exception:
            return None

    # ---- collection, deck builder and reports (side lane: never cancels game advice) -------------
    def _on_collection(self, info: dict) -> None:
        self.hub.publish("collection", {"new": info.get("new", [])[:40]})

    def submit_side(self, key: str, label: str, prompt: str, system: str, context: dict | None = None) -> None:
        with self.side_cv:
            if any(j.key == key for j in self.side_q):
                return
            self.side_q.append(Job(key, "report", label, prompt, system, context))
            self.side_cv.notify()
        self.reports[key] = {"label": label, "status": "queued", "started": time.time()}
        self.hub.publish("report", {"key": key, "report": self.reports[key]})

    def side_worker(self) -> None:
        while not self.stop.is_set():
            with self.side_cv:
                while not self.side_q and not self.stop.is_set():
                    self.side_cv.wait(0.5)
                if self.stop.is_set():
                    return
                job = self.side_q.popleft()
            t0 = time.time()
            rep = {"label": job.label, "status": "thinking", "started": t0, "provider": self.provider.label()}
            self.reports[job.key] = rep
            self.hub.publish("report", {"key": job.key, "report": rep})
            try:
                text = self.provider.ask(job.system, job.prompt, timeout=max(self.cfg.get("timeout", 90), 300),
                                         effort=self.cfg.get("build_effort"))
                rep = {**rep, "status": "done", "answer": prompts.parse_answer(text), "raw": text,
                       "seconds": round(time.time() - t0, 1)}
                if job.context.get("brief"):
                    b = job.context["brief"]
                    self.store.put(f"deckbrief:{b['code']}", {"text": text.strip(), "archetype": b.get("archetype"),
                                                              "at": time.time()})
                if job.context.get("review"):
                    self.learning.add_review(job.context["review"], rep["answer"])
                if job.context.get("playbook"):
                    self.learning.finish(rep, job.context["playbook"]["through"])
                if job.context.get("build"):
                    b = job.context["build"]
                    rep["build"] = autobuild.parse(self.lib, text, b["cls"], b["fmt"])
                for k in ("swaps", "craft", "quests", "gold"):
                    m = [l.split(":", 1)[1].strip() for l in text.splitlines() if l.upper().startswith(k.upper() + ":")]
                    if m:
                        rep[k] = m[0]
            except Exception as e:
                log.exception("report failed")
                rep = {**rep, "status": "error", "error": str(e), "seconds": round(time.time() - t0, 1)}
            rep["at"] = time.strftime("%Y-%m-%d %H:%M")
            self.reports[job.key] = rep
            self.store.save_report(job.key, "report", json.dumps(rep, default=str))
            self.hub.publish("report", {"key": job.key, "report": rep})
            self._log_advice(job, {**rep, "answer": {"raw": rep.get("raw")}})

    def _backfill_safe(self) -> None:
        time.sleep(3)
        try:
            n = self.backfill()
            if n:
                log.info("history: added %d games from older sessions", n)
        except Exception:
            log.exception("backfill failed")

    def report(self, key: str) -> dict | None:
        if key in self.reports:
            return self.reports[key]
        raw = self.store.report(key)
        try:
            rep = json.loads(raw) if raw else None
        except ValueError:
            return None
        if rep and rep.get("raw"):
            rep["answer"] = prompts.parse_answer(rep["raw"])  # re-read with the current answer format
        return rep

    def ai_build(self, params: dict) -> str:
        cls = (params.get("cls") or "").upper()
        try:
            ref = self.meta.class_decks(cls, params.get("fmt") or "Standard")
        except Exception:
            ref = []
        prompt, ctx = autobuild.build_prompt(self.lib, {**params, "learning": params.get("learning", self.cfg.get("mode") == "learn"),
                                                         "meta": ref})
        key = f"build:{ctx['cls']}:{ctx['fmt']}"
        prompt = self._with_playbook(prompt)
        self.submit_side(key, f"AI build: {ctx['fmt']} {ctx['cls'].title()}", prompt, autobuild.BUILD_SYSTEM,
                         {"build": {"cls": ctx["cls"], "fmt": ctx["fmt"]}})
        return key

    def _with_playbook(self, prompt: str) -> str:
        pb = self.learning.prompt_text("deck", prompt)
        return (pb + "\n\n" + prompt) if pb else prompt

    def ai_review(self, deck: dict) -> str:
        key = f"review:{deck.get('id') or deck.get('name') or 'deck'}"
        self.submit_side(key, f"Deck review: {deck.get('name', '')}", self._with_playbook(autobuild.review_prompt(self.lib, deck)),
                         autobuild.REVIEW_SYSTEM)
        return key

    def deck_review(self, deck_id: int) -> str:
        """AI review of one of your in-game decks, with your results and card stats (the Decks tab)."""
        from . import mydecks
        d = mydecks.detail(self, deck_id)
        if not d:
            raise ValueError("no such deck")
        key = f"deckreview:{deck_id}"
        self.submit_side(key, f"Deck review: {d['name']}", self._with_playbook(mydecks.review_prompt(self.lib, d)), autobuild.REVIEW_SYSTEM)
        return key

    def _on_account(self) -> None:
        dust = ((self.economy.data or {}).get("currencies") or {}).get("dust")
        if dust is not None and dust != self.collection.dust:
            self.collection.dust = dust      # the game's own number beats Net.log's
            self.store.put("dust", dust)
        self.hub.publish("economy", {"changed": True})

    def decks_ready(self) -> list[dict]:
        """Decks you can play right now: in-game decks and builder decks you own every card of, and meta decks
        that cost you no dust."""
        out, seen = [], set()
        for d in self.store.decks():
            try:
                deck = self.lib.from_code(d["code"])
            except Exception:
                continue
            if deck.get("fmt") == "Standard" and self.lib.analyze(deck)["dust"] == 0:
                out.append({"cls": deck["cls"], "name": d.get("name") or "deck", "source": "in game"})
                seen.add(d.get("name"))
        for b in self.builds.list():
            if b["name"] not in seen and sum(b["cards"].values()) >= 30 and self.lib.analyze(b)["dust"] == 0:
                out.append({"cls": b["cls"], "name": b["name"], "source": "deck builder"})
        try:
            for g in self.meta.view("Standard").get("archetypes", []):
                if any(r["dust"] == 0 for r in g["decks"]):
                    out.append({"cls": g["cls"], "name": g["archetype"] + " (meta)", "source": "meta"})
        except Exception:
            pass
        return out

    def economy_view(self) -> dict:
        v = self.economy.view(self.decks_ready())
        v["report"] = self.report("economy")
        return v

    def economy_plan(self) -> str:
        v = self.economy.view(self.decks_ready())
        ready = self.decks_ready()
        note = ("Decks the player can play now: " + ", ".join(f"{d['name']} ({d['cls'].title()})" for d in ready)) if ready else ""
        self.submit_side("economy", "Gold & rewards plan", self.economy.plan_prompt(v, note), PLAN_SYSTEM)
        return "economy"

    META_SYSTEM = """You are a Hearthstone coach helping a free-to-play player choose which meta deck to build and play next.
You get the meta (archetypes with their win rate against the current field, play share, how much of each the player
owns and the dust it costs them), the player's dust, their own record with and against these decks, and their
playbook. Weigh strength against cost: a deck they can build now beats a slightly stronger one that needs thousands
of dust. Name decks exactly as listed. Answer in these lines:
DO: the deck to play now, and the one to build toward (with the dust)
WHY: why, at most two sentences, with the numbers that matter
CRAFT: the cards to craft first, in order, with dust, or "nothing yet"
WATCH: the matchups to expect trouble from and one thing to know about playing the deck
NEXT: what to do after that (a second deck, saving dust, or packs)"""

    def meta_view(self, fmt: str = "Standard", force: bool = False) -> dict:
        """Meta decks plus your own record against each archetype (from History) and the saved AI advice."""
        v = self.meta.view(fmt, force=force)
        from .history import rec
        games = [g for g in self.store.games(3000) if g.get("result") in ("WON", "LOST")]
        vs: dict = {}
        for g in games:
            if g.get("opp_archetype"):
                vs.setdefault(g["opp_archetype"], []).append(g)
        mine: dict = {}
        try:
            from . import mydecks
            for d in mydecks.listing(self.store, self.lib):
                if d["games"] and d["fmt"] == fmt:
                    code = next((x["code"] for x in self.store.decks() if x["deck_id"] == d["id"]), None) or next(
                        (g.get("deck_code") for g in games if g.get("deck_id") == d["id"] and g.get("deck_code")), None)
                    if not code:
                        continue
                    deck = self.lib.from_code(code)
                    arch = self.meta.which_archetype({int(k): n for k, n in deck["cards"].items()}, deck["cls"], fmt)
                    if arch:
                        m = mine.setdefault(arch, {"won": 0, "lost": 0})
                        m["won"] += d["won"]
                        m["lost"] += d["lost"]
        except Exception:
            log.exception("own archetypes failed")
        for g in v.get("archetypes", []):
            r = rec(vs.get(g["archetype"], []))
            g["you_vs"] = r if r["games"] else None
            g["you_with"] = mine.get(g["archetype"])
        v["advice"] = self.report(f"metaadvice:{fmt}")
        return v

    def meta_advice(self, fmt: str = "Standard") -> str:
        v = self.meta_view(fmt)
        L = [f"FORMAT: {fmt}. The player has {self.lib.coll.dust if self.lib.coll.dust is not None else '?'} dust.", "",
             "META (archetype | win rate vs field | share | owned | dust to build | their record with / against it):"]
        for g in v.get("archetypes", [])[:30]:
            b = g["best"]
            cheap = g["cheapest"]
            L.append(f"- {g['archetype']} ({g['cls'].title()}) | {g['field_win_rate'] if g['field_win_rate'] is not None else round(g['win_rate'], 1)}% "
                     f"| {g['share']}% | own {b['owned_pct']}% | {b['dust']} dust" + (f" (cheapest list {cheap['dust']})" if cheap["dust"] < b["dust"] else "")
                     + (f" | with: {g['you_with']['won']}-{g['you_with']['lost']}" if g.get("you_with") else "")
                     + (f" | vs: {g['you_vs']['won']}-{g['you_vs']['lost']}" if g.get("you_vs") else "")
                     + (f" | missing: {', '.join(m['name'] for m in self.meta.price(next(d for d in self.meta.decks(fmt)['decks'] if d['id'] == b['id']))['missing'][:6])}" if b["dust"] else ""))
        ready = self.decks_ready()
        if ready:
            L.append("\nDECKS THEY CAN PLAY NOW: " + ", ".join(f"{d['name']} ({d['source']})" for d in ready))
        prompt = self._with_playbook("\n".join(L))
        key = f"metaadvice:{fmt}"
        self.submit_side(key, f"Which {fmt} deck to build", prompt, self.META_SYSTEM)
        return key

    def collection_view(self) -> dict:
        return {**self.collection.view(self.lib.standard), "set_names": {s["set"]: s["name"] for s in self.lib.sets()}}

    def start(self) -> None:
        if self.db.stale():
            threading.Thread(target=self.db.ensure, daemon=True).start()
        threading.Thread(target=self.watch, daemon=True, name="watch").start()
        threading.Thread(target=self.worker, daemon=True, name="worker").start()
        threading.Thread(target=self.side_worker, daemon=True, name="side").start()
        threading.Thread(target=self._backfill_safe, daemon=True, name="backfill").start()
        threading.Thread(target=self.collection.poll, args=(self.stop, lambda: 60 * self.cfg.get("poll_minutes", 5)),
                         daemon=True, name="collection").start()
        threading.Thread(target=self.economy.poll, args=(self.stop, lambda: 60 * self.cfg.get("poll_minutes", 5), self._hs_pid),
                         daemon=True, name="account").start()
