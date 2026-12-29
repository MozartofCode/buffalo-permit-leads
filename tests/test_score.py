from datetime import date

import pytest

import fetch
import score

TODAY = date(2026, 12, 28)
CONFIG = score.load_config()


def permit(apno="P1", **kw):
    row = dict.fromkeys(fetch.PERMIT_FIELDS)
    row.update(apno=apno, aptype="GC", issued="2026-12-01", expdate="2027-06-01", stname="1 TEST", zip="14201",
               applicant="EXAMPLE BUILDERS LLC", licno="GNC11-1", value=300000.0, units_added=0.0,
               property_class_code="449", descofwork="Construction of new warehouse building")
    row.update(kw)
    return row


def one(**kw):
    return score.score_permit(permit(**kw), CONFIG, TODAY)


@pytest.fixture
def leads_for(tmp_path):
    db = fetch.connect(tmp_path / "t.db")
    db.execute("INSERT INTO contractors (licenseno, businessname, dayphn) VALUES "
               "('GNC11-1', 'EXAMPLE BUILDERS LLC', '(716)555-0100')")

    def build(*permits):
        fetch.upsert_permits(db, permits, "now")
        return score.build_leads(db, CONFIG, TODAY)
    yield build
    db.close()


def test_cleaning_removes_html_and_inspector_notes():
    raw = ("<div>New&nbsp;roof</div>*** All footings must be inspected ***&nbsp;<b>only</b>"
           "&lt;script&gt;x&lt;/script&gt;")
    assert score.without_notes(score.plain_text(raw)) == "New roof only x"


@pytest.mark.parametrize("aptype,text,job", [
    ("NEW RESI", "", "new_building"),
    ("GC", "Erect a new 2-story frame ( 8 ) unit multiple dwelling.", "new_building"),
    ("GC", "cleanup of the site, and then constructing 4 multi-unit structures", "new_building"),
    ("GC", "Construction of new MODULAR wood-framed, slab on grade, 2-story house", "new_building"),
    ("GC", "Develop a vacant site, including a new 1-story 1,596 square foot office building", "new_building"),
    ("GC", "erect a 20' x 22' garage to rear of dwelling", "general"),
    ("REP-PLANS", "To an existing 2 family dwelling build new deck out the side of house", "general"),
    ("GC", "Office interior renovations, converting 2 existing restrooms and a storage room", "interior"),
    ("GC", "Erect a 1-story rear addition to existing dwelling", "addition"),
    ("GC", "BUILD A 42FT X 60 FT ADDITION OUT THE SIDE OF FOOD STORE", "addition"),
    ("GC", "Conversion of vacant space to 7 units. Includes addition of a new Staircase", "conversion"),
    ("GC", "Repair stair. Includes addition of a new Staircase", "general"),
    ("GC", "Complete exterior façade renovation. Interior build-out of dining room", "exterior"),
    ("REP-PLANS", "Remove and replace roof on Pump Station", "exterior"),
    ("REPAIR", "Install roof mounted equipment", "general"),
    ("REPAIR", "Remodel kitchen", "interior"),
    ("GC", "Site Improvements to include Playground", "site_work"),
    ("INTBLDOUT", "CONSTRUCT FIVE BATTERY ROOMS WITHIN EXISTING BASEMENT building", "interior"),
    ("DEMOLITION", "Demolish to grade", "demolition"),
    ("PLUMBING", "new construction", "trade"),
    ("SIGN", None, "minor"), ("BRAND NEW TYPE", "x", "minor"),
])
def test_job_types(aptype, text, job):
    assert one(aptype=aptype, descofwork=text)["job"] == job


def test_tiers_are_in_order():
    new = one()["points"]
    roof = one(aptype="REPAIR", descofwork="Tear off roof")["points"]
    trade = one(aptype="PLUMBING", descofwork="Pipes")["points"]
    demo = one(aptype="DEMOLITION", descofwork="Demolish")["points"]
    assert new > roof > demo and roof > trade


def test_boosts_raise_the_score():
    base = one(issued="2026-10-05")["points"]
    assert one(issued="2026-10-05", value=20_000_000.0)["points"] > base
    assert one(issued="2026-10-05", units_added=28.0)["points"] > base
    assert one(issued="2026-12-27")["points"] > base


@pytest.mark.parametrize("phrase", ["interior only", "replace in-kind", "emergency repair", "*** to legalize the use ***"])
def test_penalties_lower_the_score(phrase):
    text = "Construction of new warehouse building. "
    assert one(descofwork=text + phrase)["points"] < one(descofwork=text)["points"]


def test_boilerplate_and_negated_words_earn_nothing():
    base = one(aptype="REPAIR", descofwork="Repairs")["points"]
    for text in ("Repairs *** All foundation footings inspected ***", "Repairs. Foundation and framing to remain"):
        assert one(aptype="REPAIR", descofwork=text)["points"] == base


@pytest.mark.parametrize("value", [None, 0.0, 1.0])
def test_missing_or_placeholder_values(value):
    result = one(value=value)
    assert not any("value" in why for _, why in result["reasons"])


def test_window_and_expiry(leads_for):
    leads = leads_for(permit("OK", stname="1 A", expdate="2026-12-28"), permit("EXPIRED", stname="2 A", expdate="2026-12-27"),
                      permit("OLD", stname="3 A", issued="2026-09-28"), permit("EDGE", stname="4 A", issued="2026-09-29"))
    assert {x["permits"][0] for x in leads} == {"OK", "EDGE"}


def test_same_address_is_one_lead_and_value_is_not_summed(leads_for):
    [lead] = leads_for(permit("A", value=500000.0), permit("B", stname="1  test", aptype="PLUMBING", value=500000.0))
    assert lead["permits"] == ["A", "B"] and lead["value"] == 500000
    assert any("1 other recent permit at" in r for r in lead["reasons"])


def test_same_parcel_joins_different_addresses(leads_for):
    sbl = "1113100001001110"
    assert len(leads_for(permit("A", sbl=sbl), permit("B", stname="9 OTHER", sbl=sbl))) == 1


def test_blank_addresses_and_zero_parcels_stay_apart(leads_for):
    blank = dict(stname=None, sbl="0000000000000000")
    assert len(leads_for(permit("A", **blank), permit("B", **blank))) == 2


def test_older_big_project_sets_contact_and_score(leads_for):
    trade = permit("T", aptype="PLUMBING", descofwork="Pipes", applicant="PIPE CO", licno=None, value=1000.0)
    alone = leads_for(trade)[0]["score"]
    [lead] = leads_for(trade, permit("BIG", issued="2025-12-04", expdate="2026-06-04", value=75_000_000.0))
    assert lead["score"] > alone + 20
    assert (lead["older_permit"], lead["phone"], lead["value"]) == ("BIG", "(716)555-0100", 75_000_000)
    assert lead["rental_window"].startswith("2026-12-28")


def test_vague_older_project_is_ignored(leads_for):
    [lead] = leads_for(permit("T", aptype="HEATING", value=1000.0),
                       permit("BIG", issued="2025-12-04", value=2_800_000.0, descofwork="Replace arena sound system"))
    assert lead["older_permit"] == ""


def test_older_project_value_counts_once(leads_for):
    [lead] = leads_for(permit("T", aptype="HEATING", value=18_000_000.0),
                       permit("BIG", issued="2025-12-04", value=75_000_000.0))
    assert not any("Project value" in r for r in lead["reasons"])


def test_large_mixed_project_is_not_judged_by_small_words():
    assert one(value=75_000_000.0, descofwork="Interior improvements and roof")["job"] == "large_project"


def test_rental_window_length_and_ended_note():
    args = ("new_building", 225000, date(2026, 12, 4), CONFIG, TODAY, False)
    assert score.rental_estimate(*args)["rental_window"] == "2026-12-25 to 2027-05-14 (estimate)"
    old = score.rental_estimate("trade", 100, date(2026, 10, 1), CONFIG, TODAY, False)
    assert "may already be over" in old["rental_window"]


def test_estimate_parts_match_the_labelled_text(leads_for):
    [lead] = leads_for(permit("A", value=1_000_000.0))
    assert lead["rental_window"] == f"{lead['rental_start']} to {lead['rental_end']} (estimate)"
    assert lead["rental_units"] == f"{lead['units_low']}-{lead['units_high']} units (estimate)"


def homeowner(apno="H", **kw):
    return permit(apno, **{"applicant": "PAT SAMPLE", "licno": None, "property_class_code": "210", **kw})


def test_homeowner_is_marked_and_not_named(leads_for):
    [lead] = leads_for(homeowner())
    assert lead["homeowner"] and "PAT SAMPLE" not in str(lead)


def test_homeowner_with_contractor_keeps_site_without_the_name(leads_for):
    [lead] = leads_for(homeowner(), permit("C", aptype="REPAIR", value=5000.0, descofwork="Roof"))
    assert not lead["homeowner"] and lead["homeowner_name_withheld"]
    assert lead["contact"] == "EXAMPLE BUILDERS LLC" and "PAT SAMPLE" not in str(lead)


@pytest.mark.parametrize("change", [{"licno": "HIC1"}, {"applicant": "SAMPLE HOMES LLC"}, {"property_class_code": "482"}])
def test_not_a_homeowner(change):
    assert not score.is_homeowner(homeowner(**change), CONFIG)


def test_scores_stay_in_range_and_estimates_are_labelled(leads_for):
    leads = leads_for(permit("A", value=9e8, units_added=99.0, issued="2026-12-28",
                             descofwork="new construction foundation roof site work of new building"),
                      permit("B", stname="2 B", aptype="SIGN", property_class_code="210",
                             descofwork="interior only emergency repair in-kind legalize"))
    assert [x["score"] for x in leads] == [100, 0]
    assert all("(estimate)" in x["rental_window"] and "(estimate)" in x["rental_units"] for x in leads)
