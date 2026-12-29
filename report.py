"""Write the ranked leads to leads.csv and an offline report.html."""
import argparse
import csv
import json
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import fetch
import score

HERE = Path(__file__).parent
WEEKS = 104

CSV_COLUMNS = {
    "score": "score", "address": "address", "zip": "zip", "neighborhood": "neighborhood",
    "job_label": "project_type", "value": "project_value", "units_added": "units_added",
    "issued": "issued", "contact": "contact", "contact_person": "permit_applicant",
    "phone": "phone", "license": "license", "contact_source": "contact_source",
    "rental_window": "rental_window_estimate", "rental_units": "rental_units_estimate",
    "reasons": "reasons", "description": "description", "permit_types": "permit_types",
    "permits": "permits", "older_permit": "older_permit", "council_district": "council_district",
    "latitude": "latitude", "longitude": "longitude", "homeowner": "possible_homeowner",
}
HTML_FIELDS = [
    "score", "address", "zip", "neighborhood", "job", "job_label", "value", "issued", "contact",
    "contact_person", "phone", "rental_start", "rental_end", "units_low", "units_high", "reasons",
    "description", "permit_types", "older_permit", "latitude", "longitude", "homeowner",
]


def csv_cell(value):
    """Join lists, and stop spreadsheets from running city text as a formula."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        value = "; ".join(value)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return "" if value is None else value


def write_csv(leads, path):
    # utf-8-sig so Excel reads accents correctly.
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_COLUMNS.values())
        for lead in leads:
            writer.writerow([csv_cell(lead[field]) for field in CSV_COLUMNS])


def weekly_counts(db, data_date):
    """Permits per Monday-to-Sunday week, split by neighborhood and permit type.

    Returns two years of complete weeks plus the current, partial week.
    """
    this_week = data_date - timedelta(days=data_date.weekday())
    first = this_week - timedelta(weeks=WEEKS)
    counts = Counter()
    for issued, hood, aptype in db.execute(
            "SELECT issued, neighborhood, aptype FROM permits WHERE issued >= ? AND issued <= ?",
            (str(first), str(data_date))):
        week = (date.fromisoformat(issued) - first).days // 7
        counts[week, hood or "Unknown", aptype or "Unknown"] += 1
    return {"start": str(first), "weeks": WEEKS + 1,
            "counts": [[*key, n] for key, n in sorted(counts.items())]}


def safe_json(data):
    """JSON that cannot close its <script> tag, whatever the city text contains."""
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def write_html(leads, weekly, path, info):
    boundaries = json.loads((HERE / "neighborhoods.json").read_text(encoding="utf-8"))
    data = {
        "leads": [{f: lead[f] for f in HTML_FIELDS} for lead in leads],
        "weekly": weekly, "areas": boundaries["neighborhoods"], **info,
    }
    template = (HERE / "report_template.html").read_text(encoding="utf-8")
    Path(path).write_text(template.replace("__REPORT_DATA__", safe_json(data)), encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=fetch.DB_PATH)
    parser.add_argument("--config", default=score.CONFIG_PATH)
    parser.add_argument("--out", type=Path, default=Path("."), help="output folder")
    parser.add_argument("--today", type=date.fromisoformat, default=date.today(), help="YYYY-MM-DD")
    parser.add_argument("--include-homeowners", action="store_true",
                        help="also list possible private homeowners, marked and without names")
    args = parser.parse_args(argv)
    if not Path(args.db).exists():
        print(f"ERROR: {args.db} not found. Run fetch.py first.", file=sys.stderr)
        return 1

    db = fetch.connect(args.db)
    try:
        last_sync = fetch.get_meta(db, "last_sync")
        if not last_sync:
            print("ERROR: the download never finished. Run fetch.py first.", file=sys.stderr)
            return 1
        config = score.load_config(args.config)
        leads = score.build_leads(db, config, args.today)
        weekly = weekly_counts(db, min(args.today, date.fromisoformat(last_sync)))
    finally:
        db.close()

    homeowners = sum(x["homeowner"] for x in leads)
    if not args.include_homeowners:
        leads = [x for x in leads if not x["homeowner"]]
    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(leads, args.out / "leads.csv")
    write_html(leads, weekly, args.out / "report.html", {
        "updated": last_sync, "made": str(args.today), "windowDays": config["window_days"],
        "homeowners": homeowners, "homeownersIncluded": args.include_homeowners,
    })
    print(f"Wrote {len(leads):,} leads to {args.out / 'leads.csv'} and {args.out / 'report.html'}")
    print(f"Possible private homeowners {'included, marked' if args.include_homeowners else 'left out'}: "
          f"{homeowners:,}")
    age = (args.today - date.fromisoformat(last_sync)).days
    if age > 7:
        print(f"WARNING: permit data is {age} days old. Run fetch.py to update it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
