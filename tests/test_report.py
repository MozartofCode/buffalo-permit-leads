import csv
import json
import re
from datetime import date

import pytest

import fetch
import report

TODAY = "2026-12-28"
EVIL = "=HYPERLINK(1) </script><script>alert(1)</script> & new construction of building"


def permit(apno, **kw):
    return {"apno": apno, "aptype": "GC", "issued": "2026-12-01", "expdate": "2027-06-01", "stname": f"{apno} TEST",
            "zip": "14201", "applicant": "EXAMPLE BUILDERS LLC", "licno": "GNC11-1", "value": 300000,
            "neighborhood": "Central", "latitude": 42.9, "longitude": -78.87,
            "descofwork": "Construction of new building", **kw}


@pytest.fixture
def make(tmp_path):
    def run(permits, *flags, synced=TODAY):
        path = tmp_path / "t.db"
        db = fetch.connect(path)
        fetch.upsert_permits(db, permits, "now")
        with db:
            if synced:
                fetch.set_meta(db, "last_sync", synced)
        db.close()
        code = report.main(["--db", str(path), "--out", str(tmp_path / "out"), "--today", TODAY, *flags])
        if code:
            return code, None, None
        with open(tmp_path / "out" / "leads.csv", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        page = (tmp_path / "out" / "report.html").read_text()
        return rows, page, json.loads(re.search(r'id="data">(.*?)</script>', page, re.S)[1])
    return run


HOMEOWNER = dict(applicant="PAT SAMPLE", licno=None, property_class_code="210")


def test_csv_is_sorted_with_estimates_labelled(make):
    rows, _, _ = make([permit("SMALL", aptype="PLUMBING", value=500), permit("BIG", value=9_000_000)])
    assert [r["permits"] for r in rows] == ["BIG", "SMALL"]
    assert "estimate" in rows[0]["rental_window_estimate"] and "estimate" in rows[0]["rental_units_estimate"]
    assert float(rows[0]["longitude"]) == -78.87


def test_homeowners_left_out_by_default(make):
    rows, page, data = make([permit("H", **HOMEOWNER), permit("B")])
    assert [r["permits"] for r in rows] == ["B"]
    assert "PAT SAMPLE" not in page and data["homeowners"] == 1


def test_homeowners_can_be_included_marked_without_names(make):
    rows, page, _ = make([permit("H", **HOMEOWNER), permit("B")], "--include-homeowners")
    assert {r["permits"]: r["possible_homeowner"] for r in rows} == {"H": "yes", "B": "no"}
    assert "PAT SAMPLE" not in page and "PAT SAMPLE" not in str(rows)


def test_city_text_cannot_run_as_formula_or_script(make):
    rows, page, data = make([permit("X", descofwork=EVIL, stname="@SUM(A1)</script><script>")])
    assert rows[0]["description"].startswith("'=") and rows[0]["address"].startswith("'@")
    assert page.count("<script") == 2
    assert data["leads"][0]["address"] == "@SUM(A1)</script><script>"


@pytest.mark.parametrize("value,expected", [("  =1", "'  =1"), ("-x", "'-x"), (-78.8, -78.8), (None, ""),
                                            (["a", "b"], "a; b"), (True, "yes"), ("(716)555-0100", "(716)555-0100")])
def test_csv_cell(value, expected):
    assert report.csv_cell(value) == expected


def test_weekly_counts_cover_two_years_plus_current_week(tmp_path):
    db = fetch.connect(tmp_path / "w.db")
    fetch.upsert_permits(db, [permit("A", issued="2026-12-28"), permit("B", issued="2026-12-27"),
                              permit("C", issued="2026-12-21"), permit("D", issued="2024-12-30"),
                              permit("TOO-OLD", issued="2024-12-29"), permit("E", issued="2026-12-22", neighborhood=None)], "now")
    weekly = report.weekly_counts(db, date(2026, 12, 28))
    db.close()
    assert (weekly["start"], weekly["weeks"]) == ("2024-12-30", 105)
    assert weekly["counts"] == [[0, "Central", "GC", 1], [103, "Central", "GC", 2], [103, "Unknown", "GC", 1], [104, "Central", "GC", 1]]


def test_page_loads_nothing_from_the_internet(make):
    _, page, _ = make([permit("A")])
    assert not re.search(r'(src|@import|url\()\s*=?\s*["\']?https?:', page)


def test_unfinished_download_is_refused(make):
    assert make([permit("A")], synced=None)[0] == 1


def test_stale_data_warns(make, capsys):
    make([permit("A")], synced="2026-12-01")
    assert "27 days old" in capsys.readouterr().out
