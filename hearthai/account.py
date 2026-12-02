"""Your account from the running game (read-only, like the collection): gold, dust and other currencies,
unopened packs, the reward tracks (level, XP) and your quests with progress.

Paths (found 2026-12-02, Hearthstone 37.2):
  ServiceManager.s_runtimeServices.m_services -> each ServiceInfo.Service, by class name
  CurrencyManager.m_currencyCaches  Map<CurrencyType, CurrencyCache>   <Amount>, <Type> (1 gold, 2 dust, 8 BG tokens)
  NetCache.m_netCache               Map<Type, object> -> NetCacheBoosters.<BoosterStacks> (Id, Count, EverGrantedCount)
  RewardTrackManager.m_rewardTrackEntries  Dictionary<type, RewardTrack> -> <TrackDataModel> (RewardTrackDataModel)
  QuestManager.m_questState         Dictionary<id, PlayerQuestState> (_QuestId, _Status, _Progress)
  QuestManager.m_questPoolState     Dictionary<id, PlayerQuestPoolState> (_SecondsUntilNextGrant, _RerollAvailableCount)
  GameDbf.Booster / Quest / QuestPool  Dbf<T>.m_records (+24): names, quest text, quota, XP, pool type
"""
from __future__ import annotations

import re
import struct
import time

from . import memreader as mr

CURRENCIES = {1: "gold", 2: "dust", 7: "renown", 8: "bg_tokens"}
QUEST_STATUS = {0: "unknown", 1: "new", 2: "active", 3: "completed", 4: "rewarded", 5: "acked", 6: "rerolled",
                7: "abandoned", 8: "expired"}
POOL_TYPES = {0: "", 1: "Daily", 2: "Weekly", 3: "Event", 4: "Battlegrounds daily", 5: "Battlegrounds weekly"}
TRACK_TYPES = {1: "Rewards track", 2: "Battlegrounds track", 7: "Event track", 8: "Event track", 9: "Event track"}


def _dbf_records(s: mr.Session, name: str) -> list[mr.Obj]:
    gd = s.w.find_class(s.imgs, "GameDbf")
    if not gd:
        raise mr.ReadError("GameDbf not found")
    dbf = s.w.static_ptr(gd, s.dom, name)
    return [mr.Obj(s.w, r) for r in mr.list_items(s.w, s.w.m.u64(dbf + 24)) if r]


def _safe(fn, default=None):
    try:
        return fn()
    except (mr.ReadError, struct.error, OSError, TypeError, ValueError):
        return default


def read_account(pid: int | None = None) -> dict:
    s = mr.Session(pid)
    w = s.w
    out: dict = {"at": time.time(), "errors": []}

    # Currencies
    cur = {}
    try:
        for k, v in mr.map_items(w, s.service("CurrencyManager").ptr("m_currencyCaches"), 4, 8):
            o = mr.Obj(w, struct.unpack("<Q", v)[0])
            t = o.i32("Type")
            cur[CURRENCIES.get(t, f"currency_{t}")] = o.i64("Amount")
    except mr.ReadError as e:
        out["errors"].append(f"currencies: {e}")
    out["currencies"] = cur

    # Packs
    packs = []
    try:
        names = {}
        for r in _dbf_records(s, "Booster"):
            rid = _safe(lambda: r.i32("m_ID"))
            if rid is not None:
                names[rid] = {"name": mr.loc_string(w, _safe(lambda: r.ptr("m_name"), 0)),
                              "set_id": _safe(lambda: r.i32("m_cardSetId"), 0),
                              "order": _safe(lambda: r.i32("m_latestExpansionOrder"), 0)}
        nc = s.service("NetCache")
        for _, v in mr.map_items(w, nc.ptr("m_netCache"), 8, 8):
            p = struct.unpack("<Q", v)[0]
            if p and mr.Obj(w, p).cls == "NetCacheBoosters":
                for st in mr.list_items(w, mr.Obj(w, p).ptr("BoosterStacks")):
                    o = mr.Obj(w, st)
                    bid = o.i32("Id")
                    info = names.get(bid, {})
                    packs.append({"id": bid, "name": info.get("name") or f"Pack {bid}", "count": o.i32("Count"),
                                  "ever": o.i32("EverGrantedCount"), "order": info.get("order", 0)})
                break
    except mr.ReadError as e:
        out["errors"].append(f"packs: {e}")
    packs.sort(key=lambda p: (-p["count"], -p["ever"]))
    out["packs"] = packs

    # Reward tracks
    tracks = []
    try:
        for t, v in mr.dict_items(w, s.service("RewardTrackManager").ptr("m_rewardTrackEntries")):
            rt = mr.Obj(w, v)
            dm = _safe(lambda: rt.obj("TrackDataModel"))
            if dm is None:
                continue
            tr = {"type": int(t), "kind": TRACK_TYPES.get(int(t), "Track"), "active": _safe(lambda: rt.bool("IsActive"), False)}
            for key, field in (("level", "m_Level"), ("xp", "m_Xp"), ("xp_needed", "m_XpNeeded"), ("bonus_pct", "m_XpBonusPercent"),
                               ("season", "m_Season"), ("unclaimed", "m_Unclaimed"), ("cap", "m_LevelHardCap"),
                               ("soft_cap", "m_LevelSoftCap"), ("total_xp", "m_TotalXp")):
                tr[key] = _safe(lambda f=field: dm.i32(f))
            tr["paid"] = _safe(lambda: dm.bool("m_PaidRewardsUnlocked"), False)
            tr["expired"] = _safe(lambda: dm.bool("m_Expired"), False)
            for key, field in (("name", "m_Name"), ("time_left", "m_TimeRemainingText"), ("description", "m_ShortDescription")):
                tr[key] = _safe(lambda f=field: dm.str(f), "") or ""
            tracks.append(tr)
    except mr.ReadError as e:
        out["errors"].append(f"reward tracks: {e}")
    tracks.sort(key=lambda t: (not t["active"], t["type"]))
    out["tracks"] = tracks

    # Quests
    quests = []
    pools = []
    try:
        qdef, pool_type = {}, {}
        for r in _safe(lambda: _dbf_records(s, "QuestPool"), []) or []:
            rid = _safe(lambda: r.i32("m_ID"))
            if rid is not None:
                pool_type[rid] = {"type": _safe(lambda: r.i32("m_questPoolType"), 0),
                                  "rerolls_max": _safe(lambda: r.i32("m_rerollCountMax"), 0)}
        wanted = set()
        qm = s.service("QuestManager")
        states = [(k, mr.Obj(w, v)) for k, v in mr.dict_items(w, qm.ptr("m_questState"))]
        for _, q in states:
            wanted.add(_safe(lambda: q.i32("_QuestId")))
        for r in _dbf_records(s, "Quest"):
            rid = _safe(lambda: r.i32("m_ID"))
            if rid in wanted:
                qdef[rid] = {"name": mr.loc_string(w, _safe(lambda: r.ptr("m_name"), 0)),
                             "description": mr.loc_string(w, _safe(lambda: r.ptr("m_description"), 0)),
                             "quota": _safe(lambda: r.i32("m_quota"), 0), "xp": _safe(lambda: r.i32("m_rewardTrackXp"), 0),
                             "pool": _safe(lambda: r.i32("m_questPoolId"), 0), "track": _safe(lambda: r.i32("m_rewardTrackType"), 0)}
        for _, q in states:
            qid = _safe(lambda: q.i32("_QuestId"))
            st = QUEST_STATUS.get(_safe(lambda: q.i32("_Status"), 0), "unknown")
            d = qdef.get(qid, {})
            desc = d.get("description", "")
            desc = re.sub(r"\$q", str(d.get("quota", "")), desc).replace("\n", " ")
            desc = re.sub(r"</?[bi]>", "", desc)
            quests.append({"id": qid, "status": st, "progress": _safe(lambda: q.i32("_Progress"), 0), "quota": d.get("quota", 0),
                           "name": d.get("name", ""), "description": desc, "xp": d.get("xp", 0),
                           "pool": POOL_TYPES.get(pool_type.get(d.get("pool"), {}).get("type", 0), ""),
                           "track": d.get("track", 0)})
        for k, v in mr.dict_items(w, qm.ptr("m_questPoolState")):
            o = mr.Obj(w, v)
            pid_ = _safe(lambda: o.i32("_QuestPoolId"), k)
            pools.append({"id": pid_, "type": POOL_TYPES.get(pool_type.get(pid_, {}).get("type", 0), ""),
                          "next_in": _safe(lambda: o.i32("_SecondsUntilNextGrant"), 0),
                          "rerolls": _safe(lambda: o.i32("_RerollAvailableCount"), 0),
                          "banked": _safe(lambda: o.i32("_BankedQuestCount"), 0)})
    except mr.ReadError as e:
        out["errors"].append(f"quests: {e}")
    out["quests"] = [q for q in quests if q["status"] in ("new", "active", "completed")]
    out["pools"] = pools
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(read_account(), indent=1))
