import copy
import email.message
import io
import json
import urllib.error
from datetime import date
from pathlib import Path

import pytest

import fetch

SAMPLE = json.loads((Path(__file__).parent / "data" / "permits.json").read_text())
TODAY = date(2026, 12, 28)


class FakeApi:
    """Stands in for the city API, including $limit, $offset and the date filter."""

    def __init__(self, rows, fail_at_offset=None):
        self.rows, self.fail_at_offset, self.calls = copy.deepcopy(rows), fail_at_offset, []

    def __call__(self, dataset, params):
        self.calls.append(params)
        rows = self.rows
        if "issued >=" in params.get("$where", ""):
            cutoff = params["$where"].split("'")[1]
            rows = [r for r in rows if r["issued"] >= cutoff]
        if "$select" in params:
            return [{"n": str(len(rows))}]
        if params["$offset"] == self.fail_at_offset:
            raise fetch.FetchError("network down")
        return rows[params["$offset"]:params["$offset"] + params["$limit"]]


@pytest.fixture
def db(tmp_path):
    connection = fetch.connect(tmp_path / "test.db")
    yield connection
    connection.close()


def run(db, api, **kwargs):
    return fetch.sync(db, api, today=kwargs.pop("today", TODAY), page_size=2, log=lambda _: None, **kwargs)


@pytest.mark.parametrize("count", [0, 1, 2, 3, 4, 5])
def test_paging_gets_every_row_once(count):
    api = FakeApi(SAMPLE[:count])
    pages = list(fetch.iter_pages(api, fetch.PERMITS, page_size=2))
    assert [r["apno"] for p in pages for r in p] == [r["apno"] for r in SAMPLE[:count]]
    assert all(c["$order"] == ":id" for c in api.calls)


def test_paging_survives_server_returning_short_pages():
    api = FakeApi(SAMPLE)
    capped = lambda ds, p: api(ds, {**p, "$limit": 1})
    assert sum(len(p) for p in fetch.iter_pages(capped, fetch.PERMITS, page_size=3)) == 5


def test_first_run_is_full_then_recent_only(db):
    first = run(db, FakeApi(SAMPLE))
    assert (first["mode"], first["stored"], first["gap"]) == ("full", 5, 0)
    second = run(db, FakeApi(SAMPLE))
    assert (second["mode"], second["downloaded"], second["new"], second["gap"]) == ("recent", 4, 0, 0)
    assert second["not_seen"] == 0


def test_upsert_updates_edits_without_duplicates(db):
    run(db, FakeApi(SAMPLE))
    edited = copy.deepcopy(SAMPLE)
    edited[1]["value"] = "75000"
    del edited[1]["descofwork"]
    run(db, FakeApi(edited))
    assert db.execute("SELECT value, descofwork FROM permits WHERE apno='REP26-2'").fetchall() == [(75000.0, None)]
    assert db.execute("SELECT count(*) FROM permits").fetchone()[0] == 5


def test_types_and_missing_values(db):
    run(db, FakeApi(SAMPLE))
    assert db.execute("SELECT issued, value FROM permits WHERE apno='OLD-4'").fetchone() == ("2010-01-05", None)
    assert db.execute("SELECT value FROM permits WHERE apno='ELEC26-5'").fetchone()[0] == 0


def test_interrupted_first_load_restarts_as_full(db):
    with pytest.raises(fetch.FetchError):
        run(db, FakeApi(SAMPLE, fail_at_offset=2))
    result = run(db, FakeApi(SAMPLE))
    assert (result["mode"], result["stored"]) == ("full", 5)


def test_long_break_does_not_leave_a_hole(db):
    run(db, FakeApi(SAMPLE), today=date(2026, 6, 1))
    api = FakeApi(SAMPLE)
    run(db, api)
    assert "2026-04-02" in api.calls[0]["$where"]


def test_gap_is_reported(db):
    run(db, FakeApi(SAMPLE))
    late = {"apno": "LATE-6", "issued": "2015-01-01T00:00:00.000"}
    assert run(db, FakeApi(SAMPLE + [late]))["gap"] == 1


def test_removed_permits_are_reported_not_deleted(db):
    run(db, FakeApi(SAMPLE))
    result = run(db, FakeApi(SAMPLE[1:]))
    assert (result["not_seen"], result["gap"], result["stored"]) == (1, -1, 5)


def test_contractors_replaced_but_never_with_nothing(db):
    rows = [{"licenseno": "gnc11-1", "category": "GNC", "businessname": "EXAMPLE BUILDERS LLC"}]
    assert fetch.refresh_contractors(db, FakeApi(rows)) == 1
    with pytest.raises(fetch.FetchError):
        fetch.refresh_contractors(db, FakeApi([]))
    assert db.execute("SELECT licenseno FROM contractors").fetchall() == [("GNC11-1",)]


def http_error(code, retry_after=None):
    headers = email.message.Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("http://x", code, "err", headers, io.BytesIO(b"detail"))


def scripted(*steps):
    steps, requests = list(steps), []

    def opener(request, timeout):
        requests.append(request)
        step = steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return io.BytesIO(step)
    return opener, requests


def test_retries_with_backoff_and_retry_after():
    opener, _ = scripted(http_error(429, "7"), http_error(503), TimeoutError(), b'[{"n":"1"}]')
    waits = []
    assert fetch.get_json("x", {}, opener, waits.append) == [{"n": "1"}]
    assert waits == [7, 2, 4]


def test_client_errors_are_not_retried():
    opener, requests = scripted(http_error(400))
    with pytest.raises(fetch.FetchError, match="400"):
        fetch.get_json("x", {}, opener, lambda _: None)
    assert len(requests) == 1


def test_gives_up_eventually():
    opener, requests = scripted(*[http_error(500) for _ in range(fetch.MAX_TRIES)])
    with pytest.raises(fetch.FetchError, match="Gave up"):
        fetch.get_json("x", {}, opener, lambda _: None)
    assert len(requests) == fetch.MAX_TRIES


@pytest.mark.parametrize("token", [None, "secret-token"])
def test_token_goes_in_header_only(monkeypatch, token):
    monkeypatch.delenv("SOCRATA_APP_TOKEN", raising=False)
    if token:
        monkeypatch.setenv("SOCRATA_APP_TOKEN", token)
    opener, requests = scripted(b"[]")
    fetch.get_json("x", {"$limit": 1}, opener)
    assert requests[0].get_header("X-app-token") == token
    assert "secret-token" not in requests[0].full_url
