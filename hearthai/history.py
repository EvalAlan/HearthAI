"""History views: your record sliced every useful way, insights, a daily chart and activity calendar,
advice tracking, the playbook, the match list (with CSV) and one match in detail."""
from __future__ import annotations

import csv
import io
import time
from collections import defaultdict
from datetime import date, datetime, timedelta


def rec(rows: list[dict]) -> dict:
    w = sum(1 for r in rows if r.get("result") == "WON")
    l = sum(1 for r in rows if r.get("result") == "LOST")
    return {"won": w, "lost": l, "games": w + l, "pct": round(100 * w / (w + l)) if w + l else None}


def by(rows: list[dict], key, min_games: int = 1) -> list[dict]:
    groups: dict = defaultdict(list)
    for r in rows:
        k = key(r) if callable(key) else r.get(key)
        groups[k or "?"].append(r)
    out = [{"name": k, **rec(v)} for k, v in groups.items()]
    out = [o for o in out if o["games"] >= min_games]
    out.sort(key=lambda o: (-o["games"], o["name"]))
    return out


def length(r: dict) -> str:
    t = r.get("turns") or 0
    return "short (≤6 turns)" if t <= 6 else "medium (7-10)" if t <= 10 else "long (11+)"


def mulligan_kind(r: dict) -> str:
    m = r.get("mulligan") or {}
    off, kept = len(m.get("offered") or []), len(m.get("kept") or [])
    if not off:
        return "?"
    return "kept all" if kept == off else "replaced all" if kept == 0 else "replaced some"


def day(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else None


def view(games: list[dict], playbook: list[dict]) -> dict:
    done = [g for g in games if g.get("result") in ("WON", "LOST", "TIED")]
    ranked = [g for g in done if "RANKED" in (g.get("game_type") or "")]
    out = {"overall": rec(done), "last10": rec(done[:10]), "ranked": rec(ranked),
           "first": rec([g for g in done if g.get("first") == 1]), "second": rec([g for g in done if g.get("first") == 0]),
           "by_deck": by(done, lambda g: g.get("deck_name") or f"{g.get('my_class')} (other deck)"),
           "by_class": by(done, "my_class"), "by_opp_class": by(done, "opp_class"),
           "by_archetype": by(done, lambda g: g.get("opp_archetype") or f"{g.get('opp_class')} (unnamed)"),
           "by_length": by(done, length), "by_mulligan": by(done, mulligan_kind),
           "by_mode": by(done, lambda g: f"{(g.get('format') or '').replace('FT_', '').title()} {(g.get('game_type') or '').replace('GT_', '').replace('_', ' ').title()}".strip())}
    # Streak
    streak, kind = 0, None
    for g in done:
        if kind is None:
            kind = g["result"]
        if g["result"] != kind:
            break
        streak += 1
    out["streak"] = {"kind": kind, "count": streak}
    # Today
    today = date.today().strftime("%Y-%m-%d")
    out["today"] = rec([g for g in done if day(g.get("started")) == today])
    # Daily chart (last 30 days) and activity calendar (26 weeks)
    per_day: dict = defaultdict(lambda: {"won": 0, "lost": 0})
    for g in done:
        d = day(g.get("started"))
        if d:
            per_day[d]["won" if g["result"] == "WON" else "lost"] += g["result"] != "TIED"
    out["daily"] = [{"day": (date.today() - timedelta(days=i)).strftime("%Y-%m-%d"),
                     **per_day.get((date.today() - timedelta(days=i)).strftime("%Y-%m-%d"), {"won": 0, "lost": 0})}
                    for i in range(29, -1, -1)]
    start = date.today() - timedelta(days=date.today().weekday() + 7 * 25)
    out["calendar"] = [{"day": (start + timedelta(days=i)).strftime("%Y-%m-%d"),
                        "games": sum(per_day.get((start + timedelta(days=i)).strftime("%Y-%m-%d"), {"won": 0, "lost": 0}).values())}
                       for i in range((date.today() - start).days + 1)]
    # Concessions and game length
    conc = [g for g in done if g.get("conceded") == "me"]
    out["concessions"] = {"count": len(conc), "of": len(done),
                          "at_full_health": sum(1 for g in conc if (g.get("health") or [{}])[-1].get("me", 0) >= 20)}
    durs = [g["duration"] for g in done if g.get("duration")]
    out["avg_minutes"] = round(sum(durs) / len(durs) / 60, 1) if durs else None
    # Advice tracking: did you play what the turn advice named, and how did those games go?
    adv_rows = []
    for g in done:
        a = g.get("advice") or []
        if a:
            rate = sum(x["rate"] for x in a) / len(a)
            adv_rows.append((g, rate))
    out["advice"] = {"games": len(adv_rows),
                     "follow_rate": round(100 * sum(r for _, r in adv_rows) / len(adv_rows)) if adv_rows else None,
                     "followed": rec([g for g, r in adv_rows if r >= 0.6]), "ignored": rec([g for g, r in adv_rows if r < 0.6])}
    out["insights"] = insights(out)
    out["playbook"] = playbook[:20]
    out["games"] = [summary(g) for g in games]
    return out


def insights(v: dict) -> list[str]:
    out = []
    o = v["overall"]
    if o["games"] < 3:
        out.append(f"{o['games']} game{'s' if o['games'] != 1 else ''} recorded so far: the breakdowns get useful after about 10.")
    f, s = v["first"], v["second"]
    if f["games"] >= 3 and s["games"] >= 3 and f["pct"] is not None and s["pct"] is not None and abs(f["pct"] - s["pct"]) >= 15:
        out.append(f"You win {f['pct']}% going first but {s['pct']}% going second.")
    for row in v["by_archetype"]:
        if row["games"] >= 3 and row["pct"] is not None and row["pct"] <= 30:
            out.append(f"{row['name']} beats you: {row['won']}-{row['lost']}.")
        elif row["games"] >= 3 and row["pct"] is not None and row["pct"] >= 70:
            out.append(f"You beat {row['name']} {row['won']}-{row['lost']}.")
    for row in v["by_length"]:
        if row["games"] >= 4 and row["pct"] is not None and row["pct"] <= 30:
            out.append(f"You lose most {row['name']} games ({row['won']}-{row['lost']}).")
    a = v["advice"]
    if a["followed"]["games"] >= 3 and a["ignored"]["games"] >= 3 and a["followed"]["pct"] is not None and a["ignored"]["pct"] is not None:
        out.append(f"When you follow the advice you're {a['followed']['won']}-{a['followed']['lost']}; when you don't, "
                   f"{a['ignored']['won']}-{a['ignored']['lost']}.")
    c = v["concessions"]
    if c["count"] and c["at_full_health"]:
        out.append(f"{c['at_full_health']} of your {c['count']} concessions were at 20+ health: check the board before giving up.")
    st = v["streak"]
    if st["count"] >= 3:
        out.append(f"You're on a {st['count']}-game {'winning' if st['kind'] == 'WON' else 'losing'} streak.")
    return out


def summary(g: dict) -> dict:
    keep = ("key", "started", "duration", "result", "my_class", "opp_class", "opp_name", "opp_archetype", "deck_name",
            "turns", "first", "game_type", "format", "conceded", "opp_ai")
    out = {k: g.get(k) for k in keep}
    out["has_timeline"] = bool(g.get("timeline"))
    return out


def detail(g: dict, review: dict | None) -> dict:
    """One match: tiles, health by turn, the timeline grouped by turn, mulligan, advice and review."""
    rounds: dict = defaultdict(lambda: {"me": [], "them": []})
    for e in g.get("timeline") or []:
        rounds[e["round"]][e["who"]].append(e)
    out = {k: v for k, v in g.items() if k not in ("my_played", "opp_played")}
    out["rounds"] = [{"round": r, **rounds[r]} for r in sorted(rounds)]
    out["review"] = review
    return out


def to_csv(games: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date", "result", "mode", "deck", "your class", "opponent class", "opponent deck", "opponent", "first",
                "turns", "minutes", "conceded", "mulligan kept"])
    for g in games:
        w.writerow([datetime.fromtimestamp(g["started"]).strftime("%Y-%m-%d %H:%M") if g.get("started") else "",
                    g.get("result"), f"{g.get('format', '')} {g.get('game_type', '')}", g.get("deck_name") or "",
                    g.get("my_class"), g.get("opp_class"), g.get("opp_archetype") or "", g.get("opp_name") or "",
                    "yes" if g.get("first") else "no", g.get("turns"),
                    round(g["duration"] / 60, 1) if g.get("duration") else "", g.get("conceded") or "",
                    ", ".join((g.get("mulligan") or {}).get("kept") or [])])
    return buf.getvalue()
