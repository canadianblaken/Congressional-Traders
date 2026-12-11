"""What each traded company is: the lead paragraph of its English Wikipedia article.

The article is found through Wikidata, not by searching Wikipedia for the
ticker: a search for "SHOP" or "ALL" or "T" returns anything at all, while
Wikidata records the ticker symbol (P249) as a qualifier on a stock-exchange
listing (P414), so a symbol can be matched to the company that is actually
listed under it. Only US listings count, because the filings are US trades and
the same symbol on another exchange is frequently a different company.

No match means no description. A ticker whose US listings point at two
different articles is treated the same as no match: showing the wrong company
is worse than showing none, and the page falls back to the SEC's name and
industry for it.

Storage is `ticker_profiles`. A 'miss' is written only when Wikidata answered,
so a network failure or a rate limit is retried on the next run instead of
blanking the company for a month.

  python -m congress_trades profiles             # every ticker not yet looked up
  python -m congress_trades profiles --limit 50
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import requests

from . import db, legislators
from .config import CONFIG, Config, user_agent

log = logging.getLogger("congress_trades.profiles")

SPARQL_URL = "https://query.wikidata.org/sparql"
TIMEOUT = 60
BATCH = 150
QUICK_TIMEOUT = 8          # the portal's on-the-spot lookup: one try, this long
RECENT_FAIL = 600          # ...and a ticker that just failed is left alone this long
_failed: dict[str, float] = {}
MAX_EXTRACT = 600

# Wikidata items for the exchanges US filings trade on. OTC is here because most
# foreign ADRs members hold (ADDYY, NSRGY...) trade there; its symbols are US-only.
US_EXCHANGES = {
    "Q13677",     # New York Stock Exchange
    "Q82059",     # Nasdaq
    "Q846626",    # NYSE American
    "Q10593835",  # NYSE Arca
    "Q107188457", # Cboe BZX U.S. Equities Exchange
    "Q1930860",   # OTC Markets Group
}

# Words that say what kind of entity a company is rather than which one.
_GENERIC = {"inc", "corp", "corporation", "co", "company", "ltd", "limited", "plc",
            "sa", "nv", "ag", "se", "the", "and", "of", "llc", "lp", "class"}


class LookupFailed(Exception):
    """Wikidata did not answer. Nothing should be recorded for the tickers asked."""


def sparql_query(tickers: list[str]) -> str:
    """Current listings only. A listing with an end date (P582), on a company that
    was dissolved (P576), or ranked deprecated is history, and symbols get reused:
    GEM was Gemalto on Nasdaq before it was an emerging-markets ETF."""
    # json.dumps yields a double-quoted literal with \" and \\ escaped, which is
    # also a valid SPARQL string literal.
    values = " ".join(json.dumps(t) for t in tickers)
    return f"""SELECT ?sym ?ex ?article WHERE {{
  VALUES ?sym {{ {values} }}
  ?item p:P414 ?st .
  ?st pq:P249 ?sym ; ps:P414 ?ex ; wikibase:rank ?rank .
  FILTER(?rank != wikibase:DeprecatedRank)
  FILTER NOT EXISTS {{ ?st pq:P582 ?ended }}
  FILTER NOT EXISTS {{ ?item wdt:P576 ?dissolved }}
  ?article schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> .
}}"""


def _all_words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (s or "").lower().replace("&", " and ")))


def _words(s: str) -> set[str]:
    return _all_words(s) - _GENERIC


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _closest(titles: set[str], company: str) -> str | None:
    """The one title closest to the SEC's registrant name: most distinctive words
    shared first, then the whole name including "Inc."/"Corporation" (so "Broadcom
    Inc." prefers "Broadcom" over "Broadcom Corporation"). None when no title
    shares a distinctive word, or two still tie."""
    if not _words(company):
        return None
    ranked = sorted(((_jaccard(_words(t), _words(company)),
                      _jaccard(_all_words(t), _all_words(company)), t) for t in titles),
                    reverse=True)
    if ranked[0][0] == 0 or (len(ranked) > 1 and ranked[0][:2] == ranked[1][:2]):
        return None
    return ranked[0][2]


def pick_articles(bindings: list[dict],
                  names: dict[str, str] | None = None) -> dict[str, str]:
    """ticker -> English Wikipedia title, from US-listed matches only. When a
    ticker's US listings name several articles (a holding company and the
    subsidiary it owns, say), `names` -- the SEC's registrant name per ticker --
    picks the closest; without a clear winner the ticker is left out."""
    seen: dict[str, set[str]] = {}
    for b in bindings:
        try:
            sym = b["sym"]["value"]
            ex = b["ex"]["value"].rsplit("/", 1)[-1]
            url = b["article"]["value"]
        except (KeyError, TypeError):
            continue
        if ex not in US_EXCHANGES:
            continue
        title = unquote(url.rsplit("/wiki/", 1)[-1]).replace("_", " ")
        if title:
            seen.setdefault(sym, set()).add(title)
    out = {}
    for sym, titles in seen.items():
        pick = next(iter(titles)) if len(titles) == 1 else \
            _closest(titles, (names or {}).get(sym, ""))
        if pick:
            out[sym] = pick
    return out


def trim_extract(text: str, limit: int = MAX_EXTRACT) -> str:
    """At most `limit` characters, cut after the last whole sentence that fits."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    head = text[:limit]
    end = head.rfind(". ")
    if end == -1 and head.endswith("."):
        end = len(head) - 1
    return head[:end + 1] if end > 0 else head.rstrip() + "…"


def _wait_for(retry_after: str | None, attempt: int) -> float:
    """Seconds to back off: Retry-After when it is a number, else exponential,
    capped either way so a refresh never stalls for long on one batch."""
    try:
        secs = float(retry_after) if retry_after else 0.0
    except ValueError:            # an HTTP-date, or junk
        secs = 0.0
    return min(secs or 2 ** (attempt + 1), 30.0)


def _sparql(cfg: Config, tickers: list[str], attempts: int = 4,
            timeout: float = TIMEOUT, _last=[0.0]) -> list[dict]:
    """The query's result rows. Raises LookupFailed when Wikidata will not answer."""
    q = sparql_query(tickers)
    for attempt in range(attempts):
        gap = time.time() - _last[0]
        if gap < 1.0:
            time.sleep(1.0 - gap)
        try:
            r = requests.post(SPARQL_URL, data={"query": q, "format": "json"},
                              timeout=timeout,
                              headers={"User-Agent": user_agent(cfg),
                                       "Accept": "application/sparql-results+json"})
            _last[0] = time.time()
        except requests.RequestException as e:
            log.warning("wikidata: %s", e)
            if attempt + 1 < attempts:
                time.sleep(2 ** attempt)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            if attempt + 1 < attempts:
                time.sleep(_wait_for(r.headers.get("Retry-After"), attempt))
            continue
        if r.status_code != 200:
            raise LookupFailed(f"HTTP {r.status_code}")
        try:
            return r.json()["results"]["bindings"]
        except (ValueError, KeyError) as e:
            raise LookupFailed(f"unreadable answer: {e}") from e
    raise LookupFailed("still failing after retries")


def _profile_for(cfg: Config, title: str, quick: bool = False) -> dict | None:
    """The stored shape for a found article, or None if its summary did not load."""
    s = (legislators.wiki_summary(cfg, title, attempts=1, timeout=QUICK_TIMEOUT)
         if quick else legislators.wiki_summary(cfg, title))
    if not s or not s.get("extract"):
        return None
    return {"wiki_title": s.get("title") or title,
            "wiki_url": s.get("url") or
            "https://en.wikipedia.org/wiki/" + title.replace(" ", "_"),
            "extract": trim_extract(s["extract"]), "status": "ok"}


def fetch_one(cfg: Config, ticker: str, write: bool = True,
              quick: bool = False) -> dict | None:
    """Resolve one ticker now, for a stock page opened before `profiles` ran.
    Returns the stored shape (status 'ok' or 'miss'), or None on a failed lookup.

    `quick` is the portal's mode: one try with a short timeout, and a ticker that
    failed in the last RECENT_FAIL seconds is not tried again, so a Wikimedia
    outage costs a page a few seconds once rather than minutes on every visit."""
    if quick and time.time() - _failed.get(ticker, 0) < RECENT_FAIL:
        return None
    with db.connect(cfg.db_path) as conn:
        names = _sec_names(conn)
    try:
        title = pick_articles(
            _sparql(cfg, [ticker], attempts=1, timeout=QUICK_TIMEOUT) if quick
            else _sparql(cfg, [ticker]), names).get(ticker)
    except LookupFailed as e:
        log.warning("profile %s: %s", ticker, e)
        _failed[ticker] = time.time()
        return None
    rec = _profile_for(cfg, title, quick) if title else {"status": "miss"}
    if rec is None:
        _failed[ticker] = time.time()
        return None
    if write:
        with db.connect(cfg.db_path) as conn:
            db.upsert_profile(conn, ticker, rec)
    return rec


def _sec_names(conn) -> dict[str, str]:
    return {t: r.get("company") or "" for t, r in db.all_sectors(conn).items()}


def _todo(conn, retry_days: int, limit: int) -> list[str]:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retry_days)).isoformat()
    rows = conn.execute(
        """SELECT DISTINCT t.ticker FROM congress_trades t
             LEFT JOIN ticker_profiles p ON p.ticker = t.ticker
            WHERE t.ticker != ''
              AND (p.ticker IS NULL OR (p.status = 'miss' AND p.fetched_at < ?))
            ORDER BY t.ticker""", (cutoff,)).fetchall()
    out = [r[0] for r in rows]
    return out[:limit] if limit else out


def run(cfg: Config = CONFIG, limit: int = 0, quiet: bool = False,
        retry_days: int = 30) -> int:
    """Look up every traded ticker without a profile (and misses older than
    `retry_days`). Always returns 0: a description is a nicety, and a Wikidata
    outage must not stop a refresh from rendering."""
    say = (lambda m: None) if quiet else (lambda m: print(f"  {m}", flush=True))
    with db.connect(cfg.db_path) as conn:
        todo = _todo(conn, retry_days, limit)
        names = _sec_names(conn)
    if not todo:
        if not quiet:
            print("every traded ticker already has a profile (or a recent miss)")
        return 0
    found = missed = failed = 0
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        try:
            picks = pick_articles(_sparql(cfg, batch), names)
        except LookupFailed as e:
            log.warning("profiles: wikidata batch failed (%s); retrying next run", e)
            failed += len(batch)
            continue
        for j, t in enumerate(batch):
            title = picks.get(t)
            rec = _profile_for(cfg, title) if title else {"status": "miss"}
            if rec is None:
                failed += 1
            else:
                with db.connect(cfg.db_path) as conn:
                    db.upsert_profile(conn, t, rec)
                found += rec["status"] == "ok"
                missed += rec["status"] == "miss"
            if (i + j + 1) % 100 == 0:
                say(f"{i + j + 1}/{len(todo)} tickers")
    if not quiet:
        print(f"profiles: {found} described, {missed} with no Wikipedia match, "
              f"{failed} to retry next run")
    return 0
