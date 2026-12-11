# Stock Pages, Clickable Tickers and the Congressional Traders Name — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every ticker opens a stock page (Wikipedia description + every congressional trade in it), in the portal and the one-file page; every visible "Congress Trades" becomes "Congressional Traders".

**Architecture:** A new `profiles` step resolves tickers to English Wikipedia articles through Wikidata (batched SPARQL) and stores the lead extract in a `ticker_profiles` table. `/api/ticker` grows to return the profile and the complete trade list; the portal gets a hash route `#/stock/<T>` that replaces the ticker side panel; `publish` embeds the profiles so `page.js` can show the same view offline.

**Tech Stack:** Python 3.10+, `requests`, sqlite3, vanilla JS + Chart.js (existing), plain-assert test scripts under `tests/` run by `./run.sh test`.

**Spec:** `docs/superpowers/specs/2026-12-11-stock-pages-design.md`

## Global Constraints

- Visible name is exactly **Congressional Traders**; program/UA token is `congressional-traders`.
- Do NOT rename: the `congress_trades` package, `python -m congress_trades`, `CONGRESS_*` env vars, `data/congress.db`, cache paths, the localStorage keys `congress-trades-theme` / `congress-trades-noob` (renaming them resets users' saved settings), file paths in `examples/`.
- GitHub links point at `https://github.com/canadianblaken/Congressional-Traders`.
- No new dependencies. All HTTP goes through `requests` with `config.user_agent(cfg)`.
- Every string from Wikipedia/Wikidata is HTML-escaped before it reaches the page (`esc()` in JS, `html.escape` in Python).
- No match means no description — never guess. Fallback text is the SEC `company` and `sic_desc` from `ticker_sectors`.
- Tests: plain-assert scripts in `tests/test_*.py`, no network; they must pass under `./run.sh test`.

## Review Focus

- Dotted/dashed tickers (`BRK.B`, `BF-B`) in `#/stock/BRK.B`, in `/api/ticker?symbol=`, and in the SPARQL VALUES list — must round-trip unchanged. Test in Task 1 and Task 2.
- Unknown or never-traded ticker (`#/stock/ZZZZ`) — page says "No disclosures name this ticker." with no JS error. Test in Task 2 (API returns `agg.n == 0` and `profile` null).
- Ticker listed on several exchanges in Wikidata (e.g. a foreign company with the same symbol) — prefer NYSE/Nasdaq/NYSE American/NYSE Arca statements; if only non-US matches exist, store a miss. Test in Task 1.
- Wikimedia 429 / network failure mid-run — the step logs and continues, `all` still renders, transient failures are NOT stored as misses. Test in Task 1.
- Read-only portal (`--read-only`) opening an uncached stock — no on-demand fetch, no write; page shows the SEC fallback. Test in Task 2.

---

### Task 1: `profiles` step — Wikidata → Wikipedia lead, stored per ticker

**Files:**
- Create: `congress_trades/profiles.py`
- Modify: `congress_trades/db.py` (new table in the schema string; helpers)
- Modify: `congress_trades/__main__.py` (subcommand `profiles`; add to `all` after `pipeline.tag_sectors`)
- Modify: `run.sh` header comment (list `./run.sh profiles`)
- Test: `tests/test_profiles.py`

**Interfaces:**
- Produces (db.py):
  - table `ticker_profiles(ticker TEXT PRIMARY KEY, wiki_title TEXT, wiki_url TEXT, extract TEXT, status TEXT NOT NULL, fetched_at TEXT)`; `status` is `'ok'` or `'miss'`.
  - `upsert_profile(conn, ticker: str, rec: dict) -> None` — rec keys `wiki_title, wiki_url, extract, status`; sets `fetched_at = utcnow()`.
  - `all_profiles(conn) -> dict[str, dict]` — only `status='ok'` rows, keyed by ticker.
  - `profile(conn, ticker: str) -> dict | None` — the row (any status) or None.
- Produces (profiles.py):
  - `US_EXCHANGES: set[str]` — Wikidata QIDs for NYSE `Q13677`, Nasdaq `Q82059`, NYSE American `Q846626`, NYSE Arca `Q1384808`.
  - `sparql_query(tickers: list[str]) -> str` — one query with `VALUES ?sym { "AAPL" ... }` over `?item p:P414 ?st . ?st pq:P249 ?sym ; ps:P414 ?ex .` plus the `en.wikipedia.org` sitelink.
  - `pick_articles(bindings: list[dict]) -> dict[str, str]` — ticker → enwiki title; keep only US-exchange rows; when a ticker maps to more than one distinct article among US rows, it is ambiguous → omitted.
  - `fetch_one(cfg, ticker: str, write: bool = True) -> dict | None` — resolve one ticker now (used by the portal); returns the stored-shape dict or None on transient failure.
  - `run(cfg=CONFIG, limit: int = 0, quiet: bool = False, retry_days: int = 30) -> int` — returns 0 even when some lookups fail.
- Consumes: `legislators.wiki_summary(cfg, title)` for the extract (it already rate-limits, retries 429s and caches on disk); `config.user_agent(cfg)`.

- [ ] **Step 1: Write the failing test** `tests/test_profiles.py` (no network):

```python
from congress_trades import profiles, db
b = lambda sym, ex, art: {"sym": {"value": sym},
    "ex": {"value": f"http://www.wikidata.org/entity/{ex}"},
    "article": {"value": f"https://en.wikipedia.org/wiki/{art}"}}
got = profiles.pick_articles([
    b("AAPL", "Q82059", "Apple_Inc."),
    b("BRK.B", "Q13677", "Berkshire_Hathaway"),
    b("SHOP", "Q13677", "Shopify"), b("SHOP", "Q1046645", "Shopify"),   # TSX too: still Shopify
    b("XYZ", "Q1046645", "Some_Foreign_Co"),                           # non-US only -> omitted
    b("DUP", "Q13677", "Company_A"), b("DUP", "Q82059", "Company_B"),  # ambiguous -> omitted
])
assert got == {"AAPL": "Apple Inc.", "BRK.B": "Berkshire Hathaway", "SHOP": "Shopify"}, got
q = profiles.sparql_query(["AAPL", "BRK.B"])
assert '"BRK.B"' in q and "P249" in q and "en.wikipedia.org" in q
# storage round trip on a temp db; misses are excluded from all_profiles
# (use db.connect(tmp_path)); upsert AAPL ok + XYZ miss
#   -> all_profiles == {"AAPL": {...}} and profile(conn,"XYZ")["status"] == "miss"
# transient failure: monkeypatch legislators.wiki_summary to return {} ->
#   run() returns 0 and stores NO row for that ticker
print("ok: wikidata article picking, query shape, profile storage, transient failures not cached")
```

- [ ] **Step 2: Run it to see it fail** — `python3 tests/test_profiles.py` → `ModuleNotFoundError: congress_trades.profiles`.
- [ ] **Step 3: Implement** the table, db helpers and `profiles.py`. `run()` picks tickers from `congress_trades` (distinct, non-empty) that have no `ticker_profiles` row, or a `miss` older than `retry_days`; queries Wikidata in batches of 150 (`https://query.wikidata.org/sparql`, `format=json`, one request per batch, ≥1 s apart, 429 → back off and retry like `wiki_summary`); stores `miss` only when Wikidata answered and the ticker had no US match; for matches calls `wiki_summary` and stores `ok` with the extract (or nothing, if the summary failed). Extract capped at 600 chars at a sentence boundary. Progress line every 100 tickers unless `quiet`, matching the `prices` style.
- [ ] **Step 4: Run it** — `python3 tests/test_profiles.py` → `ok: ...`.
- [ ] **Step 5: Real run** — `./run.sh profiles` → completes; then `sqlite3 data/congress.db "select status,count(*) from ticker_profiles group by 1"` shows a majority `ok`; `select extract from ticker_profiles where ticker='AAPL'` starts "Apple Inc. is".
- [ ] **Step 6: Commit** — `feat: profiles step - company descriptions from Wikipedia via Wikidata`.

### Task 2: `/api/ticker` returns the profile and every trade

**Files:**
- Modify: `congress_trades/portal/api.py:254-338` (`api_ticker`)
- Modify: `congress_trades/portal/server.py:236` (pass read-only flag)
- Test: `tests/test_portal.py` (append assertions)

**Interfaces:**
- Consumes: `db.profile(conn, t)`, `profiles.fetch_one(cfg, t)`.
- Produces: `api_ticker(sym: str, q: dict, allow_fetch: bool = True) -> dict` with existing keys plus:
  - `company`, `sic_desc` (from `ticker_sectors`, `""` when absent)
  - `profile`: `{"title","url","extract"}` or `None`
  - `members`: all members (drop `LIMIT 15`)
  - `trades`: every trade, newest disclosure first, each `{id, member, full_name, party, chamber, tx_type, tx_date, disclosed, amount_min, amount_range, owner, doc_url, lag_days, alpha}`; `lag_days` = disclosed − tx_date in days or null.
  - `recent` is removed (its only reader is the panel removed in Task 3).
- On-demand: when no profile row exists and `allow_fetch` is true, call `profiles.fetch_one` with the portal's write connection; the server passes `allow_fetch=not MODE["read_only"]`.

- [ ] **Step 1: Failing test** in `tests/test_portal.py`, using the in-process server already set up there:

```python
d = json.loads(get("/api/ticker?symbol=" + top_ticker)[2])   # top_ticker: most-traded from /api/facets
assert {"company", "sic_desc", "profile", "trades"} <= set(d), d.keys()
assert len(d["trades"]) == d["agg"]["n"], "every trade, not a page of them"
t = d["trades"][0]
assert {"tx_date", "disclosed", "amount_range", "owner", "doc_url", "lag_days", "alpha"} <= set(t)
z = json.loads(get("/api/ticker?symbol=ZZZZ9")[2])
assert z["agg"]["n"] == 0 and not z.get("profile")
assert json.loads(get("/api/ticker?symbol=BRK.B")[2]).get("error") is None
# read-only: api_ticker("ZZZZ9", {}, allow_fetch=False) performs no HTTP
#   (monkeypatch profiles.fetch_one to raise) and returns normally
```

- [ ] **Step 2: Run** `python3 tests/test_portal.py` → fails on missing keys.
- [ ] **Step 3: Implement** the changes above.
- [ ] **Step 4: Run** `python3 tests/test_portal.py` → `ok`.
- [ ] **Step 5: Commit** — `feat: ticker API returns profile and full trade list`.

### Task 3: Portal stock page, links everywhere, side panel removed

**Files:**
- Modify: `congress_trades/web/portal.js` (router ~line 47; Explore table ~227/244; member panel chart ~389; Trends chart ~618 and table ~637; watchlist ~764/796; `tickerPanel` 662-732 → `stockPage`; `report`/`run` ~804-840)
- Modify: `congress_trades/web/portal.css` (stock page layout: description block, sortable table header)
- Modify: `congress_trades/portal/guide.py` (add a `stock` guide entry: what/why/use/careful — `test_portal.py` requires all four parts for every tab)
- Modify: `congress_trades/portal/pages.py` TABS only if the guide check keys off TABS
- Test: `tests/test_portal.py` (guide entry present); manual browser check

**Interfaces:**
- Consumes: `/api/ticker` from Task 2.
- Produces (JS): `tkLink(t: string) -> string` returning `<a class="mlink tk" href="#/stock/${encodeURIComponent(t)}" title="${esc(NAMES[t]||'')}">${esc(t)}</a>`; `openStock(t)` sets `location.hash='#/stock/'+encodeURIComponent(t)`; `stockPage(sym)` renders into `app`.

- [ ] **Step 1: Route** — in `route()`, `if(cur.startsWith('stock/')) return stockPage(decodeURIComponent(cur.slice(6)).toUpperCase());`.
- [ ] **Step 2: `stockPage`** — replaces `tickerPanel`, reusing its stats block, `drawPrice(d)`, the per-month chart and `watchButton`, laid out per the spec: header (ticker · company · watch), sector · SEC industry, description paragraph + "Wikipedia ↗" link (or the SEC fallback line when `profile` is null), stats, charts, "Who traded it" (all members, names clickable to `member()`), "All trades" table with columns disclosed | traded | member | buy/sell | amount | owner | lag | alpha | filing ↗, sortable by clicking a header (client-side, default disclosed desc; amount sorts by `amount_min`). Keep "show only this stock" (goes to Explore filtered). Unknown ticker → "No disclosures name this ticker."
- [ ] **Step 3: Links** — replace every `tickerPanel(x)` call and every `data-t` ticker cell with `tkLink`/`openStock`; delete `tickerPanel`. `grep -n tickerPanel congress_trades/web/portal.js` returns nothing.
- [ ] **Step 4: Report tables** — after a report's HTML is inserted in `run()`, walk `#out td`: a cell whose trimmed text is exactly a key of `NAMES` becomes `tkLink(text)`. No server change.
- [ ] **Step 5: Guide entry + test** — add `stock` to `GUIDES`; run `python3 tests/test_portal.py` → `ok`.
- [ ] **Step 6: Browser check** — restart the portal (`./run.sh portal stop; ./run.sh portal &`), open `#/stock/AAPL`, `#/stock/BRK.B`, `#/stock/ZZZZ`; click a ticker in Explore, Watchlist, a Trends bar, a member chart bar and the scorecard/report table; Back returns to where you were; console shows no errors.
- [ ] **Step 7: Commit** — `feat: stock pages in the portal; every ticker links to one`.

### Task 4: One-file page — embedded profiles and the same stock view

**Files:**
- Modify: `congress_trades/publish.py:35-100` (`build_payload`)
- Modify: `congress_trades/web/page.js` (`tk` at line 13; new stock view; hash handling)
- Modify: `congress_trades/web/page.css`, `congress_trades/web/page.html` (container for the view)
- Test: `tests/test_profiles.py` (payload check)

**Interfaces:**
- Consumes: `db.all_profiles(conn)`.
- Produces: payload key `profiles: {ticker: [title, url, extract]}` (only tickers present in `rows`); `page.js` `tk(t)` returns `<a href="#stock/T">`; hash `#stock/T` shows the stock view built from embedded `DATA.rows` (columns available there: disclosed date, member, type, amount range, owner, asset, filing URL) plus `profiles[T]` or the `companyOf(T)`/`sectorOf(T)` fallback; clearing the hash returns to the main page.

- [ ] **Step 1: Failing test** — in `tests/test_profiles.py`, on a temp db with one trade in AAPL and an `ok` profile, `publish.build_payload(conn)["profiles"]["AAPL"][2].startswith(<the extract>)`, and a profile for a ticker with no trades is absent.
- [ ] **Step 2: Run** → KeyError `profiles`.
- [ ] **Step 3: Implement** payload + view.
- [ ] **Step 4: Run** test → ok; `./run.sh publish`; page size grows by under 1 MB (`ls -l out/congress.html`); open `out/congress.html` in the browser, click a ticker in the trades list and the movers table, check description, trades and Back.
- [ ] **Step 5: Commit** — `feat: stock view in the one-file page`.

### Task 5: Rename every visible name to Congressional Traders

**Files (visible strings only):**
- `congress_trades/web/portal.html` (title, brand, RSS link title), `congress_trades/web/page.html` (title, brand), `congress_trades/web/portal.js:772` copy is fine as prose ("if Congress trades it" — a verb, keep)
- `congress_trades/portal/pages.py:185`, `congress_trades/portal/server.py:267`
- `congress_trades/alerts.py:269-270` (feed title "Congressional Traders: alerts"; link → new repo URL)
- `congress_trades/config.py:118` UA → `congressional-traders/0.1 ({who})`
- `congress_trades/mcp_server.py:220` serverInfo name → `congressional-traders`
- `congress_trades/__main__.py:69` prog → `congressional-traders`; all help/error strings across modules that say `congress-trades <cmd>` → `congressional-traders <cmd>` (`git grep -n "congress-trades "` lists them)
- `congress_trades/__init__.py:1`, `congress_trades/web/page.js:455`, `.gitignore:1` comment, `LICENSE:3`, `examples/nightly-refresh.sh:22` mail subject
- `README.md`: title, prose name, clone URLs (`git clone https://github.com/canadianblaken/Congressional-Traders.git` then `cd Congressional-Traders`), and new sections: the `profiles` step in the step table, "Stock pages" under Use.
- Test: `tests/test_config_and_sectors.py:17` expected UA

- [ ] **Step 1: Update the test** — expected UA `"congressional-traders/0.1 (someone@example.com)"`; run → FAIL.
- [ ] **Step 2: Make the edits** above.
- [ ] **Step 3: Check** — `git grep -n -i "congress trades\|congress-trades"` returns only: the localStorage keys, `python -m congress_trades`/package paths, `CONGRESS_*`, and prose where "Congress trades" is a sentence (verb). `python3 tests/test_config_and_sectors.py` → ok.
- [ ] **Step 4: Commit** — `chore: Congressional Traders everywhere a person sees the name`.

### Task 6: Whole-branch verification

- [ ] **Step 1:** `./run.sh test` — the 20 previously passing checks still pass, plus `test_profiles.py`; the 10 data-dependent selftests behave as before (compare against the pre-change run).
- [ ] **Step 2:** `./run.sh` (full refresh incl. `profiles`) exits 0 and writes `out/congress.html`.
- [ ] **Step 3:** Restart the portal and repeat Task 3 Step 6 and Task 4 Step 4 browser checks on the refreshed data.
