import json
from datetime import date

import pytest

import fetch
import leads as leads_module

TODAY = date(2026, 12, 28)
CONFIG = leads_module.load_config()
SQUARE = {"Central": [[[-79, 42], [-78, 42], [-78, 43], [-79, 43]]]}


def permit(apno="P1", **kw):
    row = dict.fromkeys(fetch.PERMIT_FIELDS)
    row.update(apno=apno, aptype="GC", issued="2026-12-01", expdate="2027-06-01", stname="1 TEST", zip="14201",
               applicant="EXAMPLE BUILDERS LLC", licno="GNC11-1", value=300000.0, units_added=0.0,
               property_class_code="449", descofwork="Construction of new warehouse building")
    row.update(kw)
    return row


def site(**kw):
    row = dict(id="NYR1", name="Example Tower", address="1 Test Street", zip="14201", latitude=42.5, longitude=-78.5,
               owner="Example Owner LLC", start="2026-05-01", end="2027-08-01", acres=2.5, authorized="2026-04-01",
               status="Active", scope="Build a tower")
    row.update(kw)
    return [row[f] for f in fetch.SITE_FIELDS]


@pytest.fixture
def leads_for(tmp_path):
    db = fetch.connect(tmp_path / "t.db")
    db.execute("INSERT INTO contractors (licenseno, businessname, dayphn) VALUES "
               "('GNC11-1', 'EXAMPLE BUILDERS LLC', '(716)555-0100')")

    def build(*permits, sites=(), registry=()):
        if permits:
            fetch.upsert_permits(db, permits, "now")
        if sites:
            fetch.replace_table(db, "state_sites", list(sites))
        if registry:
            fetch.replace_table(db, "registry", [[str(i), name, None, phone, None, None] for i, (name, phone) in enumerate(registry)])
        return leads_module.build_leads(db, CONFIG, TODAY, SQUARE)
    yield build
    db.close()


def test_cleaning_removes_html_and_inspector_notes():
    raw = ("<div>New&nbsp;roof</div>*** All footings must be inspected ***&nbsp;<b>only</b>"
           "&lt;script&gt;x&lt;/script&gt;")
    assert leads_module.describe(raw) == "New roof only x"
    assert leads_module.describe("*** Only a note ***") == "Only a note"


def test_window_and_expiry(leads_for):
    leads = leads_for(permit("OK", stname="1 A", expdate="2026-12-28"), permit("EXPIRED", stname="2 A", expdate="2026-12-27"),
                      permit("OLD", stname="3 A", issued="2026-09-28"), permit("EDGE", stname="4 A", issued="2026-09-29"))
    assert {x["permits"][0] for x in leads} == {"OK", "EDGE"}


def test_nothing_is_scored_or_estimated(leads_for):
    [lead] = leads_for(permit())
    assert not [k for k in lead if any(w in k for w in ("score", "points", "rental", "estimate"))]


def test_checks_are_plain_yes_or_no_facts(leads_for):
    leads = leads_for(permit("A", stname="1 A", value=999_999.0), permit("B", stname="2 B", value=1_000_000.0),
                      permit("C", stname="3 C", value=2_000_000.0, units_added=8.0), sites=[site(address="9 Test St")])
    assert [(x["checks"], x["cost"]) for x in leads] == [
        (["big", "homes"], 2e6), (["big"], 1e6), (["active"], 0), ([], 999_999)]


def test_city_permits_are_listed_by_cost(leads_for):
    leads = leads_for(permit("A", stname="1 A", value=5.0), permit("B", stname="2 B", value=None), permit("C", stname="3 C", value=9e6))
    assert [x["permits"][0] for x in leads] == ["C", "A", "B"]


def test_same_address_is_one_lead_and_value_is_not_summed(leads_for):
    [lead] = leads_for(permit("A", value=500000.0), permit("B", stname="1  test", aptype="PLUMBING", value=400000.0,
                                                           applicant="PIPE CO", licno=None))
    assert sorted(lead["permits"]) == ["A", "B"] and lead["value"] == 500000
    assert [o["company"] for o in lead["others"]] == ["PIPE CO"]


def test_same_parcel_joins_different_addresses(leads_for):
    sbl = "1113100001001110"
    assert len(leads_for(permit("A", sbl=sbl), permit("B", stname="9 OTHER", sbl=sbl))) == 1


def test_blank_addresses_and_zero_parcels_stay_apart(leads_for):
    blank = dict(stname=None, sbl="0000000000000000")
    assert len(leads_for(permit("A", **blank), permit("B", **blank))) == 2


def test_bigger_earlier_permit_is_shown_separately(leads_for):
    [lead] = leads_for(permit("T", aptype="PLUMBING", applicant="PIPE CO", licno=None, value=1000.0),
                       permit("BIG", issued="2025-12-04", expdate="2026-06-04", value=75_000_000.0),
                       permit("TOO-OLD", issued="2024-12-27", value=9e8))
    assert (lead["value"], lead["contact"]) == (1000, "PIPE CO")
    assert (lead["earlier"]["permit"], lead["earlier"]["value"]) == ("BIG", 75_000_000)
    assert lead["others"][0]["phone"] == "(716)555-0100"


def test_smaller_earlier_permit_is_not_shown(leads_for):
    [lead] = leads_for(permit("A"), permit("B", issued="2025-12-04", value=5.0))
    assert lead["earlier"] is None


def test_state_dates_join_the_permit_at_the_same_address(leads_for):
    [lead] = leads_for(permit(), sites=[site()])
    assert (lead["state"]["start"], lead["state"]["end"]) == ("2026-05-01", "2027-08-01")
    assert lead["permits"] == ["P1"] and lead["contact"] == "EXAMPLE BUILDERS LLC"


def test_different_zips_still_match_when_the_points_are_close(leads_for):
    near = permit(latitude=42.501, longitude=-78.501, zip="14299")
    assert len(leads_for(near, sites=[site()])) == 1


def test_state_site_contact_is_the_company_on_the_biggest_permit(leads_for):
    [lead] = leads_for(permit("T", aptype="PLUMBING", applicant="PIPE CO", licno=None, value=1000.0),
                       permit("BIG", issued="2025-12-04", value=75_000_000.0), sites=[site()])
    assert (lead["contact"], lead["phone"]) == ("EXAMPLE BUILDERS LLC", "(716)555-0100")
    assert [o["company"] for o in lead["others"]] == ["PIPE CO"]


def test_state_site_without_a_permit_is_its_own_lead_and_comes_first(leads_for):
    first, second = leads_for(permit(), sites=[site(address="1 Test Street", zip="14299")])
    assert (first["contact"], first["value"], first["permits"]) == ("Example Owner LLC", 0, [])
    assert second["state"] is None


@pytest.mark.parametrize("change", [{"end": "2026-12-27"}, {"status": "Terminated by eNOT"}, {"latitude": 44.0},
                                    {"latitude": None}, {"start": None}, {"end": None}])
def test_finished_or_outside_state_sites_are_left_out(leads_for, change):
    assert leads_for(sites=[site(**change)]) == []


@pytest.mark.parametrize("a,b,same", [
    ("541 E Delavan Ave", "541 DELAVAN EAST", True), ("90 Erie Street", "90 ERIE", True), ("505 Pearl St.", "505 PEARL ST", True),
    ("541 E Delavan Ave", "541 WEST DELAVAN", False), ("90 Erie Street", "92 ERIE", False), ("1 Main St", "1 MAIN PROP", False)])
def test_street_matching(a, b, same):
    assert (leads_module.street_key(a) == leads_module.street_key(b)) is same


def test_roads_without_a_house_number_never_match():
    assert leads_module.street_key("NY ROUTE 5") is None and leads_module.street_key(None) is None


def test_registry_fills_a_missing_phone_and_says_so(leads_for):
    [lead] = leads_for(permit(applicant="PIPE & HEAT CO", licno=None), registry=[("Pipe and Heat, Inc.", "7165550111")])
    assert (lead["phone"], lead["phone_source"]) == ("7165550111", "New York State contractor registry")


def test_ambiguous_registry_name_is_not_used(leads_for):
    [lead] = leads_for(permit(applicant="PIPE CO", licno=None), registry=[("Pipe Inc", "7165550111"), ("Pipe LLC", "7165550122")])
    assert lead["phone"] == ""


def homeowner(apno="H", **kw):
    return permit(apno, **{"applicant": "PAT SAMPLE", "licno": None, "property_class_code": "210", **kw})


def test_homeowner_is_marked_and_not_named(leads_for):
    [lead] = leads_for(homeowner())
    assert lead["homeowner"] and "PAT SAMPLE" not in json.dumps(lead)


def test_homeowner_with_contractor_keeps_site_without_the_name(leads_for):
    [lead] = leads_for(homeowner(value=9e6), permit("C", aptype="REPAIR", value=5000.0), homeowner("OLD", issued="2025-12-01", value=9e7))
    assert not lead["homeowner"] and lead["contact"] == "EXAMPLE BUILDERS LLC" and "PAT SAMPLE" not in json.dumps(lead)


@pytest.mark.parametrize("change", [{"licno": "HIC1"}, {"applicant": "SAMPLE HOMES LLC"}, {"property_class_code": "482"}])
def test_not_a_homeowner(change):
    assert not leads_module.is_homeowner(homeowner(**change), CONFIG)
