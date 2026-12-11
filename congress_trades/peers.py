"""Trading groups: who trades like whom.

Two lenses, because "similar trades" means two different things:

  groups    what people trade. Each person is a vector of their sector mix plus
            the names they trade, a name weighted by how rare it is among members
            (AAPL is traded by nearly everyone and says little; ET or SIRI says a
            lot). People are joined by average-linkage clustering on cosine
            similarity, and a group stops growing once its members are, on
            average, less alike than THRESHOLD. Each group is labelled by the
            sectors it leans on and the names most of its members share.

  in step   when they trade it. Two people are in step when they buy (or sell)
            the same name within STEP_DAYS of each other. The score is the
            rarity-weighted share of both records that has such a partner trade,
            so a pair who both bought one obscure name the same week outranks two
            index-heavy accounts that overlap by sheer volume.

A person is a legislator, not a filer string: one member filing under two
spellings (``C. Scott Franklin`` and ``Scott Franklin``) is one record here.
Options are left out, as everywhere else they would be scored, and one decision
reported on several lines (self and joint, same name, same day) counts once.

What this cannot tell you: a shared group usually means a shared kind of
account -- a broker-run, diversified portfolio looks like every other one -- not
coordination. Being in step is a fact about dates, not about intent.
"""
from __future__ import annotations

import bisect
import datetime as dt
import json
import math
import sqlite3
from collections import Counter, defaultdict

from . import assets, db
from .config import CONFIG

DAYS = 1095            # the window: three years of trade dates
MIN_TRADES = 10        # below this a record is too thin to place
THRESHOLD = 0.45       # average similarity a group must keep to grow
SECTOR_WEIGHT = 0.6    # share of the vector given to sector mix vs individual names
STEP_DAYS = 30
UNCLASSIFIED = "Unclassified"


# --- data ------------------------------------------------------------------------

def load(days: int = DAYS, cfg=CONFIG) -> dict:
    """People with at least one non-option, tickered buy or sell in the window."""
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat() if days else ""
    today = dt.date.today().isoformat()
    with db.connect(cfg.db_path) as conn:
        mem = {r["member"]: dict(r) for r in conn.execute(
            "SELECT member, bioguide, full_name, party, chamber FROM congress_members")}
        sector = dict(conn.execute("SELECT ticker, sector FROM ticker_sectors"))
        rows = conn.execute(
            """SELECT member, chamber, ticker, tx_type, tx_date, asset_name
                 FROM congress_trades
                WHERE ticker != '' AND tx_type IN ('buy','sell')
                  AND tx_date >= ? AND tx_date <= ?""", (since, today)).fetchall()

    people: dict[str, dict] = {}
    seen = set()
    for r in rows:
        if assets.is_option(r["asset_name"]):
            continue
        try:
            day = dt.date.fromisoformat(r["tx_date"][:10]).toordinal()
        except ValueError:
            continue
        m = mem.get(r["member"]) or {}
        pid = m.get("bioguide") or r["member"]
        key = (pid, r["ticker"], r["tx_type"], day)
        if key in seen:
            continue
        seen.add(key)
        p = people.setdefault(pid, {"pid": pid, "full_name": m.get("full_name") or r["member"],
                                    "party": (m.get("party") or "")[:1],
                                    "chamber": m.get("chamber") or r["chamber"] or "",
                                    "filers": Counter(), "trades": []})
        p["filers"][r["member"]] += 1
        p["trades"].append((r["ticker"], r["tx_type"], day))
    for p in people.values():
        # The filer string Explore and the member panel know them by: their most used.
        p["member"] = p["filers"].most_common(1)[0][0]
        p["n"] = len(p["trades"])
    return {"people": people, "sector": sector, "since": since}


# --- the "what they trade" lens ------------------------------------------------------

def _unit(d: dict) -> dict:
    n = math.sqrt(sum(x * x for x in d.values())) or 1.0
    return {k: x / n for k, x in d.items()}


def vectors(people: dict, sector: dict, sector_weight: float = SECTOR_WEIGHT) -> dict:
    tick = {pid: Counter(t for t, _, _ in p["trades"]) for pid, p in people.items()}
    n = len(people)
    df = Counter(t for c in tick.values() for t in c)
    out = {}
    for pid, c in tick.items():
        # A name everyone trades carries no information (log 1 = 0), so it drops out.
        tv = _unit({t: (1 + math.log(k)) * math.log(n / df[t]) for t, k in c.items() if df[t] < n})
        sv = _unit(Counter({s: k for s, k in Counter(
            sector.get(t, UNCLASSIFIED) for t, _, _ in people[pid]["trades"]).items()}))
        v = {("t", k): x * math.sqrt(1 - sector_weight) for k, x in tv.items()}
        v.update({("s", k): x * math.sqrt(sector_weight) for k, x in sv.items()})
        out[pid] = v
    return out


def cosine(a: dict, b: dict) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(k, 0.0) for k, x in a.items())


def cluster(ids: list, sim: dict, threshold: float) -> list[list]:
    """Average linkage, merging the most alike pair of groups until none averages
    `threshold`. Group-to-group averages are updated in place (Lance-Williams), so
    this stays fast at a few hundred people."""
    groups = {i: [x] for i, x in enumerate(ids)}
    avg = {}
    for i in groups:
        for j in groups:
            if i < j:
                avg[(i, j)] = sim[(ids[i], ids[j])]
    while avg:
        (i, j), best = max(avg.items(), key=lambda kv: kv[1])
        if best < threshold:
            break
        ni, nj = len(groups[i]), len(groups[j])
        for k in list(groups):
            if k in (i, j):
                continue
            a = avg.pop((min(i, k), max(i, k)))
            b = avg.pop((min(j, k), max(j, k)))
            avg[(min(i, k), max(i, k))] = (ni * a + nj * b) / (ni + nj)
        del avg[(i, j)]
        groups[i] += groups.pop(j)
    return sorted(groups.values(), key=lambda g: (-len(g), g))


def _describe(members: list, people: dict, sector: dict) -> dict:
    mix = Counter()
    holders = Counter()
    for pid in members:
        tr = people[pid]["trades"]
        for s, k in Counter(sector.get(t, UNCLASSIFIED) for t, _, _ in tr).items():
            mix[s] += k / len(tr) / len(members)
        holders.update({t for t, _, _ in tr})
    named = [(s, v) for s, v in mix.most_common() if s != UNCLASSIFIED]
    top = named[:2]
    label = " + ".join(s for s, _ in top) or "Funds & unclassified"
    if top and top[0][1] < 0.2:
        label = "Diversified: " + label
    need = max(2, math.ceil(len(members) / 2))
    shared = [t for t, k in holders.most_common() if k >= need][:8]
    return {"label": label, "sectors": [[s, round(v, 3)] for s, v in mix.most_common(4)],
            "shared": shared}


# --- the "when they trade it" lens ---------------------------------------------------

def in_step(people: dict, step_days: int = STEP_DAYS) -> dict:
    n = len(people)
    holders = defaultdict(set)
    index = defaultdict(list)                      # (ticker, dir) -> sorted [(day, pid)]
    for pid, p in people.items():
        for t, x, d in p["trades"]:
            holders[t].add(pid)
            index[(t, x)].append((d, pid))
    for v in index.values():
        v.sort()
    idf = {t: math.log(n / len(s)) for t, s in holders.items()}
    weight = {pid: sum(idf[t] for t, _, _ in p["trades"]) for pid, p in people.items()}
    hit = defaultdict(float)
    moves = defaultdict(Counter)
    for a, p in people.items():
        for t, x, d in p["trades"]:
            v = index[(t, x)]
            lo = bisect.bisect_left(v, (d - step_days, ""))
            hi = bisect.bisect_right(v, (d + step_days, "￿"))
            for b in {q for _, q in v[lo:hi] if q != a}:
                hit[(a, b)] += idf[t]
                moves[tuple(sorted((a, b)))][f"{t} {x}"] += 1
    score = {}
    for (a, b) in moves:
        w = weight[a] + weight[b]
        score[(a, b)] = score[(b, a)] = (hit[(a, b)] + hit[(b, a)]) / w if w else 0.0
    return {"score": score, "moves": moves}


# --- the report ------------------------------------------------------------------

def build(days: int = DAYS, min_trades: int = MIN_TRADES, threshold: float = THRESHOLD,
          cfg=CONFIG) -> dict:
    data = load(days, cfg)
    people = {k: p for k, p in data["people"].items() if p["n"] >= min_trades}
    sector = data["sector"]
    ids = sorted(people)
    vec = vectors(people, sector)
    sim = {}
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            sim[(a, b)] = sim[(b, a)] = cosine(vec[a], vec[b])

    pub = lambda pid: {k: people[pid][k] for k in ("pid", "member", "full_name", "party", "chamber", "n")}
    groups, loners = [], []
    for g in cluster(ids, sim, threshold):
        if len(g) == 1:
            loners.append(pub(g[0]))
            continue
        pairs = [sim[(a, b)] for i, a in enumerate(g) for b in g[i + 1:]]
        groups.append({"id": len(groups) + 1, **_describe(g, people, sector),
                       "cohesion": round(sum(pairs) / len(pairs), 3),
                       "parties": dict(Counter(people[p]["party"] or "?" for p in g)),
                       "members": sorted((pub(p) for p in g), key=lambda r: -r["n"])})

    steps = in_step(people)
    pairs = sorted(((s, a, b) for (a, b), s in steps["score"].items() if a < b),
                   reverse=True)
    top_pairs = [{"a": pub(a), "b": pub(b), "score": round(s, 3),
                  "count": sum(steps["moves"][(a, b)].values()),
                  "moves": [k for k, _ in steps["moves"][(a, b)].most_common(5)]}
                 for s, a, b in pairs[:25] if s > 0]

    group_of = {m["pid"]: g["id"] for g in groups for m in g["members"]}
    like = {}
    for a in ids:
        near = sorted(((sim[(a, b)], b) for b in ids if b != a), reverse=True)[:5]
        step = sorted(((s, b) for (x, b), s in steps["score"].items() if x == a), reverse=True)[:5]
        like[a] = {"group": group_of.get(a),
                   "like": [{**pub(b), "sim": round(s, 3)} for s, b in near],
                   "in_step": [{**pub(b), "score": round(s, 3),
                                "moves": [k for k, _ in steps["moves"][tuple(sorted((a, b)))]
                                          .most_common(4)]} for s, b in step if s > 0]}
    return {"since": data["since"], "days": days, "min_trades": min_trades,
            "threshold": threshold, "step_days": STEP_DAYS, "people": len(ids),
            "groups": groups, "loners": loners, "pairs": top_pairs, "like": like,
            # every filer string of a placed person, so member and group lookups
            # work whichever spelling the caller holds
            "filers": {f: pid for pid in ids for f in data["people"][pid]["filers"]}}


def for_member(d: dict, member: str) -> dict | None:
    pid = d["filers"].get(member)
    if not pid:
        return None
    out = dict(d["like"][pid])
    g = next((g for g in d["groups"] if g["id"] == out["group"]), None)
    out["group"] = ({"id": g["id"], "label": g["label"], "size": len(g["members"]),
                     "shared": g["shared"]} if g else None)
    return out


def group_filers(d: dict, gid: int) -> list[str]:
    """Every filer string of every member of group `gid`, for filtering trades."""
    pids = {m["pid"] for g in d["groups"] if g["id"] == gid for m in g["members"]}
    return sorted(f for f, pid in d["filers"].items() if pid in pids)


def to_markdown(d: dict) -> str:
    who = lambda p: f"{p['full_name']} ({p['party'] or '?'}{(' ' + p['chamber'][:1]) if p['chamber'] else ''})"
    L = ["# Trading groups: who trades like whom", "",
         f"{d['people']} members with at least {d['min_trades']} stock trades since "
         f"{d['since'] or 'the start of the data'}, grouped two ways. **Groups** are about "
         "*what* they trade: sector mix plus the names they share, with names everyone "
         "trades counting for little. **In step** is about *when*: the same name, the "
         f"same direction, within {d['step_days']} days.", "",
         "A shared group usually means a shared kind of account (a broker-run, "
         "diversified portfolio looks like every other one), not coordination. Open a "
         "member for their closest matches, or pick a group in Explore to see its trades.", "",
         f"## Groups ({len(d['groups'])})", "",
         "Members are listed busiest first, with their trade count. **alike** is the "
         "group's average similarity (1.0 would be identical records).", "",
         "| # | style | size | parties | alike | most of them trade | members |",
         "|--:|---|--:|---|--:|---|---|"]
    for g in d["groups"]:
        parties = " ".join(f"{k}{v}" for k, v in sorted(g["parties"].items()))
        names = "; ".join(f"{m['full_name']} {m['n']}" for m in g["members"])
        L.append(f"| {g['id']} | {g['label']} | {len(g['members'])} | {parties} | "
                 f"{g['cohesion']:.2f} | {', '.join(g['shared']) or '-'} | {names} |")
    L.append("")
    if d["loners"]:
        L += [f"## Their own style ({len(d['loners'])})", "",
              "Close to no group: " + "; ".join(f"{who(p)} {p['n']}" for p in d["loners"]) + ".", ""]
    L += ["## In step: pairs who trade the same names at the same time", "",
          "Score is the rarity-weighted share of both records with a matching trade by "
          "the other, same direction, within the window. 1.0 would be identical.", "",
          "| pair | score | in-step trades | most often |", "|---|--:|--:|---|"]
    L += [f"| {who(p['a'])} & {who(p['b'])} | {p['score']:.2f} | {p['count']} | "
          f"{', '.join(p['moves'])} |" for p in d["pairs"]]
    return "\n".join(L) + "\n"


def selftest(cfg=CONFIG):
    # clustering: two obvious blocs and a loner
    ids = ["a", "b", "c", "d", "e"]
    s = {}
    for x in ids:
        for y in ids:
            s[(x, y)] = 0.9 if {x, y} <= {"a", "b"} or {x, y} <= {"c", "d"} else 0.05
    assert cluster(ids, s, 0.45) == [["a", "b"], ["c", "d"], ["e"]], cluster(ids, s, 0.45)
    # in step: inside the window counts, outside does not, direction must match
    day = dt.date(2025, 1, 10).toordinal()
    ppl = {"A": {"trades": [("X", "buy", day), ("Y", "buy", day)]},
           "B": {"trades": [("X", "buy", day + 20), ("Y", "buy", day + 90)]},
           "C": {"trades": [("X", "sell", day), ("Z", "buy", day)]}}
    st = in_step(ppl)
    assert set(st["moves"]) == {("A", "B")}, dict(st["moves"])
    assert st["moves"][("A", "B")] == Counter({"X buy": 2})
    # the real database: every placed person once, groups disjoint
    d = build(cfg=cfg)
    placed = [m["pid"] for g in d["groups"] for m in g["members"]] + [p["pid"] for p in d["loners"]]
    assert len(placed) == len(set(placed)) == d["people"], (len(placed), d["people"])
    assert all(len(g["members"]) >= 2 for g in d["groups"])
    one = next(iter(d["filers"]))
    assert for_member(d, one) is not None
    if d["groups"]:
        assert group_filers(d, d["groups"][0]["id"])
    print(f"selftest ok: {d['people']} people, {len(d['groups'])} groups, "
          f"{len(d['loners'])} on their own, {len(d['pairs'])} in-step pairs; "
          "clustering and the step window behave on synthetic cases")


if __name__ == "__main__":
    print(json.dumps(build(), indent=2, default=str)[:3000])
