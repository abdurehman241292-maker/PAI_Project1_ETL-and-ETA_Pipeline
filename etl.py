"""Extract World Bank indicators, validate, transform, and load CSV + SQLite."""
import argparse
from contextlib import closing
import sqlite3
import time
from pathlib import Path

import pandas as pd
import requests
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"


# ---------- CONFIG ----------
class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )
    world_bank_api_url: str = "https://api.worldbank.org/v2"
    start_year: int = Field(default=2000, ge=1960, le=2048)
    end_year: int = Field(default=2025, ge=1961, le=2049)
    request_timeout: int = Field(default=30, gt=0)
    max_attempts: int = Field(default=4, ge=1, le=10)

    @model_validator(mode="after")
    def check_years(self):
        if self.start_year >= self.end_year:
            raise ValueError("START_YEAR must be earlier than END_YEAR")
        return self


settings = Settings()
START, END = settings.start_year, settings.end_year
COUNTRIES = {
    "PAK": "Pakistan", "IND": "India", "BGD": "Bangladesh",
    "CHN": "China", "USA": "United States", "WLD": "World",
}
INDICATORS = {
    "NY.GDP.MKTP.CD": "gdp_nominal",
    "NY.GDP.MKTP.PP.CD": "gdp_ppp",
    "NY.GDP.MKTP.KD.ZG": "gdp_growth",
    "SP.POP.TOTL": "population",
    "SP.POP.GROW": "population_growth",
    "NY.GDP.PCAP.CD": "gdp_per_capita",
}
LEVELS = {"gdp_nominal", "gdp_ppp", "population", "gdp_per_capita"}
KEYS = ["country_code", "year", "indicator"]
BASE_COLUMNS = ["country_code", "country", "year", "gdp_growth",
                "gdp_nominal", "gdp_per_capita", "gdp_ppp",
                "population", "population_growth"]
RETRYABLE = {429, 500, 502, 503, 504}


# ---------- EXTRACT ----------
def request_page(session, url, params):
    """Retry rate limits, temporary server failures and network timeouts."""
    for attempt in range(1, settings.max_attempts + 1):
        delay = min(2 ** (attempt - 1), 30)
        try:
            response = session.get(url, params=params, timeout=settings.request_timeout)
            print(f"GET {response.url} -> HTTP {response.status_code}")
            if response.status_code not in RETRYABLE:
                response.raise_for_status()  # Other errors, e.g. 404: fail immediately.
                break
            if attempt == settings.max_attempts:
                response.raise_for_status()
            retry_after = response.headers.get("Retry-After", "")
            if retry_after.isdigit():
                delay = max(delay, min(int(retry_after), 60))
            print(f"Temporary HTTP {response.status_code}; retry in {delay}s.")
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt == settings.max_attempts:
                raise
            print(f"{type(exc).__name__}; retry in {delay}s.")
        time.sleep(delay)
    # HTTP 200 can still contain an API error message or malformed JSON.
    payload = response.json()
    if (not isinstance(payload, list) or len(payload) != 2
            or not isinstance(payload[0], dict) or "pages" not in payload[0]
            or not isinstance(payload[1], list)):
        raise RuntimeError("Unexpected World Bank response; no outputs overwritten.")
    return payload


def extract():
    rows = []
    countries = ";".join(COUNTRIES)
    with requests.Session() as session:
        for code, name in INDICATORS.items():
            url = f"{settings.world_bank_api_url.rstrip('/')}/country/{countries}/indicator/{code}"
            page = 1
            while True:
                params = {"format": "json", "per_page": 2000,
                          "date": f"{START}:{END}", "page": page}
                metadata, items = request_page(session, url, params)
                for item in items:
                    # Guard individual malformed items so validation handles them.
                    if not isinstance(item, dict):
                        rows.append({"indicator": name, "raw": repr(item)})
                        continue
                    country = item.get("country")
                    row = {
                        "country_code": item.get("countryiso3code"),
                        "country": country.get("value") if isinstance(country, dict) else None,
                        "indicator": name,
                        "year": item.get("date"),
                    }
                    if "value" in item:
                        row["value"] = item["value"]
                    rows.append(row)
                if page >= int(metadata["pages"]):
                    break
                page += 1
    print(f"Extracted raw indicator records: {len(rows)}")
    return rows


# ---------- VALIDATE ----------
class Record(BaseModel):
    country_code: str = Field(min_length=3, max_length=3)
    country: str = Field(min_length=1)
    indicator: str = Field(min_length=1)
    year: int = Field(ge=START, le=END)
    # Null is valid: the API may have no observation for a particular year.
    value: float | None = Field(allow_inf_nan=False)

    @field_validator("country_code", mode="before")
    @classmethod
    def normalize_code(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("country_code")
    @classmethod
    def check_code(cls, value):
        if value not in COUNTRIES:
            raise ValueError("country code is not in the selected economies")
        return value

    @field_validator("country", mode="before")
    @classmethod
    def clean_name(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("indicator")
    @classmethod
    def check_indicator(cls, value):
        if value not in INDICATORS.values():
            raise ValueError("unknown indicator")
        return value

    @model_validator(mode="after")
    def check_value(self):
        if self.value is not None and self.indicator in LEVELS and self.value <= 0:
            raise ValueError("level indicators must be positive")
        return self


def validate(rows, rejection_path=None):
    valid, rejected = [], []
    for row in rows:
        try:
            valid.append(Record.model_validate(row).model_dump())
        except ValidationError as exc:
            entry = dict(row) if isinstance(row, dict) else {"raw": repr(row)}
            entry["error"] = "; ".join(
                f"{'.'.join(map(str, error['loc'])) or 'record'}: {error['msg']}"
                for error in exc.errors(include_url=False)
            )
            rejected.append(entry)
    print(f"Validation: {len(rows)} received | {len(valid)} valid | {len(rejected)} rejected")
    if rejected:
        print("Example rejected record:", rejected[0])
    if rejection_path is not None:
        rejection_path.parent.mkdir(parents=True, exist_ok=True)
        columns = ["country_code", "country", "indicator", "year", "value", "error"]
        pd.DataFrame(rejected).reindex(columns=columns + [
            key for key in dict.fromkeys(k for r in rejected for k in r) if key not in columns
        ]).to_csv(rejection_path, index=False)
    return valid


def demo_rejection():
    """Clearly labeled synthetic demonstration, separate from live API output."""
    print("DEMO ONLY: deliberately invalid synthetic records (not fetched from World Bank).")
    rows = [
        {"country_code": "PAK", "country": "Pakistan", "indicator": "gdp_nominal",
         "year": START, "value": 1000000000},
        {"country_code": "PAK", "country": "Pakistan", "indicator": "population",
         "year": START - 1, "value": 1000000},
        {"country_code": "PAK", "country": "Pakistan", "indicator": "population",
         "year": START, "value": -100},
    ]
    validate(rows, DATA / "demo_rejected_records.csv")
    print(Record.model_json_schema()["properties"])
    print("Demo complete; main CSV and database unchanged.")


# ---------- TRANSFORM ----------
def transform(valid):
    if not valid:
        raise ValueError("No valid API records to transform.")
    df = pd.DataFrame(valid)
    print(f"Before cleaning (long format): {len(df)} rows")
    # Explicit numeric conversion and text standardization.
    df["country_code"] = df["country_code"].str.strip().str.upper()
    df["country"] = df["country_code"].map(COUNTRIES)
    df["year"] = pd.to_numeric(df["year"], errors="raise").astype("int64")
    df["value"] = pd.to_numeric(df["value"], errors="raise").astype("float64")
    print("Data types:", df.dtypes.astype(str).to_dict())
    print(f"Missing indicator values before cleaning: {df['value'].isna().sum()}")

    # A nonmissing observation wins over a duplicate null; for two nonmissing
    # duplicates, stable order keeps the first. No accidental averaging.
    df["_missing"] = df["value"].isna()
    before = len(df)
    df = (df.sort_values("_missing", kind="stable")
          .drop_duplicates(subset=KEYS, keep="first").drop(columns="_missing"))
    print(f"Duplicate indicator records removed: {before - len(df)}")
    print(f"After deduplication (long format): {len(df)} rows")

    # Determine cutoff using OBSERVED Pakistan nominal GDP, not estimates.
    observed = df[(df.country_code == "PAK") & (df.indicator == "gdp_nominal")
                  & df.value.notna()]
    if observed.empty:
        raise ValueError("Pakistan nominal GDP is unavailable; refusing to overwrite outputs.")
    last = int(observed.year.max())
    wide = df.pivot(index=["country_code", "year"], columns="indicator", values="value")
    wide = wide.reindex(columns=list(INDICATORS.values()))
    wide.columns.name = None
    print(f"After pivot (country-year format): {len(wide)} rows; pivot combines indicators, not deletions.")
    before = len(wide)
    wide = wide[wide.index.get_level_values("year") <= last]
    print(f"Country-year rows beyond latest observed Pakistan GDP year removed: {before - len(wide)}")

    # Reindex observed economies across annual years so interpolation is truly
    # annual; fill only gaps between existing values, never edge values.
    economies = sorted(wide.index.get_level_values("country_code").unique())
    full_index = pd.MultiIndex.from_product([economies, range(START, last + 1)],
                                            names=["country_code", "year"])
    before = len(wide)
    wide = wide.reindex(full_index)
    print(f"Added missing country-year grid positions: {len(wide) - before}")
    columns = list(INDICATORS.values())
    missing_before = int(wide[columns].isna().sum().sum())
    wide[columns] = wide.groupby(level="country_code")[columns].transform(
        lambda series: series.interpolate(method="linear", limit_area="inside")
    )
    missing_after = int(wide[columns].isna().sum().sum())
    print(f"Interior missing indicator values filled: {missing_before - missing_after}; remaining: {missing_after}")
    before = len(wide)
    wide = wide.dropna(how="all", subset=columns)
    print(f"Rows with all six indicators missing removed: {before - len(wide)}")
    df = wide.reset_index().sort_values(["country_code", "year"]).reset_index(drop=True)
    df["country"] = df["country_code"].map(COUNTRIES)
    df = df[BASE_COLUMNS].copy()

    # Compare consecutive calendar years only; do not silently forward-fill.
    consecutive = df.groupby("country_code")["year"].diff().eq(1)
    for source, target in [("gdp_nominal", "gdp_nominal_yoy"),
                           ("gdp_per_capita", "gdp_per_capita_growth")]:
        df[target] = df.groupby("country_code")[source].pct_change(fill_method=None).mul(100).where(consecutive)
    df["ppp_to_nominal_ratio"] = df["gdp_ppp"] / df["gdp_nominal"]
    assert not df.duplicated(["country_code", "year"]).any()
    print(f"Final cleaned country-year rows: {len(df)} | years {df.year.min()}-{df.year.max()}")
    print("Remaining nulls by column (first-year growth is expected):")
    print(df.isna().sum().to_string())
    return df


# ---------- LOAD ----------
def load(df, directory=DATA):
    directory.mkdir(parents=True, exist_ok=True)
    if df.empty or df.duplicated(["country_code", "year"]).any():
        raise ValueError("Cannot load empty or duplicate country-year data.")
    csv_path = directory / "worldbank_clean.csv"
    db_path = directory / "worldbank.db"
    csv_tmp = directory / "worldbank_clean.csv.tmp"
    db_tmp = directory / "worldbank.db.tmp"
    # Write fresh temporary files; failed extraction/validation won't touch old data.
    try:
        df.to_csv(csv_tmp, index=False, mode="w")
        with closing(sqlite3.connect(db_tmp)) as connection:
            with connection:
                df.to_sql("indicators", connection, if_exists="replace", index=False)
                connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS country_year ON indicators(country_code, year)")
        csv_tmp.replace(csv_path)
        db_tmp.replace(db_path)
    finally:
        csv_tmp.unlink(missing_ok=True)
        db_tmp.unlink(missing_ok=True)
    reloaded = pd.read_csv(csv_path)
    print(f"Reloaded CSV with read_csv: {len(reloaded)} rows; "
          f"duplicate country-year keys: {reloaded.duplicated(['country_code', 'year']).sum()}")
    print(f"Saved CSV and SQLite: {directory}")
    return reloaded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo-rejection", action="store_true")
    args = parser.parse_args()
    if args.demo_rejection:
        demo_rejection()
        return
    try:
        rows = extract()
        valid = validate(rows, DATA / "rejected_records.csv")
        df = transform(valid)
        load(df)
    except (requests.RequestException, ValueError, RuntimeError, KeyError, TypeError, OSError) as exc:
        raise SystemExit(f"ETL failed: {exc}. Check configuration or network and retry.") from None


if __name__ == "__main__":
    main()
