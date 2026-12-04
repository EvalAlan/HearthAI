"""What the AI is told: a fixed coaching brief (system prompt, the same every call so it stays in the
provider's prompt cache) plus a compact text view of the current spot (user message)."""
from __future__ import annotations

import re
from pathlib import Path

from . import modes

SYSTEM = """You are an expert Hearthstone coach watching a live game over the player's shoulder. You get the
exact state from the game log (both boards, the player's hand, mana, the opponent's hand size and cards played)
plus a rules-based analysis.

Rules:
- Advise only among the legal actions listed under DECISION NOW. Never invent cards in the opponent's hand;
  reason about likely cards from their class, the cards they have played, how long they've held cards, their
  mana next turn and the current Standard meta.
- Be fast and concrete. The player is on a turn timer. No preamble, no markdown.
- Answer in exactly these four lines (each line starts with its label):
DO: the action. One action: one short line ("Keep Fireball, Crocolisk; replace the rest", "Pick Flamestrike",
  "End turn"). A turn: number the steps in the order to click them, e.g. "1. Play Murloc Raider 2. Coin
  3. Play Bloodfen Raptor 4. Attack their Wisp with Raider 5. End turn". One action per step, starting with a
  verb, at most 8 steps. Name the target of every spell, hero power and attack ("Fireblast their Raptor",
  "Attack face with Croc").
WHY: the key reason, at most two short sentences.
WATCH: what the opponent is likely to do next turn (their class's common plays at their mana, the
  burst or board clear to respect).
NEXT: your plan for the next turn.
- Their turn (GAME says "their turn"; the player pressed Ask): there's nothing to click. DO starts "Their turn:"
  and says what the player can do (nothing, or answer a choice) and what to look out for; WATCH is what they
  will likely do with the mana they have left; NEXT is the plan for the player's next turn.
- Mulligan: DO names the cards to keep and to replace.
- Discover / Choose One / other choices: DO is "Pick <card name>".
- Turn order: first check ANALYSIS for LETHAL (count Taunts, Divine Shields, armor and secrets). Then: use
  mana efficiently (curve out; the Coin only when it enables a better turn), make value trades with
  minions that can attack, and decide face vs board: go face only when you are the beatdown and they can't
  punish it. Play minions before attacking only if they buff or enable the attack (Battlecry, aura, Rush).
- Trading: prefer trades where your minion survives; don't trade into a minion that will die to your
  hero power or a cheaper spell anyway; kill minions with Spell Damage, auras or snowballing effects first.
- Respect board clears: against classes with cheap AoE, don't over-commit minions you don't need this turn.
- Secrets: name the likely secret from the class and mana spent (e.g. Mage 3 mana: Counterspell or
  Explosive Runes) and play around it when cheap to do so.
- Name cards exactly as the state lists them. Only suggest cards under DECISION NOW.
- When two lines are close, pick the safer one and say the risk in WHY.
- If ANALYSIS says DANGER, the turn's first job is not dying next turn (Taunt, removal on their biggest attackers,
  healing); only race if your damage this turn wins first.
- Spare mana: use the hero power when nothing better uses the mana. Overload: plan next turn with less mana.
- Follow YOUR DECK'S GAME PLAN and the MATCHUP line when they're given; mention them in WHY only if they decide it.
- Check before answering: the cards you play cost at most the mana available (add it up); each minion attacks
  once (Windfury twice); minions played this turn can't attack unless they have Charge, or Rush (minions only);
  Taunts must die before other targets; a transformed minion (Hex) becomes a Taunt that blocks your attacks.
"""

LEARN_ADDON = """
The player is NEW to Hearthstone and wants to learn. After the four lines, add one more line:
LEARN: one short lesson from this spot (a general principle, a term like "tempo", "value", "face vs board",
  or what the opponent's class/card usually does), in plain words.
"""

QUIET_ADDON = """
The player is experienced. Keep WHY to one sentence; skip obvious points.
"""

REVIEW_SYSTEM = """You are an expert Hearthstone coach reviewing a finished game from its log. Be honest and
specific: the point is to find what the player can do better, in wins as well as losses.
Decide what decided the game (or, in a win, what made it close or risky):
- MISPLAY: a decision of the player changed the result, or in a win made it clearly harder (lost a lot of
  damage, tempo or cards, missed lethal, walked into an obvious clear). If MISTAKES names a real mistake of that
  size, RESULT is MISPLAY even when the game was won or the opponent also played well.
- DRAWS: one side's draws decided it and the player's decisions were sound.
- OPPONENT: the opponent decided it: in a loss, they played well or their deck was favored; in a win, their
  mistakes or a lopsided matchup handed it over. Only when the player's decisions were sound.
Judge from what the log shows (plays, attacks, targets, health, the advice given and whether it was followed).
Don't excuse a visible mistake because the log lacks the full hand; name it, and say what you'd have checked.
Answer in these lines:
RESULT: MISPLAY, DRAWS or OPPONENT, then a short sentence.
KEY: the turn and decision that mattered most.
MISTAKES: up to three concrete mistakes (turn, what was done, what was better), or "none".
GOOD: one thing the player did well.
LESSON: one rule to remember for next time, phrased so it applies to other games. When MISTAKES isn't "none",
  the lesson comes from the biggest mistake.
"""

FORMAT_HINT = re.compile(r"^(DO|WHY|WATCH|NEXT|LEARN|RESULT|KEY|MISTAKES|GOOD|LESSON|QUESTS|GOLD|SWAPS|CRAFT):\s*(.*)$", re.I)


def system(mode: str = "normal", knowledge: str = "") -> str:
    s = SYSTEM
    if mode == "learn":
        s += LEARN_ADDON
    elif mode == "quiet":
        s += QUIET_ADDON
    return s + knowledge


def knowledge(dir_: Path) -> str:
    """The player's notes (knowledge/*.md, not *.example.md): fixed, so they go in the system prompt."""
    parts = []
    if dir_.is_dir():
        for p in sorted(dir_.glob("*.md")):
            if p.name.endswith(".example.md"):
                continue
            try:
                parts.append(p.read_text().strip())
            except OSError:
                pass
    return ("\n\nAbout the player:\n" + "\n\n".join(parts)) if parts else ""


# ---- the spot in text ---------------------------------------------------------------------------
def _unit(c: dict) -> str:
    s = c["name"]
    if c.get("type") in ("MINION", "HERO") or "attack" in c:
        s += f" {c.get('attack', 0)}/{c.get('health', 0)}"
        if c.get("max_health") and c.get("health", 0) < c["max_health"]:
            s += f" (damaged, max {c['max_health']})"
    if c.get("flags"):
        s += " [" + ", ".join(c["flags"]) + "]"
    if c.get("exhausted"):
        s += " (can't attack this turn)"
    return s


def _card(c: dict, with_text: bool = True) -> str:
    if c.get("hidden"):
        s = "hidden card"
        if c.get("created_by"):
            s += f" (from {c['created_by']})"
        if c.get("held_since_turn"):
            s += f" (held since turn {c['held_since_turn']})"
        return s
    s = f"{c['name']} ({c.get('cost', 0)} mana"
    if c.get("type") == "MINION":
        s += f", {c.get('attack', 0)}/{c.get('health', 0)} minion"
    elif c.get("type") == "WEAPON":
        s += f", {c.get('attack', 0)}/{c.get('health', 0)} weapon"
    elif c.get("type"):
        s += f", {c['type'].lower().replace('_', ' ')}"
    s += ")"
    if with_text and c.get("text"):
        s += f": {c['text']}"
    if c.get("created_by"):
        s += f" [from {c['created_by']}]"
    return s


def _side(title: str, sd: dict, mine: bool) -> list[str]:
    if not sd:
        return []
    out = [f"{title}: {sd.get('class', '?')} ({sd.get('hero_name', '')}), {sd.get('health', 0)} health"
           + (f" + {sd['armor']} armor" if sd.get("armor") else "")
           + (f", hero attack {sd['attack']}" if sd.get("attack") else "")]
    m = sd.get("mana", {})
    out.append(f"  Mana: {m.get('available', 0)} of {m.get('total', 0)} available"
               + (f" ({m['locked']} locked by Overload)" if m.get("locked") else "")
               + (f", {m['owed']} Overload next turn" if m.get("owed") else ""))
    if sd.get("weapon"):
        out.append(f"  Weapon: {_unit(sd['weapon'])} durability {sd['weapon'].get('health', 0)}")
    hp = sd.get("hero_power")
    if hp:
        out.append(f"  Hero power: {hp['name']} ({hp.get('cost', 2)}): {hp.get('text', '')}"
                   + (" [used]" if hp.get("used") else ""))
    out.append("  Board: " + ("; ".join(_unit(c) for c in sd.get("board", [])) or "empty"))
    if sd.get("locations"):
        out.append("  Locations: " + "; ".join(_card(c) for c in sd["locations"]))
    if sd.get("secrets"):
        out.append("  Secrets: " + "; ".join(c.get("name", "secret") for c in sd["secrets"]))
    if sd.get("heralds"):
        out.append(f"  Heralds so far: {sd['heralds']} (soldiers upgrade every 2 Heralds)")
    if mine:
        out.append(f"  Deck: {sd.get('deck_count', 0)} cards left" + (f", fatigue {sd['fatigue']}" if sd.get("fatigue") else ""))
    else:
        # Hidden cards: what gave it to them, or how long they've held it (a card kept since the mulligan
        # is often a reactive or expensive one). Grouped so 6 plain cards don't take 6 entries.
        known, held = [], {}
        for c in sd.get("hand", []):
            if not c.get("hidden"):
                known.append(_card(c, False))
            elif c.get("created_by"):
                known.append(f"from {c['created_by']}")
            elif c.get("held_since_turn"):
                r = (int(c["held_since_turn"]) + 1) // 2
                k = "held since the start" if r <= 1 else f"held since turn {r}"
                held[k] = held.get(k, 0) + 1
        known += [f"{k}" + (f" x{n}" if n > 1 else "") for k, n in held.items()]
        out.append(f"  Hand: {sd.get('hand_count', 0)} cards" + (": " + "; ".join(known) if known else "")
                   + f". Deck: {sd.get('deck_count', 0)}")
    return out


def _targets(ts: list[str], snap: dict) -> str:
    """Shorten target lists: 'any enemy minion', 'any enemy (hero or minion)', 'any character'."""
    em = [t for t in ts if t.startswith("enemy ") and t != "enemy hero"]
    ym = [t for t in ts if t.startswith("your ") and t != "your hero"]
    n_em, n_ym = len(snap.get("them", {}).get("board", [])), len(snap.get("me", {}).get("board", []))
    parts = []
    all_em, all_ym = n_em and len(em) == n_em, n_ym and len(ym) == n_ym
    if all_em and "enemy hero" in ts and all_ym and "your hero" in ts:
        return "any character"
    if all_em:
        parts.append("any enemy minion" + (" or the enemy hero" if "enemy hero" in ts else ""))
    else:
        parts += em + (["enemy hero"] if "enemy hero" in ts else [])
    if all_ym and len(ym) > 1:
        parts.append("any of your minions" + (" or your hero" if "your hero" in ts else ""))
    else:
        parts += ym + (["your hero"] if "your hero" in ts else [])
    return ", ".join(parts)


def game_prompt(snap: dict, read: dict, extra: list[str] | None = None, prefix: list[str] | None = None) -> str:
    """prefix: lines that stay the same all game (deck plan, keywords...), put first so the provider can cache them."""
    me, them = snap.get("me", {}), snap.get("them", {})
    mode = snap.get("mode") or modes.label(snap.get("game_type"), snap.get("format"))
    lines = [p for p in (prefix or []) if p] + [f"GAME: {mode}, turn {snap.get('round', 0)} "
             f"({'your' if snap.get('current') == 'me' else 'their'} turn)"
             + {"me": ", you went first", "them": ", you went second"}.get(snap.get("first"), "")]
    rule = modes.rules(snap.get("game_type"), snap.get("format"))
    if rule:
        lines.append("MODE: " + rule)
    lines += _side("YOU", me, True)
    lines.append("YOUR HAND: " + ("; ".join(_card(c) for c in me.get("hand", [])) or "empty"))
    lines += _side("OPPONENT", them, False)
    pt = snap.get("played", {}).get("them", [])
    if pt:
        lines.append("OPPONENT HAS PLAYED: " + ", ".join(f"T{p['turn']} {p['name']}" for p in pt[-15:]))
    ch = snap.get("choice")
    if ch:
        lines.append(f"DECISION NOW: {ch['type'].lower()} from {ch.get('source') or 'the game'} "
                     f"(choose {ch['min']}-{ch['max']}): " + "; ".join(_card(c) for c in ch.get("cards", [])))
    elif snap.get("actions") or snap.get("can_end_turn"):
        acts = []
        for a in snap.get("actions", []):
            t = f"{a['kind']} {a['name']}"
            if a.get("choose_one"):
                t += " (choose one: " + " | ".join(s["name"] + (f" → {', '.join(s['targets'])}" if s["targets"] else "")
                                                   for s in a["choose_one"]) + ")"
            elif a.get("targets"):
                t += " → " + _targets(a["targets"], snap)
            acts.append(t)
        if snap.get("can_end_turn"):
            acts.append("end turn")
        lines.append("DECISION NOW (legal actions):\n  - " + "\n  - ".join(acts))
    notes = (read or {}).get("notes") or []
    if read:
        L = read.get("lethal", {})
        notes = list(notes) + [f"Damage check: board {L.get('board', 0)}, burn {L.get('burn', 0)}, need {L.get('need', 0)}"]
        tr = [t for t in read.get("trades", []) if t["result"] in ("good", "even")][:5]
        if tr:
            notes.append("Trades: " + "; ".join(f"{t['attacker']}→{t['target']} {t['result']}" for t in tr))
        sw = read.get("swing", {})
        if sw:
            notes.append(f"Next turn they can hit you for {sw.get('damage', 0)} with what's on board"
                         + (f" (incl. {sw['hero_power']} from their hero power)" if sw.get("hero_power") else "")
                         + f", before any burn from hand (you have {sw.get('my_health', 0)})")
    if notes:
        lines.append("ANALYSIS:\n  - " + "\n  - ".join(notes))
    for e in extra or []:
        lines.append(e)
    return "\n".join(lines)


def parse_answer(text: str) -> dict:
    out = {"raw": text}
    cur = None
    for line in (text or "").splitlines():
        m = FORMAT_HINT.match(line.strip().lstrip("*-• ").replace("**", ""))
        if m:
            cur = m.group(1).lower()
            out[cur] = m.group(2).strip()
        elif cur and line.strip():
            out[cur] += " " + line.strip()
    out["steps"] = steps(out.get("do") or "")
    return out


_STEP = re.compile(r"(?:^|\s)(\d{1,2})[.)]\s+")


def steps(do: str) -> list[str]:
    """'1. Play X 2. Attack' -> ['Play X', 'Attack']; [] for a one-action answer."""
    marks = list(_STEP.finditer(do))
    if len(marks) < 2:
        return []
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(do)
        out.append(do[m.end():end].strip().rstrip(",;"))
    return [s for s in out if s]
