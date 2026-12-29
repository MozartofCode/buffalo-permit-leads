"""Download official Buffalo permit and construction records into SQLite.

Sources: city permits and contractor licences, New York State construction
stormwater filings (with construction dates) and the state contractor registry.

First run: full history. Later runs: permits issued in the last 60 days.
Use --full to refresh everything, including edits to older permits.
"""
import argparse
import http.client
import io
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
import zipfile
from datetime import date, datetime, timedelta, timezone

BASE_URL = "https://data.buffalony.gov/resource"
PERMITS = "9p2d-f3yt"
CONTRACTORS = "264u-ukjs"
STATE_URL = "https://data.ny.gov/resource"
REGISTRY = "i4jv-zkey"
# Construction sites that filed under the state stormwater permit, Erie County.
STATE_SITES_URL = "https://extapps.dec.ny.gov/fs/projects/constructionstormwater/NOISpreadsheets/ERIE.xlsx"
DB_PATH = "permits.db"
PAGE_SIZE = 25_000
LOOKBACK_DAYS = 60
MAX_TRIES = 6
MAX_WAIT = 120

TEXT_FIELDS = [
    "apno", "aptype", "issued", "expdate", "stname", "city", "state", "zip",
    "applicant", "licno", "lictype", "descofwork", "sbl", "property_class_code",
    "inspector", "neighborhood", "council_district", "police_district",
]
NUMBER_FIELDS = ["value", "fees", "plans", "units_added", "units_lost", "latitude", "longitude"]
PERMIT_FIELDS = TEXT_FIELDS + NUMBER_FIELDS

CONTRACTOR_FIELDS = [
    "licenseno", "category", "description", "status", "expdate",
    "businessname", "applicant", "municipality", "state", "dayphn",
]
# Construction trades only. The city list also covers taxis, peddlers, etc.
CONTRACTOR_CATEGORIES = [
    "GNC", "LTC", "HIC", "HMC", "SPC", "SBC", "CMC", "NHC", "DM1", "DM2", "DM3",
    "HCQ", "MEL", "PLU", "LDS", "SBU", "ELE", "FAS", "FLL",
]


REGISTRY_FIELDS = ["certificate_number", "business_name", "dba_name", "phone", "city", "state"]
SITE_FIELDS = ["id", "name", "address", "zip", "latitude", "longitude", "owner", "start", "end",
               "acres", "authorized", "status", "scope"]


class FetchError(RuntimeError):
    pass


def _wait_seconds(attempt, retry_after=None):
    try:
        wait = float(retry_after)
    except (TypeError, ValueError):
        wait = 2 ** attempt
    return min(max(wait, 0), MAX_WAIT)


def get_json(dataset, params, opener=urllib.request.urlopen, sleep=time.sleep, base=BASE_URL):
    """GET rows from a Socrata API."""
    url = f"{base}/{dataset}.json?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    token = os.environ.get("SOCRATA_APP_TOKEN")
    if token:
        # Unredirected: the token is never forwarded to another host.
        request.add_unredirected_header("X-App-Token", token)
    return download(request, json.load, opener, sleep)


def get_state_json(dataset, params):
    return get_json(dataset, params, base=STATE_URL)


def download(request, read, opener=urllib.request.urlopen, sleep=time.sleep):
    """Open a request, retrying on 429, 5xx and network errors."""
    for attempt in range(MAX_TRIES):
        retry_after = None
        try:
            with opener(request, timeout=120) as response:
                return read(response)
        except urllib.error.HTTPError as err:
            if err.code != 429 and err.code < 500:
                detail = err.read(500).decode("utf-8", "replace")
                raise FetchError(f"API refused the request (HTTP {err.code}): {detail}") from err
            problem = f"HTTP {err.code}"
            retry_after = err.headers.get("Retry-After") if err.headers else None
        except (OSError, http.client.HTTPException, json.JSONDecodeError) as err:
            problem = type(err).__name__
        if attempt < MAX_TRIES - 1:
            wait = _wait_seconds(attempt, retry_after)
            print(f"  {problem}; retrying in {wait:g}s", file=sys.stderr)
            sleep(wait)
    raise FetchError(f"Gave up after {MAX_TRIES} tries ({problem})")


def iter_pages(get, dataset, where=None, page_size=PAGE_SIZE):
    """Yield pages until the API returns an empty one."""
    offset = 0
    while True:
        params = {"$limit": page_size, "$offset": offset, "$order": ":id"}
        if where:
            params["$where"] = where
        rows = get(dataset, params)
        if not rows:
            return
        yield rows
        offset += len(rows)


def api_count(get, dataset, where=None):
    params = {"$select": "count(*) as n"}
    if where:
        params["$where"] = where
    return int(get(dataset, params)[0]["n"])


def connect(path=DB_PATH):
    db = sqlite3.connect(path)
    columns = ["apno TEXT PRIMARY KEY"]
    columns += [f"{f} TEXT" for f in TEXT_FIELDS if f != "apno"]
    columns += [f"{f} REAL" for f in NUMBER_FIELDS]
    columns.append("last_seen TEXT NOT NULL")
    with db:
        db.execute(f"CREATE TABLE IF NOT EXISTS permits ({', '.join(columns)})")
        db.execute("CREATE INDEX IF NOT EXISTS permits_issued ON permits(issued)")
        db.execute("CREATE INDEX IF NOT EXISTS permits_address ON permits(stname)")
        contractor_columns = ", ".join(
            f"{f} TEXT" + (" PRIMARY KEY" if f == "licenseno" else "") for f in CONTRACTOR_FIELDS)
        db.execute(f"CREATE TABLE IF NOT EXISTS contractors ({contractor_columns})")
        db.execute(f"CREATE TABLE IF NOT EXISTS registry ({', '.join(f'{f} TEXT' for f in REGISTRY_FIELDS)})")
        numbers = ("latitude", "longitude", "acres")
        db.execute("CREATE TABLE IF NOT EXISTS state_sites ("
                   + ", ".join(f'"{f}" {"REAL" if f in numbers else "TEXT"}' for f in SITE_FIELDS) + ")")
        db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    return db


def get_meta(db, key):
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(db, key, value):
    db.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
               (key, value))


def _clean_text(value):
    if value is None:
        return None
    return str(value).strip() or None


def permit_values(row, seen):
    apno = _clean_text(row.get("apno"))
    if not apno:
        raise FetchError("A permit arrived without a permit number (apno)")
    values = {f: _clean_text(row.get(f)) for f in TEXT_FIELDS}
    for field in ("issued", "expdate"):
        if values[field]:
            values[field] = values[field][:10]
    for field in NUMBER_FIELDS:
        raw = row.get(field)
        values[field] = None if raw in (None, "") else float(raw)
    return [values[f] for f in PERMIT_FIELDS] + [seen]


def upsert_permits(db, rows, seen):
    """Insert or update one page in a single transaction."""
    fields = PERMIT_FIELDS + ["last_seen"]
    updates = ", ".join(f"{f} = excluded.{f}" for f in fields if f != "apno")
    sql = (f"INSERT INTO permits ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))}) "
           f"ON CONFLICT(apno) DO UPDATE SET {updates}")
    with db:
        db.executemany(sql, [permit_values(row, seen) for row in rows])


def refresh_contractors(db, get, page_size=PAGE_SIZE):
    """Replace the licence list; it only ever contains active licences."""
    wanted = ", ".join(f"'{c}'" for c in CONTRACTOR_CATEGORIES)
    rows = [r for page in iter_pages(get, CONTRACTORS, f"category in ({wanted})", page_size)
            for r in page]
    if not rows:
        raise FetchError("The contractor list came back empty; keeping the old one")
    values = []
    for row in rows:
        clean = [_clean_text(row.get(f)) for f in CONTRACTOR_FIELDS]
        clean[0] = clean[0].upper() if clean[0] else None
        values.append(clean)
    marks = ", ".join("?" * len(CONTRACTOR_FIELDS))
    with db:
        db.execute("DELETE FROM contractors")
        db.executemany(f"INSERT OR REPLACE INTO contractors VALUES ({marks})", values)
    return db.execute("SELECT count(*) FROM contractors").fetchone()[0]


def replace_table(db, table, rows):
    """Swap in a fresh copy, but never replace good data with nothing."""
    if not rows:
        raise FetchError(f"The {table} download came back empty; keeping the old copy")
    marks = ", ".join("?" * len(rows[0]))
    with db:
        db.execute(f"DELETE FROM {table}")
        db.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
    return len(rows)


def refresh_registry(db, get=get_state_json, page_size=PAGE_SIZE):
    rows = [[_clean_text(r.get(f)) for f in REGISTRY_FIELDS]
            for page in iter_pages(get, REGISTRY, "status = 'Active'", page_size) for r in page]
    return replace_table(db, "registry", rows)


def read_xlsx(data):
    """Rows of the first sheet as dicts keyed by the header row."""
    space = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

    def text(node):
        return "".join(t.text or "" for t in node.iter(space + "t"))

    with zipfile.ZipFile(io.BytesIO(data)) as book:
        names = book.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            shared = [text(s) for s in ElementTree.fromstring(book.read("xl/sharedStrings.xml"))]
        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))
    header, rows = None, []
    for row in sheet.iter(space + "row"):
        cells = {}
        for cell in row:
            value = cell.findtext(space + "v")
            if cell.get("t") == "s" and value is not None:
                value = shared[int(value)]
            elif cell.get("t") == "inlineStr":
                value = text(cell)
            cells[re.match("[A-Z]+", cell.get("r"))[0]] = value
        if header is None:
            header = cells
        else:
            rows.append({header[k]: v for k, v in cells.items() if header.get(k)})
    return rows


def _us_date(value):
    try:
        return datetime.strptime((value or "").split()[0], "%m/%d/%Y").date().isoformat()
    except (ValueError, IndexError):
        return None


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def state_site_values(row):
    owner = _clean_text(row.get("OOContactName"))
    person = f"{row.get('OOContactFName') or ''} {row.get('OOContactLName') or ''}"
    if owner and owner.lower().split() == person.lower().split():
        owner = None        # a private person, not a business
    return [_clean_text(row.get("ProgramID")), _clean_text(row.get("FacilityName")),
            _clean_text(row.get("FacilityAddress1")), (_clean_text(row.get("FacilityZip")) or "")[:5] or None,
            _number(row.get("Latitude")), _number(row.get("Longitude")), owner,
            _us_date(row.get("ConsStart")), _us_date(row.get("ConsEnd")), _number(row.get("DisturbArea")),
            _us_date(row.get("AuthDate")), _clean_text(row.get("TerminationStatus")), _clean_text(row.get("ProjScope"))]


def get_state_sites():
    return download(urllib.request.Request(STATE_SITES_URL), lambda response: response.read())


def refresh_state_sites(db, get=get_state_sites):
    try:
        rows = read_xlsx(get())
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as err:
        raise FetchError(f"The state construction file could not be read ({type(err).__name__})") from err
    if rows and not {"ProgramID", "ConsStart", "ConsEnd", "TerminationStatus"} <= set().union(*rows):
        raise FetchError("The state construction file has changed its columns")
    return replace_table(db, "state_sites", [state_site_values(r) for r in rows])


def sync(db, get=get_json, full=False, today=None, page_size=PAGE_SIZE, log=print):
    today = today or date.today()
    seen = datetime.now(timezone.utc).isoformat()
    last_sync = get_meta(db, "last_sync")
    full = full or get_meta(db, "full_load_done") is None or last_sync is None

    since = where = None
    if not full:
        # Count back from the last good run, so a long break leaves no hole.
        since = (min(today, date.fromisoformat(last_sync)) - timedelta(days=LOOKBACK_DAYS)).isoformat()
        where = f"issued >= '{since}T00:00:00.000'"

    before = db.execute("SELECT count(*) FROM permits").fetchone()[0]
    log("Mode: full history" if full else f"Mode: permits issued since {since}")
    downloaded = 0
    for rows in iter_pages(get, PERMITS, where, page_size):
        upsert_permits(db, rows, seen)
        downloaded += len(rows)
        log(f"  {downloaded:,} rows downloaded")
    if not downloaded:
        raise FetchError("The API returned no permits; nothing was marked as complete")

    with db:
        if full:
            set_meta(db, "full_load_done", today.isoformat())
        set_meta(db, "last_sync", today.isoformat())

    stored = db.execute("SELECT count(*) FROM permits").fetchone()[0]
    missing_sql = "SELECT count(*) FROM permits WHERE last_seen <> ?"
    args = [seen]
    if since:
        missing_sql += " AND issued >= ?"
        args.append(since)
    expected = api_count(get, PERMITS)
    return {
        "mode": "full" if full else "recent", "downloaded": downloaded,
        "new": stored - before, "stored": stored, "api": expected, "gap": expected - stored,
        "not_seen": db.execute(missing_sql, args).fetchone()[0],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--full", action="store_true", help="re-download the full history")
    parser.add_argument("--db", default=DB_PATH, help="database file (default: %(default)s)")
    args = parser.parse_args(argv)

    db = connect(args.db)
    try:
        result = sync(db, full=args.full)
        print(f"Downloaded {result['downloaded']:,}; new permits {result['new']:,}")
        print(f"Stored {result['stored']:,}; API reports {result['api']:,}; gap {result['gap']:,}")
        if result["gap"]:
            print("WARNING: counts differ. Try: python fetch.py --full")
        if result["not_seen"]:
            print(f"NOTE: {result['not_seen']:,} stored permits were not in this download. "
                  "The city may have removed or re-dated them. Nothing was deleted.")
        print(f"Contractor licences: {refresh_contractors(db, get_json):,}")
        print(f"State contractor registry: {refresh_registry(db):,}")
        print(f"State construction filings, Erie County: {refresh_state_sites(db):,}")
    except FetchError as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
