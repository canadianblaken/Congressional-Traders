"""The JSON the app reads: trades, tickers, members, trends, summary stats."""
from __future__ import annotations

import bisect
import datetime as dt
import re
import sqlite3

from .. import annual
from .. import db
from .. import peers
from .. import prices
from .. import profiles
from .. import scorecard
from .. import waits
from ..config import CONFIG

# --- database summary --------------------------------------------------------

def stats() -> dict:
    db = CONFIG.db_path
    if not db.exists():
        return {"contact": bool(CONFIG.contact)}
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        one = lambda q: (conn.execute(q).fetchone() or [0])[0]
        out = {
            "trades": one("SELECT COUNT(*) FROM congress_trades"),
            "members": one("SELECT COUNT(*) FROM congress_members"),
            "priced": one("SELECT COUNT(*) FROM trade_returns WHERE ret_90 IS NOT NULL"),
            "tickers": one("SELECT COUNT(DISTINCT ticker) FROM congress_trades WHERE ticker != ''"),
            "latest": one("SELECT MAX(disclosed) FROM congress_trades"),
            "first": one("SELECT MIN(disclosed) FROM congress_trades WHERE disclosed != ''"),
            "contact": bool(CONFIG.contact),
        }
        conn.close()
        # The one finding every ranking here has to be read against.
        out["persistence"] = _cached("persistence", lambda: scorecard.persistence(
            scorecard.members(CONFIG.default_floor, "90", cfg=CONFIG)))
        return out
    except sqlite3.Error as e:
        return {"error": str(e)}


# --- live data API -----------------------------------------------------------

SORTS = {"date": "COALESCE(NULLIF(t.disclosed,''), t.tx_date)", "tx": "t.tx_date",
         "member": "t.member", "ticker": "t.ticker", "amount": "t.amount_min",
         "ret": "r.ret_90", "alpha": "alpha(t.tx_type, r.ret_90, r.bench_90)",
         "lag": "JULIANDAY(NULLIF(t.disclosed,'')) - JULIANDAY(NULLIF(t.tx_date,''))"}
LATE_DAYS = 45          # compliance.STATUTORY_DAYS; a negative lag is a bad date, not early


def _peers():
    return _cached("peers", peers.build)


def _ro():
    conn = sqlite3.connect(f"file:{CONFIG.db_path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    # The one definition of "did this trade work", callable from SQL. Every query
    # here uses it instead of spelling the formula out: the copies this replaced
    # had drifted -- sorting ignored a sell's direction, and exchanges scored as buys.
    conn.create_function("alpha", 3, scorecard.alpha, deterministic=True)
    return conn


def api_trades(q: dict) -> dict:
    """Filtered, sorted, paged trades straight from sqlite -- this is what makes the
    explorer live: every control is a query, not a re-render of a baked payload."""
    if not CONFIG.db_path.exists():
        return {"rows": [], "total": 0, "note": "no database yet"}
    where, params = ["1=1"], []
    text = (q.get("q") or [""])[0].strip()
    if text:
        where.append("(t.member LIKE ? OR t.ticker LIKE ? OR t.asset_name LIKE ?)")
        params += [f"%{text}%"] * 3
    for key, col in (("member", "t.member"), ("ticker", "t.ticker"),
                     ("chamber", "t.chamber"), ("type", "t.tx_type"), ("owner", "t.owner")):
        v = (q.get(key) or [""])[0].strip()
        if v:
            where.append(f"{col} = ?")
            params.append(v)
    floor = (q.get("floor") or ["0"])[0]
    if re.fullmatch(r"\d{1,9}", floor) and int(floor):
        where.append("t.amount_min >= ?")
        params.append(int(floor))
    since = (q.get("since") or [""])[0]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
        where.append("COALESCE(NULLIF(t.disclosed,''), t.tx_date) >= ?")
        params.append(since)
    # A string bound, so "2026-02-31" closes a month whatever its length.
    until = (q.get("until") or [""])[0]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", until):
        where.append("COALESCE(NULLIF(t.disclosed,''), t.tx_date) <= ?")
        params.append(until)
    if (q.get("late") or [""])[0] == "1":
        where.append(f"({SORTS['lag']}) > {LATE_DAYS}")
    group = (q.get("group") or [""])[0]
    if re.fullmatch(r"\d{1,4}", group):
        filers = peers.group_filers(_peers() or {"groups": [], "filers": {}}, int(group))
        where.append(f"t.member IN ({','.join('?' * len(filers))})" if filers else "0")
        params += filers
    if (q.get("tickered") or [""])[0] == "1":
        where.append("t.ticker != ''")
    if (q.get("watched") or [""])[0] == "1":
        with _ro() as c:
            w = db.watchlist(c)
        wm, wt = sorted(w["member"]), sorted(w["ticker"])
        where.append(f"(t.member IN ({','.join('?' * len(wm))}) "
                     f"OR t.ticker IN ({','.join('?' * len(wt))}))" if wm or wt else "0")
        params += [*wm, *wt]

    sort = SORTS.get((q.get("sort") or ["date"])[0], SORTS["date"])
    desc = "ASC" if (q.get("dir") or ["desc"])[0] == "asc" else "DESC"
    try:
        limit = min(max(int((q.get("limit") or ["100"])[0]), 1), 500)
        offset = max(int((q.get("offset") or ["0"])[0]), 0)
    except ValueError:
        limit, offset = 100, 0

    sql_from = ("FROM congress_trades t LEFT JOIN trade_returns r ON r.trade_id = t.id "
                "LEFT JOIN congress_members m ON m.member = t.member WHERE " + " AND ".join(where))
    try:
        conn = _ro()
        total = conn.execute(f"SELECT COUNT(*) {sql_from}", params).fetchone()[0]
        rows = conn.execute(
            f"""SELECT t.id, t.chamber, t.member, m.full_name, m.party, t.ticker,
                       t.asset_name, t.tx_type, t.tx_date, t.disclosed, t.amount_range,
                       t.amount_min, t.doc_url, r.ret_90, r.bench_90, t.owner,
                       CAST({SORTS['lag']} AS INTEGER) lag
                {sql_from} ORDER BY {sort} {desc} NULLS LAST LIMIT ? OFFSET ?""",
            [*params, limit, offset]).fetchall()
        out = [dict(r) for r in rows]
        conn.close()
    except sqlite3.Error as e:
        return {"rows": [], "total": 0, "error": str(e)}
    for r in out:
        r["alpha"] = scorecard.alpha(r["tx_type"], r["ret_90"], r["bench_90"])
        _verdict(r)
    return {"rows": out, "total": total, "limit": limit, "offset": offset}


def api_watch() -> dict:
    """The watchlist, with a display name and 90-day trade count per entry."""
    if not CONFIG.db_path.exists():
        return {"member": [], "ticker": []}
    since = (dt.date.today() - dt.timedelta(days=90)).isoformat()
    with _ro() as conn:
        w, names = db.watchlist(conn), db.ticker_names(conn)
        full = {m: f for m, f in conn.execute("SELECT member, full_name FROM congress_members")}
        n = lambda col, v: conn.execute(
            f"SELECT COUNT(*) FROM congress_trades WHERE {col} = ? "
            "AND COALESCE(NULLIF(disclosed,''), tx_date) >= ?", (v, since)).fetchone()[0]
        return {"member": [{"value": m, "name": full.get(m) or m, "n90": n("member", m)}
                           for m in sorted(w["member"])],
                "ticker": [{"value": t, "name": names.get(t, ""), "n90": n("ticker", t)}
                           for t in sorted(w["ticker"])]}


def watch_set(body: dict) -> dict:
    """Add or remove one member, or one or more tickers. A member is matched like
    the CLI does: any part of the name, refused unless exactly one fits."""
    kind, text, on = body.get("kind"), str(body.get("value", "")).strip(), body.get("on", True)
    if kind not in ("member", "ticker") or not text or len(text) > 400:
        raise ValueError("pick member or ticker, and a value")
    with db.connect(CONFIG.db_path) as conn:
        if kind == "member":
            hits = db.resolve_member(conn, text)
            if len(hits) != 1:
                raise ValueError(f"no member matches {text!r}" if not hits else
                                 f"{text!r} matches {len(hits)}: " + "; ".join(hits[:8]))
            db.watch(conn, "member", hits[0], bool(on))
        else:
            syms = text.replace(",", " ").upper().split()
            if not all(re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", s) for s in syms):
                raise ValueError("tickers are letters, e.g. AAPL MSFT BRK.B")
            for s in syms:
                db.watch(conn, "ticker", s, bool(on))
    return api_watch()


def api_names() -> dict:
    """ticker -> a readable name, for hover text."""
    if not CONFIG.db_path.exists():
        return {}
    try:
        with _ro() as conn:
            return db.ticker_names(conn)
    except sqlite3.Error:
        return {}


def api_facets() -> dict:
    """The values the filter controls offer. Read once per load, so the explorer
    never invents a member or ticker that is not actually in this database."""
    if not CONFIG.db_path.exists():
        return {"members": [], "tickers": []}
    try:
        conn = _ro()
        members = [dict(r) for r in conn.execute(
            """SELECT t.member, COALESCE(m.full_name,'') full_name, COALESCE(m.party,'') party,
                      COALESCE(m.chamber,t.chamber) chamber, COUNT(*) n
                 FROM congress_trades t LEFT JOIN congress_members m ON m.member=t.member
                GROUP BY t.member ORDER BY n DESC""").fetchall()]
        tickers = [dict(r) for r in conn.execute(
            """SELECT ticker, COUNT(*) n FROM congress_trades WHERE ticker != ''
                GROUP BY ticker ORDER BY n DESC LIMIT 400""").fetchall()]
        conn.close()
        pg = _peers() or {"groups": []}
        groups = [{"id": g["id"], "label": g["label"], "n": len(g["members"])}
                  for g in pg["groups"]]
        return {"members": members, "tickers": tickers, "groups": groups}
    except sqlite3.Error as e:
        return {"members": [], "tickers": [], "error": str(e)}


def _price_trend(sym: str, marks: list[dict]) -> dict:
    """The cached close series for one name, bucketed to keep the line readable.

    Daily closes over ten years are 2,500 points in a 150px panel chart: past
    roughly a year the noise stops being information, so longer spans collapse to
    the last close of each week or month. The disclosures ride on the same
    buckets, which is the whole point of drawing them together -- you are looking
    for whether Congress moved before the line did."""
    s = prices.cached(sym)
    if not s:
        return {}
    days = sorted(d for d in s if isinstance(s.get(d), (int, float)))
    if len(days) < 8:
        return {}
    # Start a little before the first disclosure: the run-up is context, but the
    # decade of price history before anyone in Congress touched the name is not.
    first = min((m["d"] for m in marks if m["d"]), default="")
    if first:
        try:
            start = (dt.date.fromisoformat(first) - dt.timedelta(days=120)).isoformat()
            days = [d for d in days if d >= start] or days
        except ValueError:
            pass
    span = (dt.date.fromisoformat(days[-1]) - dt.date.fromisoformat(days[0])).days
    bucket = "day" if span <= 420 else "week" if span <= 2600 else "month"

    def key(d: str) -> str:
        if bucket == "day":
            return d
        if bucket == "month":
            return d[:7]
        day = dt.date.fromisoformat(d)
        return (day - dt.timedelta(days=day.weekday())).isoformat()

    closes: dict[str, tuple[str, float]] = {}
    for d in days:                         # last close wins, so each bucket ends where it ended
        closes[key(d)] = (d, float(s[d]))
    labels = sorted(closes)
    buys = [0] * len(labels)
    sells = [0] * len(labels)
    for m in marks:
        if not m["d"]:
            continue
        # A disclosure landing on a Saturday or a holiday has no bucket of its own,
        # so it attaches to the next one that exists -- the same forward walk the
        # return calculation uses. Exact matching silently drops a third of them.
        i = bisect.bisect_left(labels, key(m["d"]))
        if i >= len(labels):
            i = len(labels) - 1            # disclosed after the last cached close
        buys[i] += m["buys"] or 0
        sells[i] += m["sells"] or 0
    return {"bucket": bucket, "labels": labels,
            "close": [round(closes[k][1], 4) for k in labels],
            "asof": [closes[k][0] for k in labels],
            "buys": buys, "sells": sells}


def api_ticker(sym: str, q: dict, allow_fetch: bool = True) -> dict:
    """Everything known about one name, for the click-through from a chart bar.

    Deliberately not windowed the way the chart is: you arrive here asking what the
    whole record on this ticker looks like, and a panel that silently inherited the
    chart's date filter would answer a different question than the one asked.

    `allow_fetch` lets a stock opened before the `profiles` step reached it look
    its description up now. A read-only portal passes False: it writes nothing."""
    sym = (sym or "").strip().upper()
    if not sym or not re.fullmatch(r"[A-Z0-9.\-]{1,12}", sym):
        return {"error": "bad symbol"}
    if not CONFIG.db_path.exists():
        return {"error": "no database"}
    try:
        conn = _ro()
        agg = conn.execute(
            """SELECT COUNT(*) n,
                      SUM(CASE WHEN LOWER(tx_type) LIKE 'b%' THEN 1 ELSE 0 END) buys,
                      SUM(CASE WHEN LOWER(tx_type) LIKE 's%' THEN 1 ELSE 0 END) sells,
                      SUM(CASE WHEN LOWER(tx_type) LIKE 'b%' THEN amount_min ELSE 0 END) buy_vol,
                      SUM(CASE WHEN LOWER(tx_type) LIKE 's%' THEN amount_min ELSE 0 END) sell_vol,
                      COUNT(DISTINCT member) members,
                      MIN(COALESCE(NULLIF(disclosed,''), tx_date)) first_seen,
                      MAX(COALESCE(NULLIF(disclosed,''), tx_date)) last_seen
                 FROM congress_trades WHERE ticker = ?""", (sym,)).fetchone()
        if not agg or not agg["n"]:
            conn.close()
            return {"ticker": sym, "agg": {"n": 0}}
        sector = conn.execute(
            """SELECT sector, COALESCE(company,'') company, COALESCE(sic_desc,'') sic_desc
                 FROM ticker_sectors WHERE ticker = ?""", (sym,)).fetchone()
        prof = db.profile(conn, sym)
        name = conn.execute(
            """SELECT asset_name FROM congress_trades
                WHERE ticker = ? AND asset_name != '' ORDER BY LENGTH(asset_name)
                LIMIT 1""", (sym,)).fetchone()
        # Median, not mean, to match how the scorecard reports a record.
        alphas = [r[0] for r in conn.execute(
            """SELECT alpha(t.tx_type, r.ret_90, r.bench_90)
                 FROM congress_trades t JOIN trade_returns r ON r.trade_id = t.id
                WHERE t.ticker = ?""",
            (sym,)).fetchall() if r[0] is not None]
        trades = [dict(r) for r in conn.execute(
            """SELECT t.id, t.member, COALESCE(m.full_name,'') full_name,
                      COALESCE(m.party,'') party, t.chamber, t.tx_type, t.tx_date,
                      t.disclosed, t.amount_min, t.amount_range, COALESCE(t.owner,'') owner,
                      t.doc_url, r.ret_90, r.bench_90
                 FROM congress_trades t LEFT JOIN congress_members m ON m.member = t.member
                 LEFT JOIN trade_returns r ON r.trade_id = t.id
                WHERE t.ticker = ?
                ORDER BY COALESCE(NULLIF(t.disclosed,''), t.tx_date) DESC, t.id DESC""",
            (sym,)).fetchall()]
        months = [dict(r) for r in conn.execute(
            """SELECT substr(COALESCE(NULLIF(disclosed,''), tx_date),1,7) ym,
                      SUM(CASE WHEN LOWER(tx_type) LIKE 'b%' THEN 1 ELSE 0 END) buys,
                      SUM(CASE WHEN LOWER(tx_type) LIKE 's%' THEN 1 ELSE 0 END) sells
                 FROM congress_trades WHERE ticker = ? AND ym != ''
                GROUP BY ym ORDER BY ym""", (sym,)).fetchall()]
        marks = [dict(r) for r in conn.execute(
            """SELECT COALESCE(NULLIF(disclosed,''), tx_date) d,
                      SUM(CASE WHEN LOWER(tx_type) LIKE 'b%' THEN 1 ELSE 0 END) buys,
                      SUM(CASE WHEN LOWER(tx_type) LIKE 's%' THEN 1 ELSE 0 END) sells
                 FROM congress_trades
                WHERE ticker = ? AND COALESCE(NULLIF(disclosed,''), tx_date) != ''
                GROUP BY d ORDER BY d""", (sym,)).fetchall()]
        conn.close()
    except sqlite3.Error as e:
        return {"error": str(e)}
    a = dict(agg)
    a["net"] = (a["buy_vol"] or 0) - (a["sell_vol"] or 0)
    med = None
    if alphas:
        alphas.sort()
        k = len(alphas)
        med = alphas[k // 2] if k % 2 else (alphas[k // 2 - 1] + alphas[k // 2]) / 2
    for r in trades:
        r["alpha"] = scorecard.alpha(r["tx_type"], r["ret_90"], r["bench_90"])
        _verdict(r)
    members = sorted(_people(_wt()["by_ticker"].get(sym, [])), key=lambda m: -m["n"])
    a["members"] = len(members)             # people, not spellings of their names
    if prof is None and allow_fetch:
        prof = profiles.fetch_one(CONFIG, sym, quick=True)
    profile = ({"title": prof.get("wiki_title", ""), "url": prof.get("wiki_url", ""),
                "extract": prof.get("extract", "")}
               if prof and prof.get("status") == "ok" else None)
    return {"ticker": sym, "asset_name": name["asset_name"] if name else "",
            "sector": sector["sector"] if sector else "",
            "company": sector["company"] if sector else "",
            "sic_desc": sector["sic_desc"] if sector else "",
            "profile": profile, "agg": a,
            "alpha_med": med, "alpha_n": len(alphas),
            "members": members, "trades": trades, "months": months,
            "price": _price_trend(sym, marks)}


# --- filing waits ----------------------------------------------------------------
# Every trade's wait, judged once per database change by waits.py: whether it is
# late, and whether it looks wrong (and why). Every view reads this one table, so a
# trade flagged on the stock page is flagged in Explore and on the member page too.

def _wt() -> dict:
    def build():
        conn = _ro()
        try:
            rows = waits.load(conn, CONFIG)
        finally:
            conn.close()
        out = {"rows": rows, "by_id": {}, "by_ticker": {}, "by_member": {}}
        for r in rows:
            out["by_id"][r["id"]] = r
            if r["ticker"]:
                out["by_ticker"].setdefault(r["ticker"], []).append(r)
            out["by_member"].setdefault(r["member"], []).append(r)
        return out
    return _cached("waits", build) or {"rows": [], "by_id": {}, "by_ticker": {}, "by_member": {}}


def _verdict(r: dict) -> dict:
    """Give one trade row (with its id) its wait, lateness and any doubt about it."""
    w = _wt()["by_id"].get(r.get("id"))
    r["lag_days"] = w["lag"] if w else waits.lag(r.get("tx_date"), r.get("disclosed"))
    r["late"] = bool(w and w["late"])
    r["concern"] = w["concern"] if w else None
    r["note"] = w["note"] if w else ""
    return r


def _counted(rows) -> list[int]:
    """The waits that mean something: readable, and not judged wrong or exempt."""
    return [r["lag"] for r in rows
            if r["lag"] is not None and r["concern"] not in waits.NOT_LATE]


def _sign(t) -> int:
    t = (t or "").lower()
    return 1 if t.startswith("b") else -1 if t.startswith("s") else 0


def _people(rows) -> list[dict]:
    """Trades grouped by person: a member filed under two spellings is one seat."""
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r["who"], []).append(r)
    out = []
    for who, rs in by.items():
        names: dict[str, int] = {}
        for r in rs:
            names[r["member"]] = names.get(r["member"], 0) + 1
        med = waits.median(_counted(rs))
        out.append({"who": who, "member": max(names, key=names.get), "name": rs[0]["name"],
                    "full_name": rs[0]["name"], "party": (rs[0]["party"] or "")[:1],
                    "chamber": rs[0]["chamber"], "n": len(rs),
                    "buys": sum(1 for r in rs if _sign(r["tx_type"]) > 0),
                    "sells": sum(1 for r in rs if _sign(r["tx_type"]) < 0),
                    "net": sum((r["amount_min"] or 0) * _sign(r["tx_type"]) for r in rs),
                    "late": sum(1 for r in rs if r["late"]),
                    "flagged": sum(1 for r in rs if r["concern"]),
                    "med_wait": med, "med": med})
    return out


def _dated(r) -> str:
    return (r.get("disclosed") or r.get("tx_date") or "")[:10]


def _cut(q: dict, default: str = "365") -> str:
    days = (q.get("days") or [default])[0]
    if re.fullmatch(r"\d{1,5}", days) and int(days):
        return (dt.date.today() - dt.timedelta(days=int(days))).isoformat()
    return ""


def _member_waits(names: list[str], recent: list[dict]) -> dict:
    """One person's record of going public: totals, and each quarter's disclosures
    split into on time and late, so a batch of old trades filed at once shows up as
    the spike it is."""
    by = _wt()["by_member"]
    rs = [r for n in names for r in by.get(n, [])]
    quarters: dict[str, dict] = {}
    for r in rs:
        d = _dated(r)
        if not d:
            continue
        k = f"{d[:4]}Q{(int(d[5:7]) - 1) // 3 + 1}"
        q = quarters.setdefault(k, {"ym": k, "on_time": 0, "late": 0, "flagged": 0})
        q["late" if r["late"] else "on_time"] += 1
        q["flagged"] += bool(r["concern"])
    return {"n": len(rs), "late": sum(1 for r in rs if r["late"]),
            "flagged": sum(1 for r in rs if r["concern"]),
            "med": waits.median(_counted(rs)),
            "quarters": [quarters[k] for k in sorted(quarters)], "trades": recent}


def api_chamber(q: dict) -> dict:
    """Everyone who disclosed a trade in the window, one seat per person, with how
    they traded and how long they took to say so; plus the window's totals, the
    slowest filers and the newest disclosures."""
    if not CONFIG.db_path.exists():
        return {"seats": [], "totals": {}, "slowest": [], "recent": []}
    cut = _cut(q)
    ch = (q.get("chamber") or [""])[0]
    rows = [r for r in _wt()["rows"] if _dated(r) >= cut
            and (ch not in ("House", "Senate") or r["chamber"] == ch)]
    seats = _people(rows)
    lags = _counted(rows)
    slowest = sorted((s for s in seats if s["late"]), key=lambda s: (-s["late"], -s["n"]))[:8]
    recent = sorted(rows, key=lambda r: (_dated(r), r["id"]), reverse=True)[:8]
    return {"since": cut, "seats": seats,
            "totals": {"trades": len(rows), "late": sum(1 for r in rows if r["late"]),
                       "flagged": sum(1 for r in rows if r["concern"]),
                       "counted": len(lags), "med": waits.median(lags), "people": len(seats),
                       "latest": max((_dated(r) for r in rows), default="")},
            "slowest": slowest,
            "recent": [{k: r[k] for k in ("id", "member", "name", "party", "ticker", "tx_type",
                                          "tx_date", "disclosed", "amount_min", "lag",
                                          "late", "concern", "note")} for r in recent]}


def api_late_months(q: dict) -> dict:
    """Disclosures per month, how many were late, and who filed the most late ones:
    late filings come in bursts, and a burst is usually one member's backlog."""
    if not CONFIG.db_path.exists():
        return {"rows": []}
    cut = _cut(q, "730")
    ch = (q.get("chamber") or [""])[0]
    months: dict[str, dict] = {}
    for r in _wt()["rows"]:
        d = _dated(r)
        if not d or d < cut or (ch in ("House", "Senate") and r["chamber"] != ch):
            continue
        m = months.setdefault(d[:7], {"ym": d[:7], "total": 0, "late": 0, "flagged": 0,
                                      "_by": {}})
        m["total"] += 1
        m["flagged"] += bool(r["concern"])
        if r["late"]:
            m["late"] += 1
            k = (r["name"], r["member"])
            m["_by"][k] = m["_by"].get(k, 0) + 1
    rows = []
    for k in sorted(months):
        m = months[k]
        by = m.pop("_by")
        top = max(by, key=by.get) if by else ("", "")
        rows.append({**m, "top": top[0], "top_member": top[1], "top_n": by.get(top, 0)})
    return {"since": cut, "rows": rows}


def api_member(name: str) -> dict:
    """Everything known about one person, for the drill-down panel."""
    try:
        conn = _ro()
        row = conn.execute(
            "SELECT * FROM congress_members WHERE member = ?", (name,)).fetchone()
        prof = dict(row) if row else {}
        names = [name]
        if prof.get("bioguide"):
            names = [r[0] for r in conn.execute(
                "SELECT member FROM congress_members WHERE bioguide = ? ORDER BY member",
                (prof["bioguide"],))] or [name]
        prof["aliases"] = names
        inn = f"({','.join('?' * len(names))})"
        if prof.get("bioguide"):
            prof["committees"] = [dict(r) for r in conn.execute(
                "SELECT name, rank FROM member_committees WHERE bioguide = ?"
                if _has_col(conn, "member_committees", "rank") else
                "SELECT name FROM member_committees WHERE bioguide = ?",
                (prof["bioguide"],)).fetchall()]
        agg = conn.execute(
            """SELECT COUNT(*) n,
                      SUM(CASE WHEN LOWER(t.tx_type) LIKE 'b%' THEN 1 ELSE 0 END) buys,
                      SUM(CASE WHEN LOWER(t.tx_type) LIKE 's%' THEN 1 ELSE 0 END) sells,
                      SUM(t.amount_min) vol,
                      AVG(JULIANDAY(t.disclosed) - JULIANDAY(t.tx_date)) lag
                 FROM congress_trades t WHERE t.member IN """ + inn, names).fetchone()
        prof["agg"] = dict(agg) if agg else {}
        prof["top"] = [dict(r) for r in conn.execute(
            """SELECT ticker, COUNT(*) n,
                      SUM(CASE WHEN LOWER(tx_type) LIKE 'b%' THEN amount_min
                               WHEN LOWER(tx_type) LIKE 's%' THEN -amount_min
                               ELSE 0 END) net
                 FROM congress_trades
                WHERE member IN """ + inn + """ AND ticker != '' GROUP BY ticker
                ORDER BY n DESC LIMIT 12""", names).fetchall()]
        recent = [dict(r) for r in conn.execute(
            """SELECT t.id, t.ticker, t.asset_name, t.tx_type, t.tx_date, t.disclosed,
                      t.amount_range, t.amount_min, COALESCE(t.owner,'') owner, t.doc_url
                 FROM congress_trades t WHERE t.member IN """ + inn + """
                ORDER BY COALESCE(NULLIF(t.disclosed,''), t.tx_date) DESC, t.id DESC
                LIMIT 40""", names).fetchall()]
        prof["annual"] = annual.member_summary(conn, name)
        conn.close()
        for r in recent:
            _verdict(r)
        prof["waits"] = _member_waits(names, recent)
        prof["compliance"] = _member_compliance(name)
        prof["finance"] = _member_finance(prof.get("bioguide"))
        prof["score"] = _member_score(name)
        pg = _peers()
        prof["peers"] = peers.for_member(pg, name) if pg else None
        return prof
    except sqlite3.Error as e:
        return {"error": str(e)}


# The other disclosure streams, joined onto one person. Each comes from the module
# that owns its rules -- compliance decides what counts as late, finance what counts
# as in-jurisdiction PAC money -- so the panel can never disagree with the report.
_whole: dict = {}


def _cached(name: str, fn):
    """A whole-dataset result, rebuilt only when the database file has changed."""
    stamp = CONFIG.db_path.stat().st_mtime if CONFIG.db_path.exists() else 0
    hit = _whole.get(name)
    if not hit or hit[0] != stamp:
        try:
            hit = _whole[name] = (stamp, fn())
        except Exception:                      # a report that cannot build is absent, not fatal
            hit = _whole[name] = (stamp, None)
    return hit[1]


def _member_compliance(name: str) -> dict | None:
    from .. import compliance
    d = _cached("compliance", lambda: compliance.build(CONFIG))
    m = ((d or {}).get("members") or {}).get(name)
    return {k: m.get(k) for k in ("total_trades", "late_count", "late_share",
                                  "worst_lag", "median_late_lag")} if m else None


def _member_score(name: str) -> dict:
    """The scoreboard's own figures for this member, or why there are none. The
    panel used to average alpha itself -- a mean over every trade, where the
    scoreboard takes a median over closed windows above the default floor -- and
    the two could disagree in sign for the same person."""
    d = _cached("scorecard", lambda: {m["member"]: m for m in scorecard.members(
        CONFIG.default_floor, "90", cfg=CONFIG)}) or {}
    m = d.get(name)
    if not m:
        return {"min": scorecard.MIN_TRADES}
    o = m["overall"]
    return {"med": o["med"], "smed": o["smed"], "beat": o["beat"], "n": o["n"]}


def _member_finance(bioguide: str | None) -> dict | None:
    from .. import finance
    if not bioguide:
        return None
    d = _cached("finance", lambda: finance.run(None, CONFIG))
    return next((o for o in (d or {}).get("overlaps") or []
                 if o.get("bioguide") == bioguide), None)


TOP_METRICS = {
    "net":     "ABS(buy_vol - sell_vol)",
    "volume":  "(buy_vol + sell_vol)",
    "count":   "n",
    "members": "members",
}

DATED = "COALESCE(NULLIF(t.disclosed,''), t.tx_date)"


def _window(q: dict) -> tuple[list[str], list]:
    """Shared filters for the aggregate views: window, floor, chamber."""
    where, params = ["t.ticker != ''"], []
    days = (q.get("days") or ["365"])[0]
    if re.fullmatch(r"\d{1,5}", days) and int(days):
        cut = (dt.date.today() - dt.timedelta(days=int(days))).isoformat()
        where.append(f"{DATED} >= ?")
        params.append(cut)
    floor = (q.get("floor") or ["0"])[0]
    if re.fullmatch(r"\d{1,9}", floor) and int(floor):
        where.append("t.amount_min >= ?")
        params.append(int(floor))
    ch = (q.get("chamber") or [""])[0]
    if ch in ("House", "Senate"):
        where.append("t.chamber = ?")
        params.append(ch)
    return where, params


def api_top(q: dict) -> dict:
    """Most-traded names, by whichever measure the reader asked for.

    Net flow is buying minus selling, so it is ordered by absolute size: the point
    is what moved, and a name Congress dumped is as informative as one it bought.
    Amounts are disclosed brackets, so every dollar figure is a floor, never exact."""
    if not CONFIG.db_path.exists():
        return {"rows": [], "metric": "net"}
    metric = (q.get("metric") or ["net"])[0]
    order = TOP_METRICS.get(metric, TOP_METRICS["net"])
    where, params = _window(q)
    try:
        limit = min(max(int((q.get("limit") or ["18"])[0]), 3), 40)
    except ValueError:
        limit = 18
    sql = f"""
        SELECT ticker,
               SUM(CASE WHEN LOWER(t.tx_type) LIKE 'b%' THEN t.amount_min ELSE 0 END) buy_vol,
               SUM(CASE WHEN LOWER(t.tx_type) LIKE 's%' THEN t.amount_min ELSE 0 END) sell_vol,
               SUM(CASE WHEN LOWER(t.tx_type) LIKE 'b%' THEN 1 ELSE 0 END) buys,
               SUM(CASE WHEN LOWER(t.tx_type) LIKE 's%' THEN 1 ELSE 0 END) sells,
               COUNT(*) n, COUNT(DISTINCT t.member) members
          FROM congress_trades t
         WHERE {' AND '.join(where)}
         GROUP BY ticker HAVING n > 0
         ORDER BY {order} DESC LIMIT ?"""
    try:
        conn = _ro()
        rows = [dict(r) for r in conn.execute(sql, [*params, limit]).fetchall()]
        conn.close()
    except sqlite3.Error as e:
        return {"rows": [], "error": str(e)}
    for r in rows:
        r["net"] = (r["buy_vol"] or 0) - (r["sell_vol"] or 0)
        r["volume"] = (r["buy_vol"] or 0) + (r["sell_vol"] or 0)
        r["count"] = r["n"]
    return {"rows": rows, "metric": metric if metric in TOP_METRICS else "net"}


def api_timeline(q: dict) -> dict:
    """Buying and selling per month -- the shape of the trend behind the top names."""
    if not CONFIG.db_path.exists():
        return {"rows": []}
    where, params = _window(q)
    where[0] = "1=1"                       # the timeline counts untickered rows too
    sql = f"""
        SELECT substr({DATED},1,7) ym,
               SUM(CASE WHEN LOWER(t.tx_type) LIKE 'b%' THEN t.amount_min ELSE 0 END) buy_vol,
               SUM(CASE WHEN LOWER(t.tx_type) LIKE 's%' THEN t.amount_min ELSE 0 END) sell_vol,
               SUM(CASE WHEN LOWER(t.tx_type) LIKE 'b%' THEN 1 ELSE 0 END) buys,
               SUM(CASE WHEN LOWER(t.tx_type) LIKE 's%' THEN 1 ELSE 0 END) sells,
               COUNT(*) n, COUNT(DISTINCT t.member) members
          FROM congress_trades t
         WHERE {' AND '.join(where)} AND substr({DATED},1,7) != ''
         GROUP BY ym ORDER BY ym"""
    try:
        conn = _ro()
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        conn.close()
        # The window's first month is usually partial; a click-through needs the cut.
        cut = next((p for w, p in zip(where[1:], params) if w.startswith(DATED)), "")
        return {"rows": rows, "since": cut}
    except sqlite3.Error as e:
        return {"rows": [], "error": str(e)}


def _has_col(conn, table: str, col: str) -> bool:
    try:
        return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))
    except sqlite3.Error:
        return False


