#!/usr/bin/env python3
"""Filing waits: which waits count as late, and which look wrong and why.
No network, no database: rows are fixtures.

  python3 tests/test_waits.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from congress_trades import waits  # noqa: E402

SPANS = {"A000001": [("2019-01-03", "2023-01-03"), ("2024-02-28", "2027-01-03")]}


def row(i, tx, disc, doc="d1", bio="A000001", name="Ann Example"):
    return {"id": i, "tx_date": tx, "disclosed": disc, "doc_id": doc,
            "bioguide": bio, "name": name}


def one(rows, i, spans=SPANS, scanned=()):
    return waits.judge(rows, spans, set(scanned))[i]


# --- the wait itself ----------------------------------------------------------
assert waits.lag("2026-01-01", "2026-02-15") == 45
assert waits.lag("", "2026-02-15") is None
assert waits.lag("2026-13-01", "2026-02-15") is None

# On time: no flag, not late.
j = one([row(1, "2026-01-01", "2026-01-20")], 1)
assert j == {"lag": 19, "late": False, "concern": None, "note": ""}, j

# Late with nothing odd about it: late, no flag. Every trade on the filing is late.
rows = [row(1, "2025-01-01", "2025-06-01"), row(2, "2025-01-05", "2025-06-01")]
j = one(rows, 1)
assert j["late"] and j["concern"] is None and j["lag"] == 151, j

# --- a trade dated after its own disclosure ---------------------------------------
j = one([row(1, "2026-03-10", "2026-03-01")], 1)
assert j["concern"] == "bad_date" and not j["late"], j
assert "before the trade" in j["note"] and "10 Mar 2026" in j["note"], j["note"]

# --- traded while not in office ---------------------------------------------------
j = one([row(1, "2018-06-01", "2019-02-01")], 1)
assert j["concern"] == "not_serving" and not j["late"], j
assert "took office" in j["note"] and "3 Jan 2019" in j["note"], j["note"]
# Between two terms: a different sentence, same verdict.
j = one([row(1, "2023-06-01", "2024-04-01")], 1)
assert j["concern"] == "not_serving" and not j["late"], j
assert "between" in j["note"], j["note"]
# Unknown service dates: no guess either way.
j = one([row(1, "2018-06-01", "2019-02-01", bio="Z999999")], 1)
assert j["concern"] is None and j["late"], j
# On time is never flagged for office dates, whatever they say.
j = one([row(1, "2018-12-20", "2019-01-10")], 1)
assert j["concern"] is None, j

# --- a mistyped year: the only late one on its filing, ~a whole year older ----------
rows = [row(1, "2025-03-01", "2025-03-20"), row(2, "2025-03-01", "2025-03-20"),
        row(3, "2024-03-05", "2025-03-20")]
j = one(rows, 3)
assert j["concern"] == "year_typo" and not j["late"] and j["lag"] == 380, j
assert "1 year" in j["note"], j["note"]
assert one(rows, 1)["concern"] is None

# --- the only late trade on an on-time filing, but not a whole year off ------------
rows = [row(1, "2025-03-01", "2025-03-20"), row(2, "2025-03-02", "2025-03-20"),
        row(3, "2024-09-01", "2025-03-20")]
j = one(rows, 3)
assert j["concern"] == "odd_one_out" and j["late"], j     # flagged, still counted late
assert "other 2 trades" in j["note"], j["note"]
# A filing with only one other trade is too thin to call anything odd.
rows = [row(1, "2025-03-01", "2025-03-20"), row(3, "2024-09-01", "2025-03-20")]
assert one(rows, 3)["concern"] is None
# Trades on other filings are not this filing's company.
rows = [row(1, "2025-03-01", "2025-03-20", doc="x"), row(2, "2025-03-02", "2025-03-20", doc="x"),
        row(3, "2024-09-01", "2025-03-20", doc="y")]
assert one(rows, 3)["concern"] is None

# --- scanned paper, read by a model --------------------------------------------------
j = one([row(1, "2025-01-01", "2025-06-01", doc="s1")], 1, scanned={"s1"})
assert j["concern"] == "scanned" and j["late"], j
assert one([row(1, "2025-01-01", "2025-01-20", doc="s1")], 1, scanned={"s1"})["concern"] is None

# --- unreadable dates ----------------------------------------------------------------
j = one([row(1, "", "2025-06-01")], 1)
assert j == {"lag": None, "late": False, "concern": None, "note": ""}, j

# --- whole-filing summary helpers ----------------------------------------------------
assert waits.median([3, 1, 2]) == 2 and waits.median([1, 2, 3, 4]) == 2.5
assert waits.median([]) is None

print("waits: ok")
