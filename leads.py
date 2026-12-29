"""List Buffalo job sites using only what official records say.

Three yes/no checks pick the suggested sites: active with the state, a big
permit cost, or new homes. More checks passed comes first, then higher cost.
"""
import argparse
import html
import json
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import yaml

import fetch

CONFIG_PATH = Path(__file__).with_name("config.yaml")
AREAS_PATH = Path(__file__).with_name("neighborhoods.json")


def load_config(path=CONFIG_PATH):
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


# ------------------------------------------------------------------- Text

def plain_text(raw):
    """Remove HTML and tidy spaces."""
    text = html.unescape(re.sub(r"<[^>]*>", " ", raw or ""))
    text = re.sub(r"<[^>]*>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def describe(raw):
    """The description without '*** inspector notes ***', unless that is all there is."""
    text = plain_text(raw)
    without = re.sub(r"\s+", " ", re.sub(r"\*{2,}[^*]*\*{2,}", " ", text)).strip()
    return without or text.replace("*", "").strip()


def has_phrase(text, phrase):
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text, re.IGNORECASE) is not None


def money(value):
    if value >= 1_000_000:
        return f"${value / 1_000_000:.1f}M".replace(".0M", "M")
    return f"${value:,.0f}"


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


STREET_WORDS = {
    "street": "st", "avenue": "ave", "av": "ave", "boulevard": "blvd", "road": "rd", "drive": "dr", "place": "pl",
    "parkway": "pkwy", "court": "ct", "lane": "ln", "north": "n", "south": "s", "east": "e", "west": "w"}
SUFFIXES = {"st", "ave", "blvd", "rd", "dr", "pl", "pkwy", "ct", "ln"}


def street_key(address):
    """'541 E Delavan Ave' and '541 DELAVAN EAST' give the same key. None without a house number."""
    words = [STREET_WORDS.get(w, w) for w in re.sub(r"[^a-z0-9 ]", " ", (address or "").lower()).split()]
    if len(words) < 2 or not words[0].isdigit():
        return None
    name = words[1:]
    if len(name) > 1:
        name = [w for w in name if w not in SUFFIXES] or name
    return words[0], tuple(sorted(name))


def inside(lon, lat, rings):
    """Is the point inside these map outlines?"""
    found = False
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                found = not found
    return found


def same_place(site, permit):
    """For equal street addresses: same ZIP, or map points within about 500 m (agencies disagree on ZIPs)."""
    if site["zip"] and site["zip"] == permit["zip"]:
        return True
    return bool(permit["latitude"] and permit["longitude"]) and (
        abs(site["latitude"] - permit["latitude"]) < 0.0045 and abs(site["longitude"] - permit["longitude"]) < 0.006)


def company_key(name):
    """Company name without punctuation or endings such as LLC, for exact matching."""
    text = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower().replace(".", "").replace("'", "").replace("&", " and "))
    return re.sub(r"\b(llc|inc|incorporated|corp|corporation|co|company|ltd|the)\b", "", text).split()


class Phones:
    """Business phone numbers from the city licence list, then the state contractor registry."""

    def __init__(self, db):
        self.licences = {r["licenseno"]: dict(r) for r in db.execute("SELECT * FROM contractors")}
        self.registry = defaultdict(set)
        for row in db.execute("SELECT business_name, dba_name, phone FROM registry WHERE phone IS NOT NULL"):
            for name in {tuple(company_key(row["business_name"])), tuple(company_key(row["dba_name"]))}:
                if name:
                    self.registry[name].add(row["phone"])

    def in_registry(self, company):
        numbers = self.registry.get(tuple(company_key(company)), ())
        return next(iter(numbers)) if len(numbers) == 1 else ""   # two numbers could be two companies

    def contact(self, permit):
        licence = self.licences.get((permit["licno"] or "").upper()) or {}
        company = licence.get("businessname") or permit["applicant"] or ""
        phone, source = licence.get("dayphn") or "", "City contractor licence"
        if not phone:
            phone, source = self.in_registry(company), "New York State contractor registry"
        return {"contact": company, "contact_person": permit["applicant"] or "", "phone": phone,
                "phone_source": source if phone else "", "license": permit["licno"] or ""}


def cost(permit):
    return permit["value"] or 0


def short_permit(permit, phones):
    who = phones.contact(permit)
    return {"permit": permit["apno"], "type": permit["aptype"], "issued": permit["issued"], "value": cost(permit),
            "company": who["contact"], **who}


def others_at_site(permits, main_contact, phones):
    """Every other company with a permit here, once each, highest cost first."""
    seen, found = {tuple(company_key(main_contact))}, []
    for permit in sorted(permits, key=lambda p: -cost(p)):
        row = short_permit(permit, phones)
        name = tuple(company_key(row["company"]))
        if name and name not in seen:
            seen.add(name)
            found.append(row)
    return found


def use_biggest_permit(lead):
    """At a state-listed active site, the contact is the company on its biggest permit."""
    big = lead["earlier"]
    if not big or not big["contact"]:
        return lead
    others = [o for o in lead["others"] if company_key(o["company"]) != company_key(big["contact"])]
    if lead["main_type"] and company_key(lead["contact"]) != company_key(big["contact"]):
        others.insert(0, {"permit": lead["permits"][0], "type": lead["main_type"], "issued": lead["issued"],
                          "value": lead["value"], "company": lead["contact"], "phone": lead["phone"]})
    contact = {k: big[k] for k in ("contact", "contact_person", "phone", "phone_source", "license")}
    return {**lead, **contact, "others": others}


def state_facts(site):
    return {"id": site["id"], "name": site["name"], "owner": site["owner"] or "", "start": site["start"],
            "end": site["end"], "acres": site["acres"], "authorized": site["authorized"] or ""}


def permit_lead(site, earlier, phones, config):
    """One lead for a site with recent city permits."""
    named = [p for p in site if not is_homeowner(p, config)]
    # Highest cost, never the sum: each permit can carry the whole project's cost.
    main = max(named or site, key=lambda p: (cost(p), p["issued"], p["apno"]))
    contact = phones.contact(main) if named else {
        "contact": "Possible private homeowner", "contact_person": "", "phone": "", "phone_source": "", "license": ""}
    earlier = [p for p in earlier if not is_homeowner(p, config)]
    bigger = max(earlier, key=lambda p: (cost(p), p["issued"]), default=None)
    if bigger and cost(bigger) <= cost(main):
        bigger = None
    located = next((p for p in [main, *site] if p["latitude"] and p["longitude"]), main)
    return {
        "address": main["stname"] or "(no address)", "zip": main["zip"] or "",
        "neighborhood": main["neighborhood"] or "", "council_district": main["council_district"] or "",
        "latitude": located["latitude"], "longitude": located["longitude"],
        "value": cost(main), "issued": main["issued"], "latest": max(p["issued"] for p in site),
        "units_added": max(p["units_added"] or 0 for p in site),
        "main_type": main["aptype"], "description": describe(main["descofwork"]),
        "permit_types": sorted({p["aptype"] for p in site}), "permits": [p["apno"] for p in site], **contact,
        "others": others_at_site(named + ([bigger] if bigger else []), contact["contact"], phones),
        "earlier": short_permit(bigger, phones) if bigger else None,
        "homeowner": not named, "state": None,
    }


def state_lead(site, hood, earlier, phones, config):
    """One lead for a state-listed site that has no recent city permit."""
    earlier = [p for p in earlier if not is_homeowner(p, config)]
    phone = phones.in_registry(site["owner"])
    bigger = max(earlier, key=lambda p: (cost(p), p["issued"]), default=None)
    return {
        "address": site["address"] or site["name"], "zip": site["zip"] or "", "neighborhood": hood,
        "council_district": "", "latitude": site["latitude"], "longitude": site["longitude"],
        "value": 0, "issued": "", "latest": site["authorized"] or "", "units_added": 0, "main_type": "",
        "description": plain_text(site["scope"]), "permit_types": [], "permits": [],
        "contact": site["owner"] or "", "contact_person": "", "phone": phone,
        "phone_source": "New York State contractor registry" if phone else "", "license": "",
        "others": others_at_site(earlier, site["owner"], phones),
        "earlier": short_permit(bigger, phones) if bigger else None,
        "homeowner": False, "state": state_facts(site),
    }


def read_permits(db, where, args):
    return [dict(r) for r in db.execute(f"SELECT * FROM permits WHERE {where}", args)]


def active_state_sites(db, today, areas):
    """Sites in Buffalo the state lists as active, whose filed end date has not passed."""
    found = []
    for row in db.execute("SELECT * FROM state_sites WHERE status = 'Active' AND start IS NOT NULL AND end >= ?",
                          (str(today),)):
        if row["latitude"] is None or row["longitude"] is None:
            continue
        hood = next((n for n, rings in areas.items() if inside(row["longitude"], row["latitude"], rings)), None)
        if hood:
            found.append((dict(row), hood))
    return found


def add_checks(lead, config):
    """The yes/no facts that make a site worth suggesting. No points, no weights."""
    # At a state-listed site the project may be on an earlier permit.
    earlier = lead["earlier"]["value"] if lead["state"] and lead["earlier"] else 0
    lead["cost"] = max(lead["value"], earlier)
    passed = {"active": lead["state"] is not None, "big": lead["cost"] >= config["big_job"],
              "homes": lead["units_added"] > 0}
    lead["checks"] = [name for name, yes in passed.items() if yes]
    return lead


def sort_leads(leads):
    return sorted(leads, key=lambda x: (-len(x["checks"]), -x["cost"], x["address"]))


def build_leads(db, config, today, areas=None):
    """All leads, including possible homeowners (marked)."""
    db.row_factory = sqlite3.Row
    if areas is None:
        areas = json.loads(AREAS_PATH.read_text(encoding="utf-8"))["neighborhoods"]
    phones = Phones(db)
    cutoff = today - timedelta(days=config["window_days"])
    recent = read_permits(db, "issued >= ? AND issued <= ? AND (expdate IS NULL OR expdate >= ?)",
                          [str(cutoff), str(today), str(today)])
    past = read_permits(db, "issued >= ? AND issued < ?",
                        [str(today - timedelta(days=config["earlier_days"])), str(cutoff)])
    past_by_key, past_by_street = defaultdict(dict), defaultdict(list)
    for permit in past:
        for key in site_keys(permit):
            past_by_key[key][permit["apno"]] = permit
        if street_key(permit["stname"]):
            past_by_street[street_key(permit["stname"])].append(permit)

    leads, by_street = [], defaultdict(list)
    for site in group_sites(recent):
        earlier = {a: p for permit in site for k in site_keys(permit) for a, p in past_by_key.get(k, {}).items()}
        lead = permit_lead(site, list(earlier.values()), phones, config)
        leads.append(lead)
        for permit in site:
            if street_key(permit["stname"]) and not lead["homeowner"]:
                by_street[street_key(permit["stname"])].append((permit, lead))

    for site, hood in active_state_sites(db, today, areas):
        key = street_key(site["address"])
        lead = next((x for p, x in by_street.get(key, []) if same_place(site, p)), None)
        if lead and not lead["state"]:
            lead.update(use_biggest_permit({**lead, "state": state_facts(site)}))
        else:
            earlier = [p for p in past_by_street.get(key, []) if same_place(site, p)]
            leads.append(use_biggest_permit(state_lead(site, hood, earlier, phones, config)))
    return sort_leads([add_checks(lead, config) for lead in leads])


def shorten(text, limit):
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


def print_lead(rank, lead):
    print(f"\n{rank}. {lead['address']} {lead['zip']} ({lead['neighborhood']})")
    if lead["state"]:
        s = lead["state"]
        print(f"   {s['name']}: construction {s['start']} to {s['end']} (dates filed with New York State)")
    if lead["permits"]:
        print(f"   {money(lead['value'])} | {lead['main_type']} permit issued {lead['issued']}")
    print(f"   Checks passed: {', '.join(lead['checks']) or 'none'}")
    if lead["description"]:
        print(f"   {shorten(lead['description'], 200)}")
    print(f"   Contact: {lead['contact'] or 'none listed'} | {lead['phone'] or 'no phone listed'}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--top", type=int, default=25, help="how many sites to show")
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
    print(f"{len(shown):,} job sites; {sum(bool(x['checks']) for x in shown)} suggested; "
          f"{len(leads) - len(shown):,} possible private homeowners left out")
    for rank, lead in enumerate(shown[:args.top], 1):
        print_lead(rank, lead)
    return 0


if __name__ == "__main__":
    sys.exit(main())
