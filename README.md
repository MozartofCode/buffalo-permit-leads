# Buffalo job sites

Lists active Buffalo construction sites and who to call about portable toilets. Everything comes from free official records. Nothing is scored or estimated.

## Set up once

You need Python 3.12 or newer.

```bash
python3.12 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements.txt
```

## Get your leads

**1. Download the latest records.** The first time takes 2 to 3 minutes, then seconds.

```bash
.venv/bin/python fetch.py
```

**2. Make the report.**

```bash
.venv/bin/python report.py
```

**3. Open `report.html`** in your browser. Pick a site to see who to call and what the records say. The full list is also in `leads.csv` for Excel.

To see the list in the terminal instead:

```bash
.venv/bin/python leads.py --top 25
```

Once a month, run `fetch.py --full` to catch changes to older permits.

## Where it comes from

| What | Source |
|---|---|
| Address, permit cost, dates, work, applicant | [City permits](https://data.buffalony.gov/d/9p2d-f3yt) |
| Construction start and end dates for larger sites | [New York State stormwater filings](https://extapps.dec.ny.gov/fs/projects/constructionstormwater/NOISpreadsheets/), Erie County |
| Phone numbers | [City contractor licences](https://data.buffalony.gov/d/264u-ukjs), then the [state contractor registry](https://data.ny.gov/d/i4jv-zkey) |

## The order

1. Sites the state lists as active, with a filed end date that hasn't passed.
2. Sites with a city permit from the last 90 days, highest permit cost first.

You can change the 90 days in `config.yaml`.

## Good to know

- **No public record says how many toilets a site needs.** Ask how many workers will be there. The federal minimum is in [OSHA 1926.51](https://www.osha.gov/laws-regs/regulations/standardnumber/1926/1926.51).
- **State dates are the owner's plan** when they filed. They can change.
- **A permit's cost can cover the whole project**, so each site shows its highest permit, never the total.
- **State and city records are joined by street address.** Phone numbers from the state registry are joined by exact company name. A mismatch is possible.
- **Likely homeowners are left out**, based on licence, name and property type. This check can be wrong. `report.py --include-homeowners` adds the sites without names.
- **Removed permits stay in your copy.** `fetch.py` tells you about them.
- **Slow downloads?** Set a free Socrata app token as `SOCRATA_APP_TOKEN`. Don't save it in this folder.

## Terms of use

Not legal advice.

- The city marks the [permit](https://data.buffalony.gov/d/9p2d-f3yt), [contractor](https://data.buffalony.gov/d/264u-ukjs) and [neighborhood](https://data.buffalony.gov/d/ekfg-mtu8) data as public domain. No limit on commercial use was found in the permit or contractor data notes.
- The city doesn't guarantee the data is accurate or official. A draft of its open data policy allows free reuse, but the final version wasn't confirmed.
- **Still to check:** [Socrata's terms](http://www.socrata.com/terms-of-service) came back empty. Read them before selling this.
- No terms were found on the state's stormwater file page, and the state registry's terms weren't checked.
- Do Not Call and similar rules still apply. This tool never contacts anyone.
- The report and CSV contain names and phone numbers, so git ignores them.

## Tests

```bash
.venv/bin/python -m pytest -q
```
