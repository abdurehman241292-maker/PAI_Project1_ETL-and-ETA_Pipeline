# Pakistan in 2050 — ETL & EDA

A Python data engineering and exploratory analysis project using six World Bank economic and population indicators for Pakistan, India, Bangladesh, China, the United States, and the World aggregate. It includes a CSV, SQLite database, seven EDA plots and an interactive static dashboard.

## Repository layout

```text
pakistan-2050/
├── .env.example
├── .gitignore
├── requirements.txt
├── etl.py                 # API, configuration, validation, transformation, load
├── eda.py                 # CSV reload, EDA, live filter/groupby, plots
├── export_json.py          # CSV to dashboard JSON
├── README.md
├── tests/
│   └── test_pipeline.py    # Offline tests for retry, rejection, cleaning, re-run
├── data/
│   ├── worldbank_clean.csv # Bundled user-provided cleaned snapshot
│   └── worldbank.db        # Rebuilt SQLite copy of that snapshot
└── site/
    ├── index.html
    ├── style.css
    ├── app.js
    └── data.json           # Exported from the bundled CSV
```

A live ETL run also produces `data/rejected_records.csv` (headers only if nothing is rejected). The clearly labeled synthetic demo creates a separate ignored `data/demo_rejected_records.csv`. EDA creates `data/plots/`, ignored by Git.

## 1. Setup (Windows Command Prompt)

Open the extracted project folder in VS Code. Open a **Command Prompt** terminal in its root, then run the commands individually:

```bat
py -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
copy .env.example .env
```

Python 3.10+ is required (3.11/3.12 recommended). The template's defaults request 2000–2025. `pydantic-settings` loads and validates values from the local `.env`. The real `.env` is ignored by Git, and the safe template is committed.

The World Bank Indicators API is public and does not require an API key: https://datahelpdesk.worldbank.org/knowledgebase/articles/889392. Do not invent a fake key. If your course explicitly requires an authenticated API, confirm that World Bank is acceptable with your instructor before submission.

## 2. Live extraction and ETL

An Internet connection is required:

```bat
python etl.py
```

Example endpoint structure:

```text
https://api.worldbank.org/v2/country/PAK;IND;BGD;CHN;USA;WLD/indicator/NY.GDP.MKTP.CD
```

- The country path uses ISO3 identifiers (WLD is the World aggregate).
- The indicator path specifies the data series, e.g. NY.GDP.MKTP.CD for nominal GDP.
- `format=json` selects JSON, `date=2000:2025` sets an inclusive year range, `per_page=2000` requests up to 2,000 items per response, and `page=1` selects the first page. Subsequent pages are fetched when API metadata says more exist.
- HTTP 200 means the HTTP request succeeded; the JSON shape is also checked.
- HTTP 429 (rate limit), 500/502/503/504 (temporary server/gateway errors) and connection/timeouts trigger bounded retries. Backoff avoids rapid repeated requests; numeric Retry-After is honored with a cap. Other HTTP errors such as 404 are raised immediately.
- If a request ultimately fails, no new clean CSV/SQLite data is written.

The raw indicator records are a *long* table, whereas final observations are one row per country and year. With six indicators, six economies and 26 years, up to 936 indicator records correspond to 156 country-year rows; this is not a claim that 780 bad rows were removed. Use the actual terminal counts from your live run.

## 3. Validation demo

```bat
python etl.py --demo-rejection
```

This explicitly synthetic (not API-sourced) example uses one valid record and two invalid records. One violates the `year` lower bound; another violates the positive-population rule. The demo prints the Pydantic schema and rejected records. Open the separate demo rejection CSV to show errors. It does not overwrite the main dataset.

The actual pipeline validates every API record independently. `Record` uses Field length and year range constraints, a finite numeric value or null, allowed country/indicator checks, and positive level indicators. `ValidationError` is caught per record, so bad rows are rejected rather than crashing the whole run. Negative GDP growth is allowed because economies can contract.

## 4. Cleaning and CSV loading

`transform()` prints counts before and after cleaning:
1. Standardize country codes and names; convert year/value to numeric types.
2. Remove duplicates by country-year-indicator, preferring nonmissing observations. If conflicting nonmissing values exist, keep the first; they are not averaged.
3. Pivot long indicator rows into country-year rows.
4. Keep years up to the last **observed** Pakistan nominal GDP.
5. Align calendar years and interpolate only interior gaps within each economy; do not extrapolate. Drop rows where all six core indicators remain missing. Report remaining null values rather than inventing data.
6. Compute year-on-year nominal GDP growth, GDP-per-capita growth and PPP/nominal ratio. First-year growth has no previous year and is null.

`load()` writes `to_csv(index=False, mode="w")` and replaces the SQLite table with a unique country-year index. The pandas index is not a meaningful column; index=False avoids creating an extra column on reload. Re-running replaces rather than appends.

Run the following twice, checking the printed counts and duplicate count (the World Bank may revise observations between calls):

```bat
python etl.py
python etl.py
```

## 5. Structured EDA and live pandas question

```bat
python eda.py
python eda.py --show
python eda.py --from-year 2015
```

The first command saves seven figures to `data/plots/` and prints answers to six EDA questions. The second also opens the plots (close a plot to continue). The third reloads the CSV, filters rows from a chosen year and groups by economy to compute mean real GDP growth. Change 2015 to 2010 or any requested year for a new answer.

Another live question can be answered at the Python prompt:

```python
import pandas as pd
df = pd.read_csv("data/worldbank_clean.csv")
pak = df[df["country_code"] == "PAK"]
print(pak.loc[pak["gdp_growth"] < pak["population_growth"], ["year", "gdp_growth", "population_growth"]])
print(df.groupby("country")["gdp_per_capita"].mean().sort_values(ascending=False))
```

### Findings from the bundled snapshot (not newly fetched)

- 156 country-year rows, 12 columns, 0 duplicate keys.
- Pakistan's real GDP growth was below population growth in 4 of 26 comparable years (2008, 2010, 2020, 2023). Plot 02 shows the comparison.
- In the snapshot's 2025 data, PPP GDP / nominal GDP is about 4.11. The numerator is current international dollars; the denominator is current US dollars.
- Starting from about US$408.6B in the supplied 2025 snapshot, reaching US$6T in 2050 requires approximately 11.35% constant annual nominal US-dollar GDP growth.
- The 5%, 7%, and 10% GDP growth scenarios are hypothetical compound-growth calculations, not forecasts. Population growth is also an assumption.

Always use the figures printed from the latest successful ETL run in a viva; values can change after a refresh.

## 6. Launch dashboard

After the ETL refresh:

```bat
python export_json.py
python -m http.server 8000 --directory site
```

Open http://localhost:8000/ in your browser. Press Ctrl+C in the terminal to stop the server. Do not double-click index.html because browsers may block fetching local JSON. Chart.js and the Inter font use external CDNs, so Internet access is needed for the original dashboard. The saved CSV and Python EDA still work offline once dependencies are installed.

## 7. Verification

```bat
python -m unittest discover -s tests -v
```

The tests use simulated HTTP responses and synthetic records, not the live API. They cover 429/500 retry, persistent 500, network errors, 404, pagination, malformed response, bad-record rejection, interpolation, duplicate removal, and CSV/SQLite idempotence. The bundled snapshot has been checked for CSV/SQLite/JSON agreement. A live API run on your laptop is still required for the viva.

## 8. Push to a new GitHub repository

Create an empty repository on GitHub, then in the project root:

```bat
git init
git add .
git status
git commit -m "Add World Bank ETL and structured EDA project"
git branch -M main
git remote add origin YOUR_REPOSITORY_URL
git push -u origin main
```

Before committing, confirm `.env` and `.venv` do not appear in `git status`. Replace YOUR_REPOSITORY_URL with your repository's actual HTTPS URL. If working in a group, let each member genuinely review, test and commit their contribution.

## Data and methodology

Indicators: nominal GDP (NY.GDP.MKTP.CD), GDP PPP (NY.GDP.MKTP.PP.CD), real GDP growth (NY.GDP.MKTP.KD.ZG), population (SP.POP.TOTL), population growth (SP.POP.GROW), GDP per capita (NY.GDP.PCAP.CD).

Data source: World Bank Open Data / Indicators API v2. API documentation: https://datahelpdesk.worldbank.org/knowledgebase/articles/889392 and https://datahelpdesk.worldbank.org/knowledgebase/articles/898599-indicator-api-queries.

The bundled data is the user's previous cleaned snapshot. No source date or live API response has been invented. Interior interpolation is an analytical cleaning choice, not newly observed World Bank data. The World aggregate includes the selected countries; it is not an independent peer country.
