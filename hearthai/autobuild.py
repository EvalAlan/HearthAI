"""AI deck building and deck reviews from your own collection.

The AI gets the cards you own that fit the class and format (with their full text, since new sets
are newer than its training) and is asked for a 30-card list in a fixed format, which is then checked:
only real cards, copies you own (or within the dust budget), class and format legal, 30 cards."""
from __future__ import annotations

import re

from .collection import CRAFT
from .library import CLASSES, Library
from .snapshot import CLASS_NAMES

BUILD_SYSTEM = """You are an expert Hearthstone deck builder. You build strong, coherent decks from the
player's own collection: a clear game plan (aggro, midrange, control, combo), a good mana curve, enough
early plays, card draw and removal or reach. Use only the cards listed, at most the copies shown as
available, card names exactly as written. Write exactly:
NAME: a short deck name
DECK:
one line per card: "<count> <exact card name>" (count 1 or 2; legendaries 1), 30 cards in total
CRAFT: cards you crafted with the dust budget, "<count> <name>" separated by commas, or "none"
DO: one line: how to play the deck (the plan and the key cards)
WHY: why these cards, at most two sentences
WATCH: the deck's weak spots and the matchups to fear
NEXT: the best cards to craft or open later to improve it
No markdown, no other headers."""

REVIEW_SYSTEM = """You are an expert Hearthstone deck builder reviewing a player's deck. Be concrete. Suggest
swaps only with cards the player owns (listed) unless you name them under CRAFT with the dust cost. Answer:
DO: the most important change, e.g. "-2 Card A, +2 Card B"
WHY: why, at most two sentences
SWAPS: up to five more "-N Card, +N Card: reason" swaps, separated by " | "
CRAFT: the best cards to craft for this deck with their dust cost, or "none"
WATCH: the deck's weak spots
NEXT: how to mulligan and play it in two sentences"""

LINE = re.compile(r"^\s*(?:[-*•]\s*)?(\d)\s*[x×]?\s+(.+?)\s*$")


def _card_line(lib: Library, c: dict, avail: int, craft: bool = False) -> str:
    e = lib.entry(c)
    s = f"{e['name']} ({e['cost']}, {e['type'].lower()}"
    if c.get("type") == "MINION":
        s += f" {c.get('attack', 0)}/{c.get('health', 0)}"
        if e["tribe"]:
            s += f" {e['tribe']}"
    elif c.get("type") == "WEAPON":
        s += f" {c.get('attack', 0)}/{c.get('durability', 0)}"
    s += f", {e['rarity'].lower()}"
    s += f", craft {CRAFT.get(c.get('rarity', ''), 0)} dust" if craft else f", have {avail}"
    s += ")"
    if e["text"]:
        s += f": {e['text']}"
    return s


def pool(lib: Library, cls: str, fmt: str, include_unowned: bool = False) -> tuple[list[dict], list[dict]]:
    """(owned cards, craftable candidates) for a class and format, one printing per name."""
    owned, craft = [], []
    seen = set()
    for c in lib.cards():
        if not lib.legal(c, fmt):
            continue
        classes = lib.classes_of(c)
        if cls not in classes and "NEUTRAL" not in classes:
            continue
        if c["name"] in seen:
            continue
        best = lib.best_printing(c["name"], fmt) or c
        seen.add(c["name"])
        n = lib.coll.owned(int(best["dbfId"]))
        cap = 1 if best.get("rarity") == "LEGENDARY" else 2
        if n > 0:
            owned.append({"card": best, "avail": min(n, cap)})
        if include_unowned and n < cap and best.get("rarity") in CRAFT and best.get("set") not in ("CORE", "EVENT"):
            craft.append({"card": best, "avail": cap - n})
    # Class cards first, then neutrals; cheaper first.
    key = lambda x: ("NEUTRAL" in lib.classes_of(x["card"]), x["card"].get("cost", 0), x["card"]["name"])
    owned.sort(key=key)
    craft.sort(key=key)
    return owned, craft


def build_prompt(lib: Library, params: dict) -> tuple[str, dict]:
    cls = (params.get("cls") or "").upper()
    if cls not in CLASSES:
        raise ValueError("pick a class")
    fmt = params.get("fmt") or "Standard"
    budget = int(params.get("dust") or 0)
    owned, craft = pool(lib, cls, fmt, include_unowned=budget > 0)
    # New-set class cards are most of what matters; neutrals are many. Keep the prompt bounded.
    neutral_cap = 160
    neutrals = [x for x in owned if "NEUTRAL" in lib.classes_of(x["card"])]
    classy = [x for x in owned if "NEUTRAL" not in lib.classes_of(x["card"])]
    if len(neutrals) > neutral_cap:
        neutrals = sorted(neutrals, key=lambda x: (x["card"].get("set") not in lib.standard[2:], x["card"].get("rarity") == "COMMON"))[:neutral_cap]
    lines = [f"Build a {fmt} {CLASS_NAMES.get(cls, cls.title())} deck."]
    if params.get("strategy"):
        lines.append(f"Strategy: {params['strategy']}.")
    if params.get("focus"):
        lines.append(f"Player's wish: {params['focus']}.")
    lines.append(f"Dust budget for crafting: {budget}" + (f" (you have {lib.coll.dust} dust)" if lib.coll.dust is not None else "") + ".")
    if params.get("learning"):
        lines.append("The player is new to Hearthstone: prefer a deck with a simple, proactive plan that is easy to pilot.")
    lines.append(f"\n{CLASS_NAMES.get(cls, cls)} CARDS YOU OWN:")
    lines += [_card_line(lib, x["card"], x["avail"]) for x in classy]
    lines.append("\nNEUTRAL CARDS YOU OWN:")
    lines += [_card_line(lib, x["card"], x["avail"]) for x in neutrals]
    if budget > 0 and craft:
        affordable = [x for x in craft if CRAFT.get(x["card"].get("rarity"), 99999) <= budget][:120]
        lines.append(f"\nCARDS YOU COULD CRAFT (within {budget} dust in total):")
        lines += [_card_line(lib, x["card"], x["avail"], craft=True) for x in affordable]
    meta = params.get("meta") or []
    if meta:
        lines.append("\nWINNING DECKS OF THIS CLASS RIGHT NOW (HSReplay, ranked Bronze-Gold; copy their core where you own it, "
                     "and say in WHY which one you based the deck on):")
        for d in meta:
            names = []
            for dbf, n in sorted(d["cards"].items(), key=lambda x: (lib.db.dbf(x[0]).get("cost", 0), lib.db.dbf(x[0]).get("name", ""))):
                c = lib.db.dbf(dbf)
                have = min(n, lib.coll.owned(dbf))
                names.append(f"{n} {c.get('name', dbf)}" + ("" if have >= n else f" (have {have})"))
            lines.append(f"- {d['archetype']}: {d['win_rate']:.1f}% win rate over {d['games']} games: " + ", ".join(names))
    ctx = {"cls": cls, "fmt": fmt, "budget": budget, "owned": len(owned)}
    return "\n".join(lines), ctx


def parse(lib: Library, text: str, cls: str, fmt: str) -> dict:
    """Read the DECK section into {dbf: count} and check it."""
    name = ""
    cards: dict[int, int] = {}
    unknown = []
    section = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        up = line.upper()
        if up.startswith("NAME:"):
            name = line.split(":", 1)[1].strip()
            continue
        if up.startswith("DECK"):
            section = "deck"
            rest = line.split(":", 1)[1].strip() if ":" in line else ""
            if not rest:
                continue
            line = rest
        elif re.match(r"^(CRAFT|DO|WHY|WATCH|NEXT|SWAPS):", up):
            section = None
            continue
        if section != "deck":
            continue
        for part in re.split(r",\s*(?=\d)", line):
            m = LINE.match(part)
            if not m:
                continue
            n, nm = int(m.group(1)), m.group(2).strip().strip('"').rstrip(".")
            nm = re.sub(r"\s*\(.*\)$", "", nm)
            c = lib.best_printing(nm, fmt)
            if c is None:
                unknown.append(nm)
                continue
            cards[int(c["dbfId"])] = cards.get(int(c["dbfId"]), 0) + n
    deck = {"name": name or f"AI {CLASS_NAMES.get(cls, cls)}", "cls": cls, "fmt": fmt, "cards": {str(k): v for k, v in cards.items()}}
    a = lib.analyze(deck)
    issues = list(a["issues"]) + [f"not a card: {u}" for u in unknown]
    return {"deck": deck, "analysis": a, "issues": issues}


def review_prompt(lib: Library, deck: dict) -> str:
    a = lib.analyze(deck)
    cls = (deck.get("cls") or "").upper()
    lines = [f"Deck: {deck.get('name', '')}, {deck.get('fmt', 'Standard')} {CLASS_NAMES.get(cls, cls)}"]
    lines.append(f"Curve (0-7+): {a['curve']}; {a['size']} cards; missing cards cost {a['dust']} dust"
                 + (f"; you have {lib.coll.dust} dust" if lib.coll.dust is not None else ""))
    lines.append("DECK:")
    for e in a["cards"]:
        lines.append(f"{e['count']} {e['name']} ({e['cost']}, {e['type'].lower()}, have {e['owned']}): {e['text']}")
    owned, _ = pool(lib, cls, deck.get("fmt") or "Standard")
    in_deck = {e["name"] for e in a["cards"]}
    lines.append("\nOTHER CARDS YOU OWN FOR THIS CLASS:")
    lines += [_card_line(lib, x["card"], x["avail"]) for x in owned if x["card"]["name"] not in in_deck][:220]
    return "\n".join(lines)


BRIEF_SYSTEM = """You are an expert Hearthstone coach. Write a compact game plan for the deck below, for a player who
is still learning, to be read before every decision in their games. Use only what the card texts and the
statistics say; don't invent cards. Read each trigger exactly ("after your hero attacks" is not "after this attacks"). Plain text, no markdown headers, at most 170 words, in these labeled lines:
PLAN: how the deck wins (its win condition and the turns it wants to have)
MULLIGAN: which cards to keep and which to throw back, going first and going second
KEY CARDS: how to use the 4-6 most important cards (when to hold them, what to combine)
MATCHUPS: one line each for its most common opponents: what to do (be the aggressor or defend, what to save removal for)
MISTAKES: the 3 most common ways this deck throws games"""


def brief_prompt(lib: Library, deck: dict, meta_note: str, keywords: str) -> str:
    a = lib.analyze(deck)
    cls = (deck.get("cls") or "").upper()
    lines = [f"Deck: {deck.get('name', '')} ({deck.get('fmt', 'Standard')} {CLASS_NAMES.get(cls, cls)}), curve 0-7+: {a['curve']}"]
    for e in a["cards"]:
        lines.append(f"{e['count']}x {e['name']} ({e['cost']}, {e['type'].lower()}"
                     + (f" {e['attack']}/{e['health']}" if e.get("attack") is not None and e["type"].lower() == "minion" else "")
                     + f"): {e['text']}")
    if keywords:
        lines.append(keywords)
    if meta_note:
        lines.append(meta_note)
    return "\n".join(lines)
