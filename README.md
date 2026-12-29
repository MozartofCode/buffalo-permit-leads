# Buffalo job sites

Finds Buffalo building sites likely to need portable toilets and shows you who to call first. It uses free public permit data from the City of Buffalo.

## Set up once

You need Python 3.12 or newer.

```bash
python3.12 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements.txt
```

## Get your leads

**1. Download the latest permits.** The first time takes 2 to 3 minutes, then seconds.

```bash
.venv/bin/python fetch.py
```

**2. Make the report.**

```bash
.venv/bin/python report.py
```

**3. Open `report.html`** in your browser. Pick a job to see who to call, how many toilets it may need, and why. The full list is also in `leads.csv` for Excel.

To see the top leads and their points in the terminal instead:

```bash
.venv/bin/python score.py --top 25
```

Once a month, run `fetch.py --full` to catch changes to older permits.

## Change the scoring

Edit `config.yaml`, then make the report again.

| To change | Edit |
|---|---|
| Points for each kind of job | `job_types` (first match wins) |
| Points for cost, new homes and recent permits | `value_boost`, `units_added_boost`, `recency_boost` |
| Words that add or remove points | `word_boost`, `penalties`, `ignore_phrases` |
| Points for busy addresses and big older projects | `other_permits_boost`, `older_project` |
| Work on existing houses | `occupied_home_penalty` |
| How homeowners are spotted | `homeowner` |
| Toilet counts and dates | `rental_estimate` |
| How far back to look | `window_days` |

The report groups scores as Call first (60+), Worth a call (40+), Maybe (20+) and Unlikely.

## Good to know

- **Scores are rules, not a forecast.** Toilet counts and dates are estimates. None of it has been tested against real rentals yet.
- **New buildings are found by their description**, because the city stopped using its new-building permit types. Some will be missed.
- **Demolitions rank low.** The city lists them only after the work is done.
- **Pending permits aren't included.**
- **A permit's cost can cover the whole project**, so each site uses its highest value, never the total.
- **Likely homeowners are left out.** This is a guess based on licence, name and property type. `report.py --include-homeowners` adds the sites without names.
- **Phone numbers come from the city's [contractor list](https://data.buffalony.gov/d/264u-ukjs).** Some contractors have none.
- **Removed permits stay in your copy.** `fetch.py` tells you about them.
- **Slow downloads?** Set a free Socrata app token as `SOCRATA_APP_TOKEN`. Don't save it in this folder.

## Terms of use

Not legal advice.

- The city marks the [permit](https://data.buffalony.gov/d/9p2d-f3yt), [contractor](https://data.buffalony.gov/d/264u-ukjs) and [neighborhood](https://data.buffalony.gov/d/ekfg-mtu8) data as public domain. No limit on commercial use was found in the permit or contractor data notes.
- The city doesn't guarantee the data is accurate or official. A draft of its open data policy allows free reuse, but the final version wasn't confirmed.
- **Still to check:** [Socrata's terms](http://www.socrata.com/terms-of-service) came back empty. Read them before selling this.
- Do Not Call and similar rules still apply. This tool never contacts anyone.
- The report and CSV contain names and phone numbers, so git ignores them.

## Tests

```bash
.venv/bin/python -m pytest -q
```
