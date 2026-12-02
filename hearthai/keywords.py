"""Keyword definitions (Herald, Rewind, Kindred, Manathirst, ...) from Hearthstone's own text file
Strings/enUS/GLOBAL.txt, so the AI knows what new mechanics do (they may be newer than its training).
A copy is kept in the cache so it works when the game folder isn't reachable.

Only the keywords that appear in a question are sent with it."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .paths import CACHE

CACHE_FILE = CACHE / "keywords.json"
CLASS_SUFFIX = {"Death Knight": "DEATH_KNIGHT", "Demon Hunter": "DEMON_HUNTER", "Druid": "DRUID", "Hunter": "HUNTER",
                "Mage": "MAGE", "Paladin": "PALADIN", "Priest": "PRIEST", "Rogue": "ROGUE", "Shaman": "SHAMAN",
                "Warlock": "WARLOCK", "Warrior": "WARRIOR"}
# Old, well-known keywords the AI already knows: not worth the tokens.
SKIP = {"Taunt", "Charge", "Battlecry", "Deathrattle", "Divine Shield", "Windfury", "Stealth", "Secret", "Freeze",
        "Silence", "Overload", "Spell Damage", "Combo", "Choose One", "Inspire", "Lifesteal", "Poisonous", "Rush",
        "Discover", "Immune", "Enrage", "Adapt", "Echo", "Reborn", "Twinspell", "Frenzy", "Corrupt", "Tradeable",
        "Spellburst", "Outcast", "Dormant", "Counter", "Overkill", "Magnetic", "Recruit", "Lackey", "Invoke",
        # ordinary words that would match plain card text
        "Activate", "Boss", "Bleed", "Fatigue", "Frozen", "Horde", "Alliance", "Allied", "Deity", "Bonus Effects",
        "Bonus Keywords", "Auto-Attack", "Auto-cast", "Discounted", "Critical Damage", "Heal Power", "Get 2 Buddies",
        "Get your Buddy", "Fodder", "Fodders in Refresh", "Elemental Bonus", "Casts When Drawn", "Fabled", "Fabled+"}


def _clean(t: str) -> str:
    t = t.replace("\\n", " ")
    t = re.sub(r"</?[bi]>", "", t)
    return re.sub(r"\s+", " ", t).strip()


def parse_global(path: Path) -> dict:
    """{"Keyword": "text", ..., "_class": {"Herald": {"SHAMAN": "text", ...}}}"""
    names, texts, by_class = {}, {}, {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not parts[0].startswith("GLOBAL_KEYWORD_"):
            continue
        tag, text = parts[0][len("GLOBAL_KEYWORD_"):], parts[1]
        m = re.match(r"(.+?)_((?:[A-Z]+_)?[A-Z]+)_TEXT$", tag)
        if tag.endswith("_TEXT") and m and m.group(2) in CLASS_SUFFIX.values():
            by_class.setdefault(m.group(1), {})[m.group(2)] = _clean(text)
        elif tag.endswith("_TEXT"):
            texts[tag[:-5]] = _clean(text)
        elif not tag.endswith(("_REF_TEXT", "_GAMEPLAY")):
            names[tag] = _clean(text)
    out: dict = {"_class": {}}
    for tag, name in names.items():
        txt = texts.get(tag)
        if not txt or not name:
            continue
        base = re.sub(r"\s*\(X\)|\s*\+X|\s*X$", "", name).strip()
        if base and base not in SKIP and len(base) < 30 and not tag.endswith(("_MERC", "_BACON")) and "Tourist" not in base \
                and not base.endswith(("Resistance", "Weakness")):
            out[base] = txt
            if tag in by_class:
                out["_class"][base] = by_class[tag]
    return out


class Keywords:
    def __init__(self, game_dir: Path | None = None):
        self.data: dict = {}
        src = Path(game_dir) / "Strings/enUS/GLOBAL.txt" if game_dir else None
        if src is not None and src.is_file():
            try:
                self.data = parse_global(src)
                CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                CACHE_FILE.write_text(json.dumps(self.data))
            except OSError:
                pass
        if not self.data and CACHE_FILE.is_file():
            try:
                self.data = json.loads(CACHE_FILE.read_text())
            except ValueError:
                self.data = {}
        self._re = None

    def explain(self, text: str, cls: str = "") -> str:
        """'KEYWORDS: Herald: ...; Rewind: ...' for the keywords that appear in text ('' if none)."""
        words = [k for k in self.data if not k.startswith("_")]
        if not words:
            return ""
        if self._re is None:
            self._re = re.compile(r"\b(" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")\b")
        found = []
        for m in self._re.finditer(text):
            if m.group(1) not in found:
                found.append(m.group(1))
        if not found:
            return ""
        suffix = CLASS_SUFFIX.get(cls, "")
        parts = []
        for k in found[:10]:
            t = (self.data.get("_class", {}).get(k) or {}).get(suffix) or self.data[k]
            parts.append(f"{k}: {t}")
        return "KEYWORDS: " + " | ".join(parts)
