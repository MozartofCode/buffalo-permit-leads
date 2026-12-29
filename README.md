# Buffalo permit leads

Downloads City of Buffalo building permits, finds job sites likely to need portable toilets, and writes a ranked lead list.

Scores come from fixed rules, not a trained forecast. Rental dates and unit counts are **estimates**. Neither has been tested against real rental orders yet.

## Setup

You need Python 3.12 or newer. Run these from the project folder:

```bash
python3.12 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements.txt
```

No API key is needed. If the city's API slows you down, get a free Socrata app token and set it as the `SOCRATA_APP_TOKEN` environment variable. Don't put it in any file here.

## The three commands

**1. Download permits** into `permits.db`:

```bash
.venv/bin/python fetch.py
```

The first run downloads the full history (about 280,000 permits, 2 to 3 minutes, 110 MB). Later runs take seconds and re-pull permits issued in the 60 days before your last run. Run `fetch.py --full` about once a month to catch edits to older permits.

**2. See the top leads** in the terminal, with reasons:

```bash
.venv/bin/python score.py --top 25
```

**3. Write the reports**, `leads.csv` and `report.html`:

```bash
.venv/bin/python report.py
```

`report.py` does its own scoring, so for a routine update you only need commands 1 and 3. Open `report.html` in any browser; it works offline except for the "Street map" links. It opens on scores of 20 or more, while the CSV has every lead.

Possible private homeowners are left out. `report.py --include-homeowners` lists those sites, marked and without names.

## Changing the scoring

Edit `config.yaml`, then run command 2 or 3 again. No code changes or new download needed.

| To change | Edit |
|---|---|
| Points for each kind of job, and the words that identify it | `job_types` |
| Points for value, housing units and recent permits | `value_boost`, `units_added_boost`, `recency_boost` |
| Words that add points | `word_boost` |
| Words that remove points | `penalties` |
| Words to ignore, such as "foundation to remain" | `ignore_phrases` |
| Penalty for work on existing houses | `occupied_home_penalty` |
| Points for several permits at one address | `other_permits_boost` |
| Points for big older projects that are still active | `older_project` |
| How homeowners are recognised | `homeowner` |
| Rental length and unit guesses | `rental_estimate` |
| How many days of permits to score | `window_days` |

- `job_types` is checked from top to bottom and the first match wins, so order matters.
- Final scores are limited to 0 to 100.
- Some tests check the rules in `config.yaml`, so a large change can make a test fail without anything being broken.

## What to know about the data

Counts were checked on 2026-12-28.

- **New buildings have no permit type of their own.** The city last used NEW COM in 2010 and NEW RESI in 2014. New buildings are found from the descriptions of GC and REP-PLANS permits, so some will be missed or mislabelled.
- **Demolition permits appear only after the work is finished**, so they score low.
- **Pending permits are not included.**
- **Project value can cover the whole project** and repeat across permits. Each lead uses the highest value at the address, never the sum.
- **Values can be missing or placeholders** such as $1, mostly on older permits.
- **Older big projects may already have a toilet supplier.** They are listed because new permits are still being issued there.
- **The homeowner check is a guess** based on licence, name and property type. It can miss homeowners or leave out a small contractor.
- **Removed permits stay in your copy.** `fetch.py` reports them and never deletes them.

### Contractor contacts

Business names and phone numbers come from the city's [Licensed Contractors](https://data.buffalony.gov/d/264u-ukjs) list, matched on licence number. About 97% of recent permits with a licence number matched. The list covers active licences only, has no email or street addresses, and some entries have no phone number.

## Terms of use

This is a summary of what was found, not legal advice.

- The [Permits](https://data.buffalony.gov/d/9p2d-f3yt), [Licensed Contractors](https://data.buffalony.gov/d/264u-ukjs) and [Neighborhoods](https://data.buffalony.gov/d/ekfg-mtu8) datasets are marked "Public Domain U.S. Government". No limit on commercial use was found in the licence or notes of the two datasets that supply the leads.
- The city gives no warranty that the data is accurate or complete, and says it is not the official record.
- A draft of the city's open data policy describes no restrictions on reuse. It could not be confirmed as the adopted version.
- **Still to check:** the portal links to [Socrata's terms of service](http://www.socrata.com/terms-of-service), which came back empty when checked. Read them in a browser before selling this commercially.
- Rules on calls, texts and emails, such as Do Not Call, apply separately. This tool sends no messages.

`leads.csv` and `report.html` contain names and phone numbers. Git ignores them, along with `permits.db`; share them with care.

## Tests

```bash
.venv/bin/python -m pytest -q
```

The tests use small made-up samples and need no internet connection.
