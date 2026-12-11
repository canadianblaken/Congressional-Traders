#!/usr/bin/env python3
"""Company profiles: which Wikipedia article a ticker resolves to, and what gets
stored. No network: Wikidata and Wikipedia are replaced with fixtures.

  python3 tests/test_profiles.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from congress_trades import db, legislators, profiles  # noqa: E402
from congress_trades.config import Config  # noqa: E402

_REAL_SPARQL = profiles._sparql   # later sections replace it with fixtures


def b(sym, ex, art):
    return {"sym": {"value": sym},
            "ex": {"value": f"http://www.wikidata.org/entity/{ex}"},
            "article": {"value": f"https://en.wikipedia.org/wiki/{art}"}}


# --- which article a ticker means -------------------------------------------
got = profiles.pick_articles([
    b("AAPL", "Q82059", "Apple_Inc."),
    b("BRK.B", "Q13677", "Berkshire_Hathaway"),
    b("SHOP", "Q13677", "Shopify"), b("SHOP", "Q1046645", "Shopify"),   # TSX too: still Shopify
    b("XYZ", "Q1046645", "Some_Foreign_Co"),                           # non-US only -> omitted
    b("DUP", "Q13677", "Company_A"), b("DUP", "Q82059", "Company_B"),  # ambiguous -> omitted
    b("PCT", "Q13677", "AT%26T"),                                      # percent-encoded title
])
assert got == {"AAPL": "Apple Inc.", "BRK.B": "Berkshire Hathaway", "SHOP": "Shopify",
               "PCT": "AT&T"}, got

# Real Wikidata: AAL is tagged on both the holding company and the airline it
# owns. The SEC's name for the registrant settles which one is listed.
aal = [b("AAL", "Q82059", "American_Airlines_Group"), b("AAL", "Q82059", "American_Airlines"),
       b("AAL", "Q59551", "AviaAM")]
assert profiles.pick_articles(aal, {"AAL": "American Airlines Group Inc."}) == \
    {"AAL": "American Airlines Group"}
assert profiles.pick_articles(aal) == {}, "no SEC name: still ambiguous, still omitted"
assert profiles.pick_articles(aal, {"AAL": "Totally Unrelated Corp"}) == {}, \
    "a name that matches neither article does not pick one"
# Real Wikidata: AVGO is on both Broadcom (today's company) and Broadcom
# Corporation (the one it bought), neither marked ended. Their distinctive words
# tie; the full SEC name "Broadcom Inc." is still closer to plain "Broadcom".
assert profiles.pick_articles([b("AVGO", "Q82059", "Broadcom_Corporation"),
                               b("AVGO", "Q82059", "Broadcom")],
                              {"AVGO": "Broadcom Inc."}) == {"AVGO": "Broadcom"}
# NYSE Arca and OTC (where most foreign ADRs trade) are US listings too.
assert profiles.pick_articles([b("ADDYY", "Q1930860", "Adidas"),
                               b("SPY", "Q10593835", "SPDR_S%26P_500_Trust_ETF")]) == \
    {"ADDYY": "Adidas", "SPY": "SPDR S&P 500 Trust ETF"}

q = profiles.sparql_query(["AAPL", "BRK.B"])
assert '"AAPL"' in q and '"BRK.B"' in q and "P249" in q and "en.wikipedia.org" in q, q
assert profiles.sparql_query(['A"B']).count('"A"B"') == 0, "quotes in a symbol are escaped"

# --- extract trimming: at most 600 chars, cut at a sentence end -------------
long = "First sentence here. " * 60
cut = profiles.trim_extract(long)
assert len(cut) <= 600 and cut.endswith("."), cut[-40:]
assert profiles.trim_extract("Short.") == "Short."

# --- storage, and what run() does with hits, misses and failures ------------
with tempfile.TemporaryDirectory() as tmp:
    cfg = Config(contact="test@example.com", db_path=Path(tmp) / "t.db",
                 cache_dir=Path(tmp) / "cache")
    with db.connect(cfg.db_path) as conn:
        db.upsert_trades(conn, [
            {"chamber": "House", "member": "A Member", "ticker": t, "asset_name": t,
             "tx_type": "buy", "tx_date": "2026-01-02", "disclosed": "2026-01-20",
             "amount_min": 1001, "amount_range": "$1,001 - $15,000",
             "owner": "Self", "doc_id": t, "doc_url": f"https://example.com/{t}"}
            for t in ("AAPL", "XYZ", "FLAKY", "AAL")])
        db.upsert_sector(conn, {"ticker": "AAL", "company": "American Airlines Group Inc."})

    # Wikidata answers: AAPL is Apple, FLAKY is a real article whose summary
    # fetch fails, XYZ has no US listing.
    profiles._sparql = lambda cfg, tickers: [
        b("AAPL", "Q82059", "Apple_Inc."), b("FLAKY", "Q13677", "Flaky_Corp"),
        b("XYZ", "Q1046645", "Some_Foreign_Co"),
        b("AAL", "Q82059", "American_Airlines_Group"), b("AAL", "Q82059", "American_Airlines")]
    legislators.wiki_summary = lambda cfg, title, max_age=None: (
        {"title": title, "extract": f"{title} is an American company.",
         "url": "https://en.wikipedia.org/wiki/" + title.replace(" ", "_")}
        if title in ("Apple Inc.", "American Airlines Group") else {})
    assert profiles.run(cfg, quiet=True) == 0

    with db.connect(cfg.db_path) as conn:
        ok = db.all_profiles(conn)
        assert set(ok) == {"AAPL", "AAL"}, ok
        assert ok["AAL"]["wiki_title"] == "American Airlines Group", "SEC name breaks the tie"
        assert ok["AAPL"]["extract"].startswith("Apple Inc. is"), ok["AAPL"]
        assert ok["AAPL"]["wiki_url"] == "https://en.wikipedia.org/wiki/Apple_Inc."
        assert db.profile(conn, "XYZ")["status"] == "miss"
        assert db.profile(conn, "FLAKY") is None, "a failed fetch is not a miss"

    # Wikidata down: nothing stored, still exits 0 so `all` goes on to render.
    def down(cfg, tickers):
        raise profiles.LookupFailed("503")
    profiles._sparql = down
    with db.connect(cfg.db_path) as conn:
        conn.execute("DELETE FROM ticker_profiles")
    assert profiles.run(cfg, quiet=True) == 0
    with db.connect(cfg.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ticker_profiles").fetchone()[0] == 0

# --- review fixes ------------------------------------------------------------
import sqlite3  # noqa: E402
import time as _time  # noqa: E402

# A database made before ticker_profiles existed, opened read-only the way the
# portal opens it: no table, and no error -- just no profile.
with tempfile.TemporaryDirectory() as tmp:
    old = Path(tmp) / "old.db"
    sqlite3.connect(old).execute("CREATE TABLE congress_trades (ticker TEXT)").connection.commit()
    ro = sqlite3.connect(f"file:{old}?mode=ro", uri=True)
    ro.row_factory = sqlite3.Row
    assert db.profile(ro, "AAPL") is None

# Listings that ended, of companies that were dissolved, or marked deprecated are
# history: GEM was Gemalto's Nasdaq symbol before it was an emerging-markets ETF.
q = profiles.sparql_query(["GEM"])
assert "P576" in q and "P582" in q and "DeprecatedRank" in q, q

# A Retry-After given as an HTTP date must not crash a refresh.
class _R:
    def __init__(self, code, headers=None, body=None):
        self.status_code, self.headers, self._b = code, headers or {}, body
    def json(self):
        return self._b
_answers = [_R(429, {"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}),
            _R(200, body={"results": {"bindings": [b("AAPL", "Q82059", "Apple_Inc.")]}})]
_real_post, _real_sleep = profiles.requests.post, profiles.time.sleep
profiles.requests.post = lambda *a, **k: _answers.pop(0)
profiles.time.sleep = lambda s: None
try:
    _cfg = Config(contact="t@example.com")
    assert len(_REAL_SPARQL(_cfg, ["AAPL"])) == 1
finally:
    profiles.requests.post, profiles.time.sleep = _real_post, _real_sleep

# The portal's on-the-spot lookup is quick (one try, short timeout) and does not
# retry a ticker that just failed, so a Wikimedia outage cannot hang every visit.
seen = []
def _down(cfg, tickers, **kw):
    seen.append(kw)
    raise profiles.LookupFailed("down")
profiles._sparql = _down
with tempfile.TemporaryDirectory() as tmp:
    _cfg = Config(contact="t@example.com", db_path=Path(tmp) / "q.db")
    assert profiles.fetch_one(_cfg, "QQQQ", quick=True) is None
    assert seen and seen[0].get("attempts") == 1 and seen[0].get("timeout", 99) <= 10, seen
    assert profiles.fetch_one(_cfg, "QQQQ", quick=True) is None
    assert len(seen) == 1, "a recent failure is not retried on the next visit"

# --- the one-file page carries profiles for traded tickers only ---------------
from congress_trades import publish  # noqa: E402
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "p.db"
    with db.connect(path) as conn:
        db.upsert_trades(conn, [{"chamber": "House", "member": "A Member", "ticker": "AAPL",
                                 "asset_name": "Apple", "tx_type": "buy",
                                 "tx_date": "2026-01-02", "disclosed": "2026-01-20",
                                 "amount_min": 1001, "amount_range": "$1,001 - $15,000",
                                 "owner": "Self", "doc_id": "d1", "doc_url": "u"}])
        for t in ("AAPL", "NOTRADED"):
            db.upsert_profile(conn, t, {"wiki_title": t, "wiki_url": "https://x/" + t,
                                        "extract": f"{t} is a company.", "status": "ok"})
        pay = publish.build_payload(conn)
    assert pay["profiles"]["AAPL"] == ["AAPL", "https://x/AAPL", "AAPL is a company."], pay["profiles"]
    assert "NOTRADED" not in pay["profiles"]

print("ok: wikidata article picking, query shape, extract trim, profile storage, "
      "transient failures not cached")
