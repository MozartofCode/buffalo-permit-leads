"""Rank Buffalo job sites by how likely they are to need portable toilets.

Rule-based: every weight and keyword is in config.yaml. Not a trained forecast.
"""
import argparse
import html
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import yaml

import fetch

CONFIG_PATH = Path(__file__).with_name("config.yaml")


def load_config(path=CONFIG_PATH):
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


# ------------------------------------------------------------------- Text

def plain_text(raw):
    """Remove HTML and tidy spaces. Inspector notes between *** are kept."""
    text = html.unescape(re.sub(r"<[^>]*>", " ", raw or ""))
    text = re.sub(r"<[^>]*>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def without_notes(text):
    """Drop inspector boilerplate such as '*** All footings must be inspected ***'."""
    return re.sub(r"\s+", " ", re.sub(r"\*{2,}[^*]*\*{2,}", " ", text)).strip()


def has_phrase(text, phrase):
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text, re.IGNORECASE) is not None


def work_text(text, config):
    """The description as the rules see it."""
    text = without_notes(text)
    for phrase in config["ignore_phrases"]:
        text = re.sub(rf"(?<!\w){re.escape(phrase)}(?!\w)", " ", text, flags=re.IGNORECASE)
    return text


def money(value):
    if value >= 1_000_000:
        return f"${value / 1_000_000:.1f}M".replace(".0M", "M")
    return f"${value:,.0f}"


# ---------------------------------------------------------------- Permits

def best_row(rows, amount):
    """The highest 'at_least' row that this amount reaches."""
    reached = [r for r in rows if (amount or 0) >= r["at_least"]]
    return max(reached, key=lambda r: r["at_least"], default=None)


def job_type(permit, text, config):
    for job in config["job_types"]:
        if permit["aptype"] not in job["types"] and "*" not in job["types"]:
            continue
        if (permit["value"] or 0) < job.get("min_value", 0):
            continue
        patterns = job.get("patterns")
        if patterns and not any(re.search(p, text, re.IGNORECASE) for p in patterns):
            continue
        return job
    raise ValueError("config.yaml needs a final job type with types: ['*']")


def score_permit(permit, config, today):
    """Return a copy of the permit with its points, reasons and job type."""
    full = plain_text(permit["descofwork"])
    text = work_text(full, config)
    value, units = permit["value"] or 0, permit["units_added"] or 0
    reasons, value_reason = [], None

    def add(points, why):
        if points:
            reasons.append((points, why))

    job = job_type(permit, text, config)
    small = value < job.get("small_below", 0)
    add(job["small_points"] if small else job["points"],
        job["label"] + (f", under {money(job['small_below'])}" if small else ""))

    row = best_row(config["value_boost"], value)
    if row:
        value_reason = (row["points"], f"Project value {money(value)}")
        add(*value_reason)
    row = best_row(config["units_added_boost"], units)
    if row:
        add(row["points"], f"Adds {units:.0f} housing unit{'s' if units != 1 else ''}")

    age = (today - date.fromisoformat(permit["issued"])).days
    row = min((r for r in config["recency_boost"] if age <= r["within_days"]),
              key=lambda r: r["within_days"], default=None)
    if row:
        add(row["points"], f"Issued {age} day{'s' if age != 1 else ''} ago")

    words = config["word_boost"]
    found = [name for name, phrases in words["groups"].items()
             if any(has_phrase(text, p) for p in phrases)]
    if found:
        add(min(len(found) * words["points_each"], words["max_points"]),
            "Description mentions " + ", ".join(found))

    # Penalties also read the inspector notes, where facts like "legalize" appear.
    for penalty in config["penalties"]:
        if any(has_phrase(full, p) for p in penalty["phrases"]):
            add(-penalty["points"], f"Description suggests {penalty['label']}")
    home = config["occupied_home_penalty"]
    if permit["property_class_code"] in home["property_classes"] and job["name"] not in home["except_job_types"]:
        add(-home["points"], "Existing house, where crews may have a bathroom")

    return {**permit, "job": job["name"], "job_label": job["label"], "reasons": reasons, "value_reason": value_reason,
            "points": sum(p for p, _ in reasons),
            "description": without_notes(full) or full.replace("*", "").strip(),
            "homeowner": is_homeowner(permit, config)}


def is_homeowner(permit, config):
    rules = config["homeowner"]
    if permit["licno"]:
        return False
    if not (permit["property_class_code"] or "").startswith(tuple(rules["property_class_prefixes"])):
        return False
    return not any(has_phrase(permit["applicant"] or "", w) for w in rules["business_words"])


# ------------------------------------------------------------------ Sites

def address_key(permit):
    if not permit["stname"]:
        return None
    return ("address", re.sub(r"\s+", " ", permit["stname"]).strip().upper(), permit["zip"])


def parcel_key(permit):
    sbl = permit["sbl"] or ""
    return ("parcel", sbl) if len(sbl) >= 10 and sbl.strip("0") else None


def site_keys(permit):
    keys = [k for k in (address_key(permit), parcel_key(permit)) if k]
    return keys or [("permit", permit["apno"])]


def group_sites(permits):
    """Join permits that share an address or a parcel number."""
    parent = {}

    def find(key):
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for permit in permits:
        first, *rest = site_keys(permit)
        for key in rest:
            parent[find(key)] = find(first)
        find(first)
    sites = defaultdict(list)
    for permit in permits:
        sites[find(site_keys(permit)[0])].append(permit)
    return list(sites.values())


def rental_estimate(job, value, start_from, config, today, already_active):
    rules = config["rental_estimate"]
    row = best_row(rules["by_value"], value)
    delay = 0 if already_active else rules["start_after_days"].get(job, rules["start_after_days"]["default"])
    start = start_from + timedelta(days=delay)
    end = start + timedelta(weeks=max(row["weeks"], rules["minimum_weeks"].get(job, 0)))
    note = "estimate; may already be over" if end < today else "estimate"
    low, high = row["units_low"], row["units_high"]
    count = str(low) if low == high else f"{low}-{high}"
    return {"rental_window": f"{start} to {end} ({note})",
            "rental_units": f"{count} unit{'s' if high > 1 else ''} (estimate)",
            "rental_start": str(start), "rental_end": str(end), "units_low": low, "units_high": high}


def contact_for(permit, contractors):
    match = contractors.get((permit["licno"] or "").upper())
    return {
        "contact": (match and match["businessname"]) or permit["applicant"] or "",
        "contact_person": permit["applicant"] or "",
        "phone": (match and match["dayphn"]) or "",
        "license": permit["licno"] or "",
        "contact_source": f"{permit['aptype']} permit {permit['apno']}",
    }


def build_lead(site, older, contractors, config, today):
    site = sorted(site, key=lambda p: (-p["points"], -(p["value"] or 0), p["apno"]))
    main = site[0]
    reasons = list(main["reasons"])
    if len(site) > 1:
        extra = config["other_permits_boost"]
        reasons.append((min((len(site) - 1) * extra["points_each"], extra["max_points"]),
                        f"{len(site) - 1} other recent permit{'s' if len(site) > 2 else ''} at this address"))
    if older:
        # Value counts once: the older project's points replace the recent permit's.
        reasons = [r for r in reasons if r != main["value_reason"]]
        row = best_row(config["older_project"]["points"], older["value"])
        reasons.append((row["points"],
                        f"Recent activity on a {money(older['value'])} project permitted {older['issued']}; "
                        "it may already have a toilet supplier"))

    lead_job = older or main
    # Highest value, never the sum: each permit can carry the whole project's cost.
    value = max([p["value"] or 0 for p in site] + ([older["value"]] if older else []))
    known = ([older] if older and not older["homeowner"] else []) + [p for p in site if not p["homeowner"]]
    if known:
        contact = contact_for(known[0], contractors)
    else:
        contact = {"contact": "Possible private homeowner", "contact_person": "", "phone": "",
                   "license": "", "contact_source": ""}
    located = next((p for p in site if p["latitude"] and p["longitude"]), main)
    raw = sum(points for points, _ in reasons)
    return {
        "score": max(0, min(100, raw)), "raw_score": raw,
        "address": main["stname"] or "(no address)", "zip": main["zip"] or "",
        "neighborhood": main["neighborhood"] or "", "council_district": main["council_district"] or "",
        "latitude": located["latitude"], "longitude": located["longitude"],
        "job": lead_job["job"], "job_label": lead_job["job_label"],
        "value": value, "units_added": max(p["units_added"] or 0 for p in site),
        "issued": main["issued"], "permit_types": sorted({p["aptype"] for p in site}),
        "permits": [p["apno"] for p in site], "older_permit": older["apno"] if older else "",
        "description": lead_job["description"], **contact,
        "homeowner": not known,
        "homeowner_name_withheld": bool(known) and any(p["homeowner"] for p in site),
        **rental_estimate(lead_job["job"], value, today if older else date.fromisoformat(main["issued"]),
                          config, today, already_active=bool(older)),
        "reasons": [f"{why} ({points:+d})" for points, why in reasons],
    }


def read_permits(db, where, args):
    db.row_factory = sqlite3.Row
    return [dict(r) for r in db.execute(f"SELECT * FROM permits WHERE {where}", args)]


def find_older_projects(db, config, today, cutoff):
    """Big projects issued before the scoring window, by address and parcel."""
    rules = config["older_project"]
    marks = ", ".join("?" * len(rules["types"]))
    minimum = min(r["at_least"] for r in rules["points"])
    rows = read_permits(db, f"issued >= ? AND issued < ? AND value >= ? AND aptype IN ({marks})",
                        [str(today - timedelta(days=rules["look_back_days"])), str(cutoff),
                         minimum, *rules["types"]])
    found = {}
    for row in sorted(rows, key=lambda r: (r["value"], r["issued"])):
        scored = score_permit(row, config, today)
        if scored["job"] not in rules["skip_job_types"]:
            for key in site_keys(row):
                found[key] = scored
    return found


def build_leads(db, config, today):
    """All leads, best first, including possible homeowners (marked)."""
    cutoff = today - timedelta(days=config["window_days"])
    rows = read_permits(db, "issued >= ? AND issued <= ? AND (expdate IS NULL OR expdate >= ?)",
                        [str(cutoff), str(today), str(today)])
    contractors = {r["licenseno"]: dict(r) for r in db.execute("SELECT * FROM contractors")}
    older_projects = find_older_projects(db, config, today, cutoff)
    leads = []
    for site in group_sites([score_permit(r, config, today) for r in rows]):
        matches = {o["apno"]: o for p in site for k in site_keys(p) if (o := older_projects.get(k))}
        older = max(matches.values(), key=lambda o: o["value"], default=None)
        leads.append(build_lead(site, older, contractors, config, today))
    return sorted(leads, key=lambda x: (-x["score"], -x["raw_score"], -x["value"], x["address"]))


def shorten(text, limit):
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


def print_lead(rank, lead):
    print(f"\n{rank}. [{lead['score']}] {lead['address']} {lead['zip']} ({lead['neighborhood']})")
    print(f"   {lead['job_label']} | {money(lead['value'])} | issued {lead['issued']} | "
          f"{', '.join(lead['permit_types'])}")
    print(f"   {shorten(lead['description'], 200)}")
    person = f" ({lead['contact_person']})" if lead["contact_person"] not in ("", lead["contact"]) else ""
    print(f"   Contact: {lead['contact']}{person} | {lead['phone'] or 'no phone listed'} | from {lead['contact_source']}")
    print(f"   Rental: {lead['rental_window']}; {lead['rental_units']}")
    print("   Why: " + "; ".join(lead["reasons"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--top", type=int, default=25, help="how many leads to show")
    parser.add_argument("--db", default=fetch.DB_PATH)
    parser.add_argument("--config", default=CONFIG_PATH)
    parser.add_argument("--today", type=date.fromisoformat, default=date.today(), help="YYYY-MM-DD")
    args = parser.parse_args(argv)
    if not Path(args.db).exists():
        print(f"ERROR: {args.db} not found. Run fetch.py first.", file=sys.stderr)
        return 1

    db = fetch.connect(args.db)
    try:
        leads = build_leads(db, load_config(args.config), args.today)
    finally:
        db.close()
    shown = [x for x in leads if not x["homeowner"]]
    print("Rule-based scores, not a forecast. Rental windows and unit counts are estimates.")
    print(f"{len(leads):,} job sites; {len(leads) - len(shown):,} possible private homeowners left out")
    bands = Counter("60+" if x["score"] >= 60 else "40-59" if x["score"] >= 40
                    else "20-39" if x["score"] >= 20 else "under 20" for x in shown)
    print("Scores: " + ", ".join(f"{b}: {bands[b]:,}" for b in ("60+", "40-59", "20-39", "under 20")))
    for rank, lead in enumerate(shown[:args.top], 1):
        print_lead(rank, lead)
    return 0


if __name__ == "__main__":
    sys.exit(main())
