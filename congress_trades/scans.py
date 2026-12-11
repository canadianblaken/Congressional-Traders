"""Reading the House filings that are scanned paper.

Some members file their Periodic Transaction Reports on paper (House DocIDs that
start with 8). The PDF is a picture with no text layer, so pdftotext returns
nothing and the parser stores nothing: those members' trades are simply absent.
Ro Khanna and Michael McCaul, two of the busiest traders in Congress, are
missing that way.

This reads each scanned page with a vision model. The paper form is a grid: an
asset name and owner code per row, an X under Purchase / Sale / Exchange, two
dates, and an X under one of eleven amount columns (A-K). The model returns what
it sees, including EVERY column it saw marked, and nothing is believed until it
passes the checks below:

  - exactly one transaction type, and exactly one amount column, marked
  - a transaction date that parses, is not after the filing date and not more
    than three years before it
  - an asset name

A page with any row that fails is read again with the retry model (by default
the larger one), so the cheap model does the easy pages and the costly one only
the hard ones. A page that still fails is recorded and skipped, never stored.

Scans are often rotated. Each page is sent turned the way the previous page
needed; the model reports whether the text is upright, and a page that is not is
turned and read again.

Tickers: the form asks for the full asset name, not a symbol, so most rows are
stored untickered. A ticker is kept only when it is printed on the page in
parentheses. The existing `resolve` job then labels the rest under its own four
checks, exactly as it does for text filings.

Where the rows go: congress_trades, keyed (doc_id, row_idx) like every House row.
The nightly collect parses zero rows from these documents, so it never touches
them. Which documents were read this way, with which model and at what cost, is
in scan_docs and scan_pages, so a scan-read trade can always be found or undone.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

import requests

from . import collect, db
from .config import CONFIG

# $ per million tokens (input, output). Haiku is the default reader; Sonnet the retry.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00),
          "claude-opus-5-5": (4.00, 20.00)}
ALIASES = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}
DEFAULT_MODEL = "claude-haiku-5-5"
RETRY_MODEL = "claude-sonnet-5-5"
TEXT_MIN = 100            # fewer non-space characters than this = no text layer
PAGE_PX = 1400            # long side of the page image sent to the model
MAX_LOOKBACK_DAYS = 3 * 366
MAX_NOTICE_DAYS = 180     # transaction to notification; a longer gap is usually a misread year

# The paper form's amount columns, in the strings the text parser stores.
AMOUNTS = {
    "A": (1001, "$1,001 - $15,000"), "B": (15001, "$15,001 - $50,000"),
    "C": (50001, "$50,001 - $100,000"), "D": (100001, "$100,001 - $250,000"),
    "E": (250001, "$250,001 - $500,000"), "F": (500001, "$500,001 - $1,000,000"),
    "G": (1000001, "$1,000,001 - $5,000,000"), "H": (5000001, "$5,000,001 - $25,000,000"),
    "I": (25000001, "$25,000,001 - $50,000,000"), "J": (50000000, "$50,000,000"),
    "K": (1000000, "$1,000,000"),       # spouse/dependent asset over $1,000,000
}
TYPES = {"purchase": "buy", "sale": "sell", "exchange": "exchange"}
OWNERS = {"SP": "Spouse", "JT": "Joint", "DC": "Dependent", "": "Self"}

SCHEMA = {
    "type": "object",
    "properties": {
        "orientation": {"type": "string",
                        "enum": ["upright", "upside_down", "tops_point_left", "tops_point_right"]},
        "page_kind": {"type": "string", "enum": ["transactions", "cover_or_other"]},
        "rows": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "owner_code": {"type": "string", "enum": ["", "SP", "JT", "DC"]},
                "asset_name": {"type": "string"},
                "ticker_printed": {"type": "string"},
                "type_marks": {"type": "array", "items": {
                    "type": "string", "enum": ["purchase", "sale", "exchange", "partial"]}},
                "tx_date": {"type": "string"},
                "notified_date": {"type": "string"},
                "amount_marks": {"type": "array", "items": {
                    "type": "string", "enum": list(AMOUNTS)}},
            },
            "required": ["owner_code", "asset_name", "ticker_printed", "type_marks",
                         "tx_date", "notified_date", "amount_marks"],
            "additionalProperties": False}},
    },
    "required": ["orientation", "page_kind", "rows"],
    "additionalProperties": False,
}

SYSTEM = """You transcribe one page of a scanned US House Periodic Transaction Report \
(a paper financial disclosure form) into JSON. Report only what is on the page; never \
guess or fill in.

First say how the page is turned: "upright" if the printed text reads normally; \
"upside_down"; "tops_point_left" if the tops of the letters point to the left edge; \
"tops_point_right" if they point to the right edge. If it is not upright, still \
return an empty rows list; the page will be turned and sent again.

page_kind is "transactions" if the page has the transaction grid with at least one \
filled row, otherwise "cover_or_other".

For each filled transaction row, top to bottom:
- owner_code: the SP/DC/JT column ("" if blank).
- asset_name: the full asset name exactly as written. Ignore shaded header bars that \
name a trust or account; they are not transactions. Ignore the form's printed \
instructions and its printed sample row (e.g. "Example Mega Corp"); only rows the \
filer filled in are transactions.
- ticker_printed: a ticker symbol only if one is printed in parentheses in the name, \
otherwise "".
- type_marks: every Type of Transaction column with a mark in this row: "purchase", \
"sale", "exchange"; add "partial" if the Partial Transaction column is marked. List \
every marked column, even if that looks wrong.
- tx_date and notified_date: as written (MM/DD/YY), "" if blank.
- amount_marks: the letter (A-K) of EVERY Amount of Transaction column with a mark in \
this row. Read the column letter from the header above the mark; a mark may sit a \
little high or low in its cell. List every marked column, even if that looks wrong."""

ROTATE_FIX = {"upside_down": 180, "tops_point_left": 90, "tops_point_right": -90}


# --- tables -----------------------------------------------------------------------

def ensure_tables(conn) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS scan_docs (
            doc_id TEXT PRIMARY KEY, year TEXT, member TEXT, state TEXT, filed TEXT,
            pages INTEGER, rows INTEGER, bad_pages INTEGER, model TEXT,
            cost REAL, status TEXT, read_at TEXT);
        CREATE TABLE IF NOT EXISTS scan_pages (
            doc_id TEXT, page INTEGER, model TEXT, orientation TEXT, status TEXT,
            rows_json TEXT, problems TEXT, in_tokens INTEGER, out_tokens INTEGER,
            cost REAL, read_at TEXT, PRIMARY KEY (doc_id, page, model));
    """)


# --- finding the scans ---------------------------------------------------------------

def candidates(cfg=CONFIG, years=None) -> list[dict]:
    """House PTRs in the configured years whose cached text is empty: scanned paper.
    Only filings the collector has already cached are considered."""
    out = []
    for year in years or cfg.years:
        try:
            filings = collect.house_filings(cfg, year)
        except Exception:
            continue
        for f in filings:
            p = cfg.cache_dir / f"{f['doc_id']}.txt"
            if not p.exists():
                continue
            if len(re.sub(r"\s", "", p.read_text(errors="ignore"))) < TEXT_MIN:
                out.append({**f, "filed": f["filed"].isoformat()})
    return out


def _pdf(cfg, f: dict) -> Path:
    d = cfg.cache_dir / "scans"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{f['doc_id']}.pdf"
    if not p.exists():
        url = f"{cfg.house_disc_base}/ptr-pdfs/{f['year']}/{f['doc_id']}.pdf"
        r = requests.get(url, timeout=60, headers={"User-Agent": collect.user_agent(cfg)})
        r.raise_for_status()
        tmp = p.with_suffix(".part")
        tmp.write_bytes(r.content)
        tmp.rename(p)
    return p


def page_count(pdf: Path) -> int:
    out = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True).stdout
    m = re.search(r"^Pages:\s+(\d+)", out, re.M)
    return int(m.group(1)) if m else 0


def _image(pdf: Path, page: int, rotate: int) -> bytes:
    with tempfile.TemporaryDirectory() as t:
        base = Path(t) / "p"
        subprocess.run(["pdftoppm", "-f", str(page), "-l", str(page), "-singlefile",
                        "-r", "150", "-scale-to", str(PAGE_PX), "-png", str(pdf), str(base)],
                       check=True, capture_output=True)
        src = base.with_suffix(".png")
        if rotate % 360:
            subprocess.run(["convert", str(src), "-rotate", str(rotate), str(src)],
                           check=True, capture_output=True)
        return src.read_bytes()


# --- reading -------------------------------------------------------------------------

def _client():
    import anthropic                       # optional dependency, only needed here
    return anthropic.Anthropic()


def read_page(client, model: str, png: bytes) -> tuple[dict, int, int]:
    resp = client.messages.create(
        model=model, max_tokens=16000, system=SYSTEM,
        output_config={"effort": "low",
                       "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": base64.standard_b64encode(png).decode()}},
            {"type": "text", "text": "Transcribe this page."}]}])
    if resp.stop_reason == "refusal":
        raise RuntimeError("model declined the page")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("page output was cut off")
    text = next(b.text for b in resp.content if b.type == "text")
    return json.loads(text), resp.usage.input_tokens, resp.usage.output_tokens


def _date(s: str) -> dt.date | None:
    s = (s or "").strip()
    for fmt in ("%m/%d/%y", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def check_row(r: dict, filed: dt.date) -> list[str]:
    """Why this row cannot be believed; empty if it can."""
    bad = []
    kinds = [m for m in r["type_marks"] if m != "partial"]
    if len(kinds) != 1:
        bad.append(f"{len(kinds)} transaction types marked")
    if len(r["amount_marks"]) != 1:
        bad.append(f"{len(r['amount_marks'])} amount columns marked")
    d = _date(r["tx_date"])
    if not d:
        bad.append(f"transaction date {r['tx_date']!r} unreadable")
    elif d > filed or (filed - d).days > MAX_LOOKBACK_DAYS:
        bad.append(f"transaction date {d} implausible for a filing of {filed}")
    else:
        # The notified date sits in the same row; a misread year shows up as a gap
        # of about a year between the two, or a transaction after its own notice.
        n = _date(r["notified_date"])
        if n and (d > n or (n - d).days > MAX_NOTICE_DAYS):
            bad.append(f"transaction {d} vs notified {n}")
    if not r["asset_name"].strip():
        bad.append("no asset name")
    elif re.match(r"\s*example\b", r["asset_name"], re.I):
        bad.append("the form's printed example row")
    return bad


def to_trade(r: dict, f: dict, url: str) -> dict:
    amin, arange = AMOUNTS[r["amount_marks"][0]]
    kind = next(m for m in r["type_marks"] if m != "partial")
    tick = (r["ticker_printed"] or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z.\-]{0,6}", tick):
        tick = ""
    return {"chamber": "House", "member": f["member"], "state": f["state"],
            "owner": OWNERS[r["owner_code"]], "ticker": tick,
            "asset_name": re.sub(r"\s+", " ", r["asset_name"]).strip()[:160],
            "tx_type": TYPES[kind], "tx_date": _date(r["tx_date"]).isoformat(),
            "disclosed": f["filed"], "amount_min": amin, "amount_range": arange,
            "doc_id": f["doc_id"], "doc_url": url}


def read_doc(client, f: dict, model: str, retry: str | None, cfg=CONFIG,
             pages: list[int] | None = None, rotate: int = 0, log=print) -> dict:
    """Read every page (or `pages`) of one filing. Returns rows, per-page records, cost."""
    pdf = _pdf(cfg, f)
    n = page_count(pdf)
    filed = dt.date.fromisoformat(f["filed"])
    recs, rows = [], []
    for page in pages or range(1, n + 1):
        rec = None
        spent = {"in": 0, "out": 0, "cost": 0.0}      # every call for this page counts
        for m in [model] + ([retry] if retry and retry != model else []):
            for _ in range(2):                    # one re-turn if the page was not upright
                data, tin, tout = read_page(client, m, _image(pdf, page, rotate))
                pin, pout = PRICES.get(m, (0, 0))
                spent["in"] += tin
                spent["out"] += tout
                spent["cost"] += (tin * pin + tout * pout) / 1e6
                if data["orientation"] == "upright":
                    break
                rotate += ROTATE_FIX[data["orientation"]]
            problems = [] if data["orientation"] == "upright" else [f"still {data['orientation']}"]
            good = []
            # A name with no marks and no dates is an account heading ("LLM FAMILY
            # INVESTMENTS LP"), not a transaction: drop it rather than count it a failure.
            data["rows"] = [r for r in data["rows"]
                            if r["type_marks"] or r["amount_marks"] or r["tx_date"].strip()]
            for i, r in enumerate(data["rows"]):
                why = check_row(r, filed) if data["orientation"] == "upright" else ["not upright"]
                problems += [f"row {i + 1}: {p}" for p in why]
                if not why:
                    good.append(r)
            rec = {"page": page, "model": m, "orientation": data["orientation"],
                   "kind": data["page_kind"], "rows": data["rows"], "problems": problems,
                   "good": good, "rotate": rotate, **spent,
                   "status": "ok" if not problems else ("partial" if good else "bad")}
            if not problems:
                break
            log(f"    page {page}: {m} -> {len(problems)} problem(s); "
                + (f"retrying on {retry}" if m == model and retry and retry != model
                   else f"keeping {len(good)} of {len(data['rows'])} rows"))
        recs.append(rec)
        rows += [to_trade(r, f, f"{cfg.house_disc_base}/ptr-pdfs/{f['year']}/{f['doc_id']}.pdf")
                 for r in rec["good"]]
    return {"doc": f, "pages": n, "records": recs, "rows": rows,
            "cost": sum(r["cost"] for r in recs)}


def store(conn, result: dict) -> int:
    """Replace this document's scan-read trades and record how they were read."""
    f = result["doc"]
    ensure_tables(conn)
    ids = [i for (i,) in conn.execute(
        "SELECT id FROM congress_trades WHERE doc_id = ?", (f["doc_id"],))]
    for i in ids:
        conn.execute("DELETE FROM trade_returns WHERE trade_id = ?", (i,))
    conn.execute("DELETE FROM congress_trades WHERE doc_id = ?", (f["doc_id"],))
    rows = [{**r, "row_idx": k} for k, r in enumerate(result["rows"])]
    n = db.upsert_trades(conn, rows)
    now = db.utcnow()
    for r in result["records"]:
        conn.execute("""INSERT OR REPLACE INTO scan_pages VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                     (f["doc_id"], r["page"], r["model"], r["orientation"], r["status"],
                      json.dumps(r["rows"]), json.dumps(r["problems"]), r["in"], r["out"],
                      r["cost"], now))
    bad = sum(r["status"] != "ok" for r in result["records"])
    conn.execute("""INSERT OR REPLACE INTO scan_docs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (f["doc_id"], f["year"], f["member"], f["state"], f["filed"],
                  result["pages"], n, bad, ",".join(sorted({r["model"] for r in result["records"]})),
                  result["cost"], "done" if not bad else "partial", now))
    conn.commit()
    return n


def undo(conn) -> int:
    """Remove every scan-read trade. The scan logs stay, so a re-run can skip nothing."""
    ensure_tables(conn)
    docs = [d for (d,) in conn.execute("SELECT doc_id FROM scan_docs")]
    n = 0
    for d in docs:
        for (i,) in conn.execute("SELECT id FROM congress_trades WHERE doc_id = ?", (d,)).fetchall():
            conn.execute("DELETE FROM trade_returns WHERE trade_id = ?", (i,))
            n += 1
        conn.execute("DELETE FROM congress_trades WHERE doc_id = ?", (d,))
    conn.execute("DELETE FROM scan_docs")
    conn.commit()
    return n


def run(cfg=CONFIG, model: str = DEFAULT_MODEL, retry: str | None = RETRY_MODEL,
        limit_docs: int = 0, budget: float = 0.0, log=print) -> dict:
    """Read every scanned filing not yet read, newest first, until `limit_docs` or
    `budget` dollars is reached. Resumable: a document is stored when it finishes."""
    client = _client()
    with db.connect(cfg.db_path) as conn:
        ensure_tables(conn)
        done = {d for (d,) in conn.execute("SELECT doc_id FROM scan_docs")}
    todo = [f for f in candidates(cfg) if f["doc_id"] not in done]
    log(f"{len(todo)} scanned filing(s) to read with {model}"
        + (f", retrying hard pages on {retry}" if retry else ""))
    spent, stored, docs = 0.0, 0, 0
    for f in todo[:limit_docs or None]:
        if budget and spent >= budget:
            log(f"budget ${budget:.2f} reached")
            break
        t0 = time.monotonic()
        res = read_doc(client, f, model, retry, cfg, log=log)
        with db.connect(cfg.db_path) as conn:
            n = store(conn, res)
        spent += res["cost"]
        stored += n
        docs += 1
        bad = sum(r["status"] != "ok" for r in res["records"])
        log(f"  {f['doc_id']} {f['member']}: {res['pages']} pages, {n} trades, "
            f"{bad} page(s) skipped, ${res['cost']:.3f}, {time.monotonic() - t0:.0f}s")
    log(f"read {docs} filing(s): {stored} trades stored, ${spent:.2f} spent")
    return {"docs": docs, "trades": stored, "cost": spent}


def trial(cfg=CONFIG, model: str = DEFAULT_MODEL, retry: str | None = RETRY_MODEL,
          pages: int = 20, out: Path | None = None, log=print) -> dict:
    """Read a few pages from several different filers and store NOTHING: the answers
    and the page images go to `out` for a person to check against the scans."""
    out = out or cfg.cache_dir / "scans" / "trial"
    out.mkdir(parents=True, exist_ok=True)
    by_member: dict[str, list] = {}
    for f in candidates(cfg):
        by_member.setdefault(f["member"], []).append(f)
    # The members with the most scanned filings, newest filing each: the backlog's bulk.
    busiest = sorted(by_member.values(), key=lambda fs: -len(fs))[:max(1, pages // 5)]
    picks = [fs[0] for fs in busiest]
    client, results, left = _client(), [], pages
    for i, f in enumerate(picks):
        n = page_count(_pdf(cfg, f))
        take = list(range(1, min(n, left // (len(picks) - i)) + 1))
        if not take:
            continue
        res = read_doc(client, f, model, retry, cfg, pages=take, log=log)
        left -= len(take)
        for r in res["records"]:
            (out / f"{f['doc_id']}-p{r['page']}.png").write_bytes(
                _image(_pdf(cfg, f), r["page"], r["rotate"]))
        results.append({k: v for k, v in res.items() if k != "rows"} | {"n_rows": len(res["rows"])})
        log(f"  {f['doc_id']} {f['member']}: pages {take[0]}-{take[-1]}, {len(res['rows'])} rows "
            f"kept, ${res['cost']:.4f}")
    (out / "trial.json").write_text(json.dumps(results, indent=2, default=str))
    pages_read = sum(len(r["records"]) for r in results)
    retried = sum(1 for r in results for p in r["records"] if p["model"] != model)
    skipped = sum(len(p["rows"]) - len(p["good"]) for r in results for p in r["records"])
    cost = sum(r["cost"] for r in results)
    log(f"trial: {pages_read} pages, {retried} retried on {retry}, {skipped} row(s) skipped, "
        f"${cost:.4f}; answers and images in {out}")
    return {"pages": pages_read, "retried": retried, "skipped": skipped, "cost": cost, "out": str(out)}


def survey(cfg=CONFIG) -> dict:
    """How many scanned filings and pages are waiting, without calling a model."""
    fs = candidates(cfg)
    pages = 0
    for f in fs:
        pages += page_count(_pdf(cfg, f))
    with db.connect(cfg.db_path) as conn:
        ensure_tables(conn)
        done = conn.execute("SELECT COUNT(*), COALESCE(SUM(rows),0), COALESCE(SUM(cost),0) "
                            "FROM scan_docs").fetchone()
    by = {}
    for f in fs:
        by[f["member"]] = by.get(f["member"], 0) + 1
    est = {m: pages * (1800 * p[0] + 900 * p[1]) / 1e6 for m, p in PRICES.items()}
    return {"filings": len(fs), "pages": pages, "read": tuple(done),
            "members": sorted(by.items(), key=lambda kv: -kv[1]), "estimate": est}


def selftest(cfg=CONFIG):
    f = dt.date(2025, 2, 10)
    ok = {"owner_code": "DC", "asset_name": "METLIFE, INC. CMN", "ticker_printed": "",
          "type_marks": ["purchase"], "tx_date": "01/21/25", "notified_date": "02/04/25",
          "amount_marks": ["A"]}
    assert check_row(ok, f) == []
    assert check_row({**ok, "amount_marks": ["A", "B"]}, f)
    assert check_row({**ok, "type_marks": ["purchase", "sale"]}, f)
    assert check_row({**ok, "type_marks": ["sale", "partial"]}, f) == []
    assert check_row({**ok, "tx_date": "03/01/25"}, f), "after the filing"
    assert check_row({**ok, "tx_date": "01/21/19"}, f), "too old"
    assert check_row({**ok, "tx_date": "10/02/24", "notified_date": "11/02/25"},
                     dt.date(2025, 11, 5)), "a year before its own notice: misread year"
    assert check_row({**ok, "tx_date": "02/05/25", "notified_date": "02/04/25"}, f), "after notice"
    t = to_trade(ok, {"member": "Rohit Khanna", "state": "CA17", "doc_id": "8", "year": "2025",
                      "filed": "2025-02-10"}, "u")
    assert (t["owner"], t["tx_type"], t["tx_date"], t["amount_min"]) == \
        ("Dependent", "buy", "2025-01-21", 1001), t
    assert to_trade({**ok, "ticker_printed": "MET"}, {"member": "", "state": "", "doc_id": "8",
                    "year": "2025", "filed": "2025-02-10"}, "u")["ticker"] == "MET"
    print("selftest ok: row checks (marks, dates, name), trade mapping, printed-ticker rule")


if __name__ == "__main__":
    print(json.dumps(survey(), indent=2, default=str))
