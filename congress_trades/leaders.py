"""Two leaderboards: who trades most, and whose trades are someone else's.

  active    members ranked by how many disclosures they made, with the volume
            (bracket floors, so a lower bound), how many distinct names, their
            single most-traded name, the share held by someone other than
            themselves, and the share filed past the 45-day deadline.

  spouse    members ranked by the share of their disclosures held by a spouse,
            dependent or child. Joint holdings are shown in their own column and
            never counted as either side: a joint account is both people's.

A member is a legislator, not a filer string, so two spellings of one name are
one row. Both boards count every disclosure, tickered or not, options included:
this is about how much is disclosed, not about scoring it.
"""
from __future__ import annotations

import datetime as dt
import json
from collections import Counter, defaultdict

from . import compliance, db, digest
from .config import CONFIG

OTHERS = ("Spouse", "Dependent", "Child")


def _people(days: int, cfg=CONFIG) -> list[dict]:
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat() if days else ""
    with db.connect(cfg.db_path) as conn:
        mem = {r["member"]: dict(r) for r in conn.execute(
            "SELECT member, bioguide, full_name, party, chamber FROM congress_members")}
        rows = conn.execute(
            """SELECT member, chamber, ticker, owner, amount_min, tx_date, disclosed
                 FROM congress_trades
                WHERE COALESCE(NULLIF(disclosed,''), tx_date) >= ?""", (since,)).fetchall()
    by = defaultdict(lambda: {"filers": Counter(), "owners": Counter(), "tickers": Counter(),
                              "n": 0, "vol": 0, "late": 0, "dated": 0})
    info = {}
    for r in rows:
        m = mem.get(r["member"]) or {}
        pid = m.get("bioguide") or r["member"]
        p = by[pid]
        info.setdefault(pid, {"full_name": m.get("full_name") or r["member"],
                              "party": (m.get("party") or "")[:1],
                              "chamber": m.get("chamber") or r["chamber"] or ""})
        p["filers"][r["member"]] += 1
        p["owners"][r["owner"] or "Self"] += 1
        if r["ticker"]:
            p["tickers"][r["ticker"]] += 1
        p["n"] += 1
        p["vol"] += r["amount_min"] or 0
        try:
            lag = (dt.date.fromisoformat(r["disclosed"]) - dt.date.fromisoformat(r["tx_date"])).days
        except (TypeError, ValueError):
            continue
        if lag >= 0:                       # compliance's rule: a negative lag is garbage
            p["dated"] += 1
            p["late"] += lag > compliance.STATUTORY_DAYS
    out = []
    for pid, p in by.items():
        o = p["owners"]
        others = sum(o[k] for k in OTHERS)
        top = p["tickers"].most_common(1)
        out.append({**info[pid], "pid": pid, "member": p["filers"].most_common(1)[0][0],
                    "n": p["n"], "volume": p["vol"], "names": len(p["tickers"]),
                    "top": top[0][0] if top else "", "top_n": top[0][1] if top else 0,
                    "self": o["Self"], "joint": o["Joint"], "spouse": o["Spouse"],
                    "dependent": o["Dependent"] + o["Child"], "others": others,
                    "others_share": others / p["n"], "joint_share": o["Joint"] / p["n"],
                    "late": p["late"], "late_share": p["late"] / p["dated"] if p["dated"] else None})
    return out


def active(days: int = 0, limit: int = 50, cfg=CONFIG) -> dict:
    rows = sorted(_people(days, cfg), key=lambda r: (-r["n"], r["full_name"]))
    return {"days": days, "members": len(rows), "trades": sum(r["n"] for r in rows),
            "rows": rows[:limit] if limit else rows}


def spouse(days: int = 0, min_trades: int = 20, limit: int = 50, cfg=CONFIG) -> dict:
    rows = [r for r in _people(days, cfg) if r["n"] >= min_trades]
    rows.sort(key=lambda r: (-r["others_share"], -r["n"]))
    allp = _people(days, cfg)
    tot = sum(r["n"] for r in allp)
    return {"days": days, "min_trades": min_trades, "considered": len(rows),
            "share_all": sum(r["others"] for r in allp) / tot if tot else 0,
            "joint_all": sum(r["joint"] for r in allp) / tot if tot else 0,
            "rows": rows[:limit] if limit else rows}


def _who(r):
    return f"{r['full_name']} ({r['party'] or '?'}{(' ' + r['chamber'][:1]) if r['chamber'] else ''})"


def _pct(x):
    return "" if x is None else f"{round(100 * x)}%"


def _window(days):
    return f"in the last {days} days" if days else "across the whole database"


def active_markdown(d: dict) -> str:
    m = digest.money
    L = ["# Most active traders", "",
         f"{d['members']} members made {d['trades']:,} disclosures {_window(d['days'])}. "
         "Volume adds the floor of each disclosed bracket, so it is a lower bound. "
         "**not self** is the share held by a spouse, dependent or child; joint "
         "holdings are in neither column. A long list is not a good record: see the "
         "Scoreboard for that.", "",
         "| # | member | trades | volume (at least) | names | top name | not self | joint | late |",
         "|--:|---|--:|--:|--:|---|--:|--:|--:|"]
    for i, r in enumerate(d["rows"], 1):
        L.append(f"| {i} | {_who(r)} | {r['n']:,} | {m(r['volume'])} | {r['names']} | "
                 f"{r['top']}{f' ({r['top_n']})' if r['top'] else ''} | {_pct(r['others_share'])} | "
                 f"{_pct(r['joint_share'])} | {_pct(r['late_share'])} |")
    return "\n".join(L) + "\n"


def spouse_markdown(d: dict) -> str:
    L = ["# Spouse desk: whose trades are someone else's", "",
         f"Members with at least {d['min_trades']} disclosures {_window(d['days'])}, "
         "ranked by the share held by a spouse, dependent or child. Across every "
         f"member, {_pct(d['share_all'])} of disclosures are held that way and "
         f"{_pct(d['joint_all'])} jointly.", "",
         "The STOCK Act covers a spouse's and dependents' trades, so these are "
         "rightly disclosed. What it changes is how to read a record: a member whose "
         "trades are mostly a spouse's may not have chosen any of them, so their "
         "Scoreboard figures describe the household's account, not their judgement.", "",
         "| # | member | trades | spouse | dependent/child | joint | self | not self |",
         "|--:|---|--:|--:|--:|--:|--:|--:|"]
    for i, r in enumerate(d["rows"], 1):
        L.append(f"| {i} | {_who(r)} | {r['n']:,} | {r['spouse']} | {r['dependent']} | "
                 f"{r['joint']} | {r['self']} | {_pct(r['others_share'])} |")
    return "\n".join(L) + "\n"


def selftest(cfg=CONFIG):
    a = active(cfg=cfg, limit=0)
    rows = a["rows"]
    assert rows and [r["n"] for r in rows] == sorted((r["n"] for r in rows), reverse=True)
    assert len({r["pid"] for r in rows}) == len(rows), "a person appears twice"
    for r in rows:
        assert r["self"] + r["joint"] + r["spouse"] + r["dependent"] <= r["n"]
        assert 0 <= r["others_share"] <= 1
    # every disclosure lands on exactly one person
    with db.connect(cfg.db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM congress_trades").fetchone()[0]
    assert a["trades"] == total, (a["trades"], total)
    s = spouse(cfg=cfg, limit=0)
    assert all(r["n"] >= s["min_trades"] for r in s["rows"])
    sh = [r["others_share"] for r in s["rows"]]
    assert sh == sorted(sh, reverse=True)
    print(f"selftest ok: {len(rows)} people hold all {total:,} disclosures once each; "
          f"{s['considered']} on the spouse desk, sorted")


if __name__ == "__main__":
    print(json.dumps(active(limit=5), indent=2, default=str))
