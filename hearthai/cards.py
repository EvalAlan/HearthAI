"""Card data from HearthstoneJSON (https://hearthstonejson.com): every card's text and stats, by CardID
and by dbfId. Downloaded once and refreshed when Hearthstone's build changes (or after a week)."""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.request
from pathlib import Path

from .paths import CACHE

log = logging.getLogger("hearthai.cards")

URL = "https://api.hearthstonejson.com/v1/{build}/{locale}/cards.json"
UA = "HearthAI (local Hearthstone companion)"
MAX_AGE = 7 * 86400

KEYWORDS = ("TAUNT", "DIVINE_SHIELD", "CHARGE", "RUSH", "WINDFURY", "STEALTH", "POISONOUS", "LIFESTEAL",
            "REBORN", "ELUSIVE", "FREEZE", "SECRET", "DEATHRATTLE", "BATTLECRY", "DISCOVER", "SPELLPOWER")


def clean_text(text: str | None) -> str:
    """Card text without markup: <b>Taunt</b> -> Taunt, $6 -> 6, [x] and #n -> n, newlines -> spaces."""
    if not text:
        return ""
    text = text.split("@")[0]                                  # later variants of a card that upgrades
    text = re.sub(r"\|4\(([^,()]*),([^()]*)\)", r"\2", text)  # "|4(Cataclysm,Cataclysms)" plural form
    text = re.sub(r"(<b>Herald</b>|Herald) \{\d+\}", r"\1", text)  # "Herald {0}": the soldier's name
    text = re.sub(r"\{\d+\}", "X", text)                       # numbers the game fills in as the game goes
    t = re.sub(r"</?[bi]>", "", text)
    t = t.replace("[x]", "").replace("\n", " ").replace("\xa0", " ").replace("&nbsp;", " ")
    t = re.sub(r"&(?=\s|$)", "", t)  # layout hint for a line break
    t = re.sub(r"^\s*Hero Power\s*", "", t)
    t = re.sub(r"[$#]d?(\d+)", r"\1", t)
    t = re.sub(r"@", "", t)
    t = re.sub(r"\s*\(\s*\)", "", t)  # a number the game fills in, e.g. "by ()"
    return re.sub(r"\s+", " ", t).strip()


class CardDB:
    def __init__(self, path: Path | None = None, locale: str = "enUS"):
        self.locale = locale
        self.path = path or CACHE / f"cards.{locale}.json"
        self.by_id: dict[str, dict] = {}
        self.by_dbf: dict[int, dict] = {}
        self.by_name: dict[str, list[dict]] = {}
        self.build = None
        if self.path.is_file():
            self._load()

    def _load(self) -> None:
        data = json.loads(self.path.read_text())
        self.by_id = {c["id"]: c for c in data if "id" in c}
        self.by_dbf = {int(c["dbfId"]): c for c in data if "dbfId" in c}
        self.by_name = {}
        for c in data:
            if c.get("name"):
                self.by_name.setdefault(c["name"].lower(), []).append(c)
        log.info("card db: %d cards from %s", len(self.by_id), self.path)

    def stale(self) -> bool:
        return not self.path.is_file() or time.time() - self.path.stat().st_mtime > MAX_AGE

    def refresh(self, build: str = "latest", timeout: float = 60) -> bool:
        """Download the card data (about 10 MB). Returns True on success; keeps the old copy on failure."""
        try:
            req = urllib.request.Request(URL.format(build=build, locale=self.locale), headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
            json.loads(body)  # check before replacing the old copy
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_bytes(body)
            tmp.replace(self.path)
            self._load()
            self.build = build
            return True
        except Exception as e:
            log.warning("card db download failed: %s", e)
            return False

    def ensure(self) -> None:
        if self.stale():
            self.refresh()

    # ---- lookups --------------------------------------------------------------------------------
    def get(self, card_id: str | None) -> dict:
        return self.by_id.get(card_id or "", {})

    def dbf(self, dbf_id: int) -> dict:
        return self.by_dbf.get(int(dbf_id), {})

    def name(self, card_id: str | None, fallback: str = "") -> str:
        c = self.get(card_id)
        return c.get("name") or fallback or (card_id or "?")

    def text(self, card_id: str | None) -> str:
        return clean_text(self.get(card_id).get("text"))

    def collectible(self, name: str) -> dict:
        """The collectible printing of a card name (prefers the non-Core, non-Legacy one)."""
        cands = [c for c in self.by_name.get(name.lower(), []) if c.get("collectible") and c.get("set") != "HERO_SKINS"]
        if not cands:
            return {}
        cands.sort(key=lambda c: (c.get("set") in ("CORE", "LEGACY", "VANILLA"), -int(c.get("dbfId", 0))))
        return cands[0]

    def is_standard(self, card: dict, standard_sets: set[str]) -> bool:
        return card.get("set") in standard_sets
