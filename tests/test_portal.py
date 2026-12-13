"""Smoke test for the portal: every route answers, and the guards refuse.

Runs the real Handler in-process on a spare port, so it never touches a running
portal or its pid file. Read-only: it skips anything that starts a job, stops
the server, or calls a model (/api/llm is a live round trip).
"""
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from congress_trades.config import CONFIG  # noqa: E402
from congress_trades.portal import server  # noqa: E402

# Every front-end file must be in git, not just on this disk: a *.html ignore rule
# once kept web/portal.html and web/page.html out of the repo, and a fresh clone
# could start neither the portal nor publish while every local check passed.
import subprocess  # noqa: E402
_root = Path(__file__).resolve().parent.parent
_tracked = subprocess.run(["git", "ls-files", "congress_trades/web"], cwd=_root,
                          capture_output=True, text=True)
if _tracked.returncode == 0:
    missing = sorted(f"congress_trades/web/{f.name}" for f in (_root / "congress_trades/web").iterdir()
                     if f"congress_trades/web/{f.name}" not in _tracked.stdout.split())
    assert not missing, f"front-end files not in git (check .gitignore): {missing}"

if not CONFIG.db_path.exists():
    print("skip: no database yet")
    sys.exit(0)

# Read-only means read-only: a stock page for a ticker with no profile yet would
# otherwise look it up on Wikidata and write the answer into the real database.
from congress_trades import profiles  # noqa: E402
_real_fetch_one = profiles.fetch_one
profiles.fetch_one = lambda cfg, t, write=True, quick=False: None

# Noob mode: every report and tab has a complete plain-language guide.
from congress_trades.portal.guide import GUIDES  # noqa: E402
from congress_trades.portal.jobs import REPORTS as _R  # noqa: E402
from congress_trades.portal.pages import TABS as _T  # noqa: E402
_need = {f"r/{k}" for k in _R} | set(_T) | {"stock"}   # stock: the #/stock/<T> page
assert _need <= set(GUIDES), f"no noob guide for {sorted(_need - set(GUIDES))}"
assert all(set(GUIDES[k]) == {"what", "why", "use", "careful"} and all(GUIDES[k].values())
           for k in _need), "a guide is missing a part"

httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{httpd.server_address[1]}"


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=120) as r:
        return r.status, r.headers.get("Content-Type", ""), r.read()


def post(path, body=b"{}", headers=None):
    req = urllib.request.Request(BASE + path, data=body, method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


PAGES = ["/", "/jobs", "/page", "/feed.xml", "/r/compliance", "/r/flags", "/r/active", "/r/spouse", "/r/peers", "/r/scorecard?limit=5",
         "/static/portal.js", "/static/portal.css", "/static/common.js"]
APIS = ["/api/chamber", "/api/late_months", "/status", "/api/stats", "/api/jobs", "/api/model", "/api/facets", "/api/names",
        "/api/watch", "/api/trades?limit=3&watched=1",
        "/api/trades?limit=3&sort=alpha", "/api/timeline?days=365", "/api/top",
        "/api/ticker?symbol=NVDA", "/api/member?name=Nancy%20Pelosi"]

for p in PAGES:
    code, _, body = get(p)
    assert code == 200 and body, p
for p in APIS:
    code, ctype, body = get(p)
    assert code == 200 and ctype.startswith("application/json"), (p, code, ctype)
    d = json.loads(body)
    assert "error" not in d, (p, d.get("error"))

# Only the listed static files are served, whatever the URL says.
for p in ("/static/page.js", "/static/../config.py", "/static/"):
    try:
        get(p)
    except urllib.error.HTTPError as e:
        assert e.code == 404, (p, e.code)
    else:
        raise AssertionError(f"{p} should be refused")

# The model form refuses anything but this portal's own page.
assert post("/api/models", headers={"Origin": "https://evil.example"})[0] == 403
assert post("/api/model", headers={"Content-Type": "text/plain"})[0] == 403
assert post("/api/watch", headers={"Origin": "https://evil.example"})[0] == 403
# Another computer on the network, by address, gets past the guard (an empty body
# then fails validation with 400, so nothing is written); a rebound name or a
# foreign Origin still does not.
_lan = {"Host": f"192.168.1.5:{httpd.server_address[1]}"}
assert post("/api/watch", headers=_lan)[0] == 400
assert post("/api/watch", headers={**_lan, "Origin": f"http://{_lan['Host']}"})[0] == 400
assert post("/api/watch", headers={**_lan, "Origin": "http://evil.example"})[0] == 403
assert post("/api/watch", headers={"Host": f"evil.example:{httpd.server_address[1]}"})[0] == 403
# An unknown job is refused, not started.
code, d = post("/job/nonesuch")
assert code == 409 and not d["started"], (code, d)

# Read-only mode: every write refused, setup and watchlist hidden, page told.
import os  # noqa: E402
from congress_trades.portal import jobs, pages  # noqa: E402
jobs.MODE["read_only"], os.environ["CONGRESS_HIDE_WATCHLIST"] = True, "1"
try:
    for p in ("/refresh", "/job/refresh", "/shutdown", "/api/watch", "/api/model"):
        assert post(p)[0] == 403, p
    for p in sorted(server.READ_ONLY_HIDDEN):
        try:
            get(p)
        except urllib.error.HTTPError as e:
            assert e.code == 404, (p, e.code)
        else:
            raise AssertionError(f"{p} should be hidden when read-only")
    assert b"READ_ONLY=true" in pages.app_html()
    assert get("/r/digest")[0] == 200 and get("/api/stats")[0] == 200
finally:
    jobs.MODE["read_only"] = False
    os.environ.pop("CONGRESS_HIDE_WATCHLIST", None)
assert b"READ_ONLY=false" in pages.app_html()

# --- the stock page's data: profile, SEC fallback, and every trade ----------
import sqlite3  # noqa: E402
from congress_trades.portal import api as papi  # noqa: E402
_c = sqlite3.connect(f"file:{CONFIG.db_path}?mode=ro", uri=True)
top_ticker = _c.execute("""SELECT ticker FROM congress_trades WHERE ticker != ''
                            GROUP BY ticker ORDER BY COUNT(*) DESC LIMIT 1""").fetchone()[0]
d = json.loads(get("/api/ticker?symbol=" + top_ticker)[2])
assert {"company", "sic_desc", "profile", "trades"} <= set(d), sorted(d)
assert len(d["trades"]) == d["agg"]["n"], "every trade, not a page of them"
assert len(d["members"]) == d["agg"]["members"], "every member, not the top 15"
assert {"tx_date", "disclosed", "amount_range", "amount_min", "owner", "doc_url",
        "lag_days", "alpha", "member", "full_name", "party", "tx_type"} <= set(d["trades"][0])
_ds = [t["disclosed"] or t["tx_date"] for t in d["trades"]]
assert _ds == sorted(_ds, reverse=True), "newest disclosure first"
z = json.loads(get("/api/ticker?symbol=ZZZZ9")[2])
assert z["agg"]["n"] == 0 and not z.get("profile"), z
assert json.loads(get("/api/ticker?symbol=BRK.B")[2]).get("error") is None

# On-demand lookup: only when allowed (never on a read-only portal), and only for
# a ticker that has trades but no profile row yet.
_unseen = _c.execute("""SELECT ticker FROM congress_trades WHERE ticker != ''
                          AND ticker NOT IN (SELECT ticker FROM ticker_profiles)
                          AND ticker NOT GLOB '*[^A-Z0-9.-]*'   -- a symbol the API accepts
                        LIMIT 1""").fetchone()
_c.close()
calls = []
profiles.fetch_one = lambda cfg, t, write=True, quick=False: calls.append((t, quick)) or None
try:
    papi.api_ticker("ZZZZ9", {}, allow_fetch=True)
    assert calls == [], "no lookup for a ticker nobody traded"
    if _unseen:
        papi.api_ticker(_unseen[0], {}, allow_fetch=False)
        assert calls == [], "read-only: no lookup"
        papi.api_ticker(_unseen[0], {}, allow_fetch=True)
        assert calls == [(_unseen[0], True)], "the portal's lookup is the quick one"
finally:
    profiles.fetch_one = _real_fetch_one

# --- filing waits: one person per seat, and every wait says if it looks wrong --------
_c = sqlite3.connect(f"file:{CONFIG.db_path}?mode=ro", uri=True)
_twice = _c.execute("""SELECT bioguide, MIN(member), MAX(member) FROM congress_members
                        WHERE bioguide != '' GROUP BY bioguide HAVING COUNT(*) > 1
                          AND SUM(member IN (SELECT member FROM congress_trades)) > 1
                        LIMIT 1""").fetchone()
_c.close()
# A member filed under two spellings is one person, on the stock page and their own.
d = json.loads(get("/api/ticker?symbol=" + top_ticker)[2])
_who = [m["who"] for m in d["members"]]
assert len(_who) == len(set(_who)), "a person listed twice"
assert {"late", "med_wait", "flagged"} <= set(d["members"][0]), sorted(d["members"][0])
assert {"concern", "note", "late"} <= set(d["trades"][0]), sorted(d["trades"][0])
assert all(bool(t["note"]) == bool(t["concern"]) for t in d["trades"])
if _twice:
    from urllib.parse import quote
    a = json.loads(get("/api/member?name=" + quote(_twice[1]))[2])
    b = json.loads(get("/api/member?name=" + quote(_twice[2]))[2])
    assert a["agg"]["n"] == b["agg"]["n"] and len(a["aliases"]) > 1, (a["agg"], b["agg"])
m = json.loads(get("/api/member?name=Nancy%20Pelosi")[2])
assert {"n", "late", "med", "flagged", "quarters", "trades"} <= set(m["waits"]), sorted(m["waits"])
assert all({"ym", "on_time", "late", "flagged"} <= set(q) for q in m["waits"]["quarters"])
# The seating chart: everyone who traded in the window, once each.
ch = json.loads(get("/api/chamber?days=365")[2])
assert ch["seats"] and len({s["who"] for s in ch["seats"]}) == len(ch["seats"])
assert {"who", "member", "name", "party", "n", "net", "late", "med"} <= set(ch["seats"][0])
assert sum(s["n"] for s in ch["seats"]) == ch["totals"]["trades"]
assert 0 <= ch["totals"]["late"] <= ch["totals"]["trades"]
assert ch["slowest"] and ch["recent"] and all("note" in r for r in ch["recent"])
# Late filings per month, and who filed most of them.
lm = json.loads(get("/api/late_months?days=730")[2])
assert lm["rows"] and all(r["late"] <= r["total"] for r in lm["rows"])
assert all({"ym", "total", "late", "top", "top_n"} <= set(r) for r in lm["rows"])
# Explore rows carry the same verdict.
t = json.loads(get("/api/trades?limit=5&late=1")[2])
assert t["rows"] and all("concern" in r and "note" in r for r in t["rows"])

httpd.shutdown()
print(f"ok: {len(PAGES)} pages and {len(APIS)} API routes answer; static, origin, job "
      "and read-only guards refuse")
