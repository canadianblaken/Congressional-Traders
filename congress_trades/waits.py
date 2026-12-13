"""How long each trade took to go public, and whether that wait can be trusted.

The wait is the disclosure date minus the trade date. The STOCK Act allows 45
days, so a longer wait is a late filing. compliance.py explains why a long wait
is usually real (members do file years-old trades in one batch) and why a
negative one is always a typo.

Some waits look wrong without being negative. judge() names the reason, so the
app can mark the wait and say what is off about it:

  bad_date      traded after it was disclosed: a date is mistyped on the filing
  not_serving   traded while the member was not in office, so the 45 days never
                applied (Jefferson Shreve's 3,698 days is this)
  year_typo     the only late trade on a filing whose other trades were all on
                time, and almost exactly a whole number of years older than them
  odd_one_out   the only late trade on an otherwise on-time filing, not a whole
                year off: it may be a real forgotten trade or a mistyped date
  scanned       late, on scanned paper read by a vision model

The first three are not counted as late: the wait is wrong, or the rule did not
apply. The last two still count, because the wait may well be right.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections import defaultdict

LATE_DAYS = 45
NOT_LATE = {"bad_date", "not_serving", "year_typo"}
YEAR_SLACK = 31          # days either side of a whole number of years


def lag(traded: str | None, disclosed: str | None) -> int | None:
    """Days from the trade to its disclosure, or None if either date is unreadable."""
    try:
        return (dt.date.fromisoformat((disclosed or "")[:10])
                - dt.date.fromisoformat((traded or "")[:10])).days
    except ValueError:
        return None


def median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = len(xs)
    return xs[k // 2] if k % 2 else (xs[k // 2 - 1] + xs[k // 2]) / 2


def _day(iso: str) -> str:
    d = dt.date.fromisoformat(iso[:10])
    return f"{d.day} {d:%b %Y}"


def _years(k: int) -> str:
    return f"{k} year" if k == 1 else f"{k} years"


def _serving(spans, traded: str) -> tuple[bool, str]:
    """(in office on that day, why not) for one member's terms."""
    if any(s <= traded <= e for s, e in spans):
        return True, ""
    first = min(s for s, _ in spans)
    if traded < first:
        return False, f"Traded on {_day(traded)}, before they took office on {_day(first)}."
    return False, f"Traded on {_day(traded)}, between their terms in office."


def judge(rows: list[dict], spans: dict, scanned: set) -> dict:
    """{id: {lag, late, concern, note}} for rows carrying id, tx_date, disclosed,
    doc_id and bioguide. `spans` maps bioguide to [(start, end)] terms in office;
    a member missing from it is never judged on office dates."""
    lags = {r["id"]: lag(r.get("tx_date"), r.get("disclosed")) for r in rows}
    by_doc = defaultdict(list)
    for r in rows:
        by_doc[r.get("doc_id")].append(r["id"])
    out = {}
    for r in rows:
        n = lags[r["id"]]
        res = {"lag": n, "late": False, "concern": None, "note": ""}
        out[r["id"]] = res
        if n is None:
            continue
        if n < 0:
            res["concern"] = "bad_date"
            res["note"] = (f"Traded on {_day(r['tx_date'])} but disclosed on "
                           f"{_day(r['disclosed'])}, before the trade happened. One of "
                           "the dates is mistyped on the filing, so this wait can't be right.")
            continue
        if n <= LATE_DAYS:
            continue
        res["late"] = True
        terms = spans.get(r.get("bioguide") or "")
        if terms:
            ok, why = _serving(terms, r["tx_date"][:10])
            if not ok:
                res.update(late=False, concern="not_serving", note=why +
                           " The 45-day rule only covers trades made in office, "
                           "so this wait isn't a late filing.")
                continue
        others = [lags[i] for i in by_doc[r.get("doc_id")] if i != r["id"]]
        others = [o for o in others if o is not None]
        if len(others) >= 2 and max(others) <= LATE_DAYS:
            mid = median(others)
            k = round((n - mid) / 365.25)
            if k >= 1 and abs(n - mid - 365.25 * k) <= YEAR_SLACK:
                res.update(late=False, concern="year_typo", note=(
                    f"The other {len(others)} trades on this filing went public within "
                    f"{max(others)} days, but this one is almost exactly {_years(k)} "
                    "older. That looks like a mistyped year on the filing, so it isn't "
                    "counted as late."))
            else:
                res.update(concern="odd_one_out", note=(
                    f"The other {len(others)} trades on this filing went public within "
                    f"{max(others)} days; only this one took {n} days. It may be a "
                    "trade the member forgot, or a mistyped date. Check the filing."))
            continue
        if r.get("doc_id") in scanned:
            res.update(concern="scanned", note=(
                "This filing is scanned paper, read by a vision model. Check the dates "
                "against the PDF before relying on this wait."))
    return out


# --- loading ------------------------------------------------------------------

def spans(cfg) -> dict:
    """bioguide -> [(start, end)] terms in office, from the roster cache. Empty
    when the roster has not been fetched with terms yet: nothing is judged on
    office dates then, rather than guessed."""
    p = cfg.cache_dir / "legislators_terms.json"
    try:
        return {b: [tuple(t) for t in ts] for b, ts in json.loads(p.read_text()).items()}
    except (OSError, ValueError):
        return {}


def scanned_docs(conn) -> set:
    try:
        return {d for (d,) in conn.execute("SELECT doc_id FROM scan_docs")}
    except sqlite3.Error:
        return set()


def load(conn, cfg) -> list[dict]:
    """Every trade with its person, party and judged wait. A person filed under
    two spellings of their name is one person: `who` is their bioguide id when
    known, else the filed name."""
    rows = [dict(r) for r in conn.execute(
        """SELECT t.id, t.member, t.chamber, t.ticker, t.tx_type, t.tx_date, t.disclosed,
                  t.amount_min, t.doc_id, COALESCE(m.bioguide,'') bioguide,
                  COALESCE(NULLIF(m.full_name,''), t.member) name,
                  COALESCE(m.party,'') party
             FROM congress_trades t LEFT JOIN congress_members m ON m.member = t.member""")]
    verdicts = judge(rows, spans(cfg), scanned_docs(conn))
    for r in rows:
        r.update(verdicts[r["id"]])
        r["who"] = r["bioguide"] or r["member"]
    return rows
