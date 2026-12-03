"""Game modes: a friendly name for Power.log's GameType/FormatType, which meta (if any) applies, and what the
AI should know about the mode's rules.

Every constructed-style mode (Ranked, Casual, Friendly, vs AI, Arena, Tavern Brawl) runs the same game engine,
so the board reading, the deck tracker and the advice work in all of them. Battlegrounds and Mercenaries are
different games: HearthAI recognises them and stays out of the way instead of giving wrong advice.
"""
from __future__ import annotations

FORMATS = {"FT_STANDARD": "Standard", "FT_WILD": "Wild", "FT_CLASSIC": "Classic", "FT_TWIST": "Twist"}

GAME_TYPES = {
    "GT_RANKED": "Ranked", "GT_CASUAL": "Casual", "GT_VS_FRIEND": "Friendly", "GT_VS_AI": "Practice vs AI",
    "GT_TUTORIAL": "Tutorial", "GT_ARENA": "Arena", "GT_UNDERGROUND_ARENA": "Underground Arena",
    "GT_TAVERNBRAWL": "Tavern Brawl", "GT_TB_1P_VS_AI": "Tavern Brawl vs AI", "GT_TB_2P_COOP": "Tavern Brawl co-op",
    "GT_FSG_BRAWL": "Fireside Brawl", "GT_FSG_BRAWL_VS_FRIEND": "Fireside Brawl", "GT_FSG_BRAWL_1P_VS_AI": "Fireside Brawl vs AI",
    "GT_FSG_BRAWL_2P_COOP": "Fireside Brawl co-op", "GT_PVPDR": "Duels", "GT_PVPDR_PAID": "Heroic Duels",
    "GT_BATTLEGROUNDS": "Battlegrounds", "GT_BATTLEGROUNDS_FRIENDLY": "Battlegrounds (friendly)",
    "GT_BATTLEGROUNDS_PLAYER_VS_AI": "Battlegrounds vs AI", "GT_BATTLEGROUNDS_DUO": "Battlegrounds Duos",
    "GT_BATTLEGROUNDS_DUO_VS_AI": "Battlegrounds Duos vs AI", "GT_BATTLEGROUNDS_DUO_FRIENDLY": "Battlegrounds Duos (friendly)",
    "GT_MERCENARIES_PVP": "Mercenaries PvP", "GT_MERCENARIES_PVE": "Mercenaries", "GT_MERCENARIES_PVE_COOP": "Mercenaries co-op",
    "GT_MERCENARIES_FRIENDLY": "Mercenaries (friendly)",
}

# Modes with their own rules, told to the AI so it doesn't assume a ranked meta game.
RULES = {
    "arena": "Arena: both players drafted their decks, so expect off-meta cards and no meta archetype; value and "
             "tempo matter more than combos, and either player may have duplicates of any card.",
    "brawl": "Tavern Brawl: this week's special rules may change decks, mana or cards; trust the board and "
             "the legal actions below over normal expectations.",
    "duels": "Duels: decks grow over a run with treasures and passives; expect powerful one-off cards.",
    "twist": "Twist format: a rotating card pool with its own rules; the opponent's deck won't be a Standard meta deck.",
    "classic": "Classic format: only the original Classic cards as they were in 2014.",
    "ai": "The opponent is the game's AI: it plays predictably and doesn't bluff.",
}


def _s(v) -> str:
    return str(v or "")


def kind(game_type) -> str:
    """ranked, casual, friendly, ai, arena, brawl, duels, battlegrounds, mercenaries, tutorial or other."""
    gt = _s(game_type)
    if "BATTLEGROUNDS" in gt:
        return "battlegrounds"
    if "MERCENARIES" in gt:
        return "mercenaries"
    if "ARENA" in gt:
        return "arena"
    if "BRAWL" in gt or gt.startswith("GT_TB_"):
        return "brawl"
    if "PVPDR" in gt:
        return "duels"
    return {"GT_RANKED": "ranked", "GT_CASUAL": "casual", "GT_VS_FRIEND": "friendly", "GT_VS_AI": "ai",
            "GT_TUTORIAL": "tutorial"}.get(gt, "other")


def supported(game_type) -> bool:
    """Battlegrounds and Mercenaries are different games; everything else is a normal Hearthstone game."""
    return kind(game_type) not in ("battlegrounds", "mercenaries")


def label(game_type, fmt=None) -> str:
    """'Ranked Standard', 'Casual Wild', 'Arena', 'Tavern Brawl', 'Battlegrounds Duos', ..."""
    gt, ft = _s(game_type), _s(fmt)
    name = GAME_TYPES.get(gt) or gt.replace("GT_", "").replace("_", " ").title()
    f = FORMATS.get(ft) or ft.replace("FT_", "").title()
    if kind(gt) in ("ranked", "casual", "friendly", "ai") and f:
        return f"{name} {f}" if kind(gt) in ("ranked", "casual") else f"{name} ({f})"
    return name or f


def meta_format(game_type, fmt) -> str | None:
    """'Standard' or 'Wild' when HSReplay's ranked meta decks describe the opponent's likely deck, else None."""
    if kind(game_type) not in ("ranked", "casual", "friendly", "ai", "other"):
        return None
    return {"FT_STANDARD": "Standard", "FT_WILD": "Wild"}.get(_s(fmt))


def rules(game_type, fmt) -> str:
    """A line for the AI about the mode's rules, or ''."""
    k = kind(game_type)
    if k in RULES:
        return RULES[k]
    return RULES.get({"FT_TWIST": "twist", "FT_CLASSIC": "classic"}.get(_s(fmt), ""), "")
