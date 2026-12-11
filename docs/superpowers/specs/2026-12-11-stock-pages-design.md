# Stock pages, clickable tickers, and the Congressional Traders name

Approved 2026-12-11.

## Intent

A ticker anywhere in the app should answer two questions in one click: what is
this company, and what has Congress done in it. Today tickers open a side panel
in some places (Explore, Watchlist, charts) and nowhere else, the panel shows
only the 12 most recent trades, and there is no description of the company
beyond the filing's asset name and an SEC industry.

Separately, the repo was renamed to Congressional-Traders; every name a person
sees should match.

## Goals

- A stock page at `#/stock/<TICKER>` in the portal (Back and bookmarks work),
  with the same view inside the one-file `out/congress.html`.
- Page content, top to bottom:
  - ticker, company name, watch button
  - sector and SEC industry
  - Wikipedia lead paragraph, linked to the article; when none is found, the
    SEC name and industry stand alone
  - headline stats as in today's panel: disclosures, buys/sells, members,
    net flow, dollar volume, median alpha vs index, first/latest seen
  - price chart and disclosures-per-month chart (moved from the panel)
  - who traded it: every member, not the top 15
  - all trades, sortable: disclosed, traded, member, buy/sell, amount range,
    owner, filing lag, 90-day alpha, link to the filing
- Every ticker in the app links to that page: Explore table, Watchlist, chart
  clicks, member panel, report tables rendered in the portal, the one-file page.
- The ticker side panel is removed; the page replaces it.
- Visible name becomes "Congressional Traders" everywhere a person sees it:
  page titles, headers, RSS title, README, LICENSE, CLI prog/help text,
  User-Agent, MCP serverInfo, links to the GitHub repo (new URL).

## Non-goals

- Renaming internals: the `congress_trades` package, `python -m congress_trades`,
  `CONGRESS_*` settings, `data/congress.db`, example scripts' paths.
- News, live quotes, model-written descriptions.

## Approaches considered

- A. Fetch the description when a stock is first opened, cache it. No up-front
  work, but the one-file page (no server) could never show descriptions.
- B. A `profiles` step in the refresh fetching every traded ticker once (new
  ones after that), stored in the database; both the portal and the one-file
  page read it. **Chosen**, plus an on-demand fetch in the portal for a ticker
  opened before the step has covered it.

## Description source

Wikidata: find the item whose ticker symbol (P249) equals the ticker, prefer
statements qualified by a US exchange (NYSE/Nasdaq), take its English Wikipedia
sitelink, then the REST summary endpoint's `extract`. Store ticker, title, url,
extract, fetched date, and a "not found" marker so misses are not retried every
run (retry after some interval — builder's call). Requests carry the app's
existing User-Agent, which includes the configured contact. No match → no
description, never a guess.

## Left to the builder

Table name and schema details, retry interval for misses, how sorting is
implemented, how descriptions are embedded in the one-file page (size budget),
where `profiles` sits in `all`, and test coverage in the existing style
(`tests/` scripts plus module selftests).
