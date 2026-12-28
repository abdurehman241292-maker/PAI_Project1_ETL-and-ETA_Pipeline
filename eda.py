"""Structured EDA using the cleaned CSV. Figures are saved to data/plots."""
import argparse
from pathlib import Path

import pandas as pd
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent
CSV = ROOT / "data" / "worldbank_clean.csv"
TARGET = 6e12
TARGET_YEAR = 2050


def load_csv():
    df = pd.read_csv(CSV)
    print(f"Reloaded CSV: {len(df)} rows, {df.shape[1]} columns")
    duplicates = df.duplicated(["country_code", "year"]).sum()
    print(f"Duplicate country-year keys: {duplicates}")
    if df.empty or duplicates:
        raise ValueError("CSV must be nonempty and have unique country-year records.")
    print("Missing values by column:\n" + df.isna().sum().to_string())
    return df.sort_values(["country_code", "year"])


def analyze(df, show=False):
    output = ROOT / "data" / "plots"
    output.mkdir(parents=True, exist_ok=True)

    def save_plot(ax, filename, ylabel=None):
        if ylabel:
            ax.set_ylabel(ylabel)
        ax.set_xlabel("Year" if filename != "07_scenarios.png" else "Scenario")
        ax.grid(axis="y", alpha=0.2)
        ax.figure.tight_layout()
        ax.figure.savefig(output / filename, dpi=150)
        if show:
            plt.show()
        plt.close(ax.figure)

    pak = df[df.country_code == "PAK"].set_index("year").sort_index()
    if pak.empty:
        raise ValueError("Pakistan rows are required for this EDA.")

    print("\nQ1. How have nominal GDP and population changed relative to the first shared year?")
    pair = pak[["gdp_nominal", "population"]].dropna()
    if not pair.empty:
        baseline = pair.iloc[0]
        indexed = pak[["gdp_nominal", "population"]].div(baseline).mul(100)
        print(f"Base year {pair.index[0]} = 100; latest shared year {pair.index[-1]}:")
        print((pair.iloc[-1].div(baseline).mul(100)).round(2).to_string())
        save_plot(indexed.plot(title=f"Pakistan: GDP vs population ({pair.index[0]} = 100)"),
                  "01_gdp_population_index.png", "Index")

    print("\nQ2. In how many years did real GDP growth fall below population growth?")
    growth = pak[["gdp_growth", "population_growth"]].dropna()
    below = growth[growth.gdp_growth < growth.population_growth]
    print(f"Real GDP growth below population growth: {len(below)} of {len(growth)} comparable years")
    print("Years:", list(below.index))
    ax = pak[["gdp_growth", "population_growth"]].plot(title="Pakistan: real GDP vs population growth")
    ax.axhline(0, color="black", linewidth=0.7)
    save_plot(ax, "02_growth_comparison.png", "Annual growth (%)")

    print("\nQ3. How different are nominal and PPP GDP?")
    pair = pak[["gdp_nominal", "gdp_ppp"]].dropna()
    if not pair.empty:
        last = pair.iloc[-1]
        print(f"PPP / nominal ratio ({pair.index[-1]}): {last.gdp_ppp / last.gdp_nominal:.2f}x")
    ax = (pak[["gdp_nominal", "gdp_ppp"]] / 1e9).rename(
        columns={"gdp_nominal": "Nominal (US$)", "gdp_ppp": "PPP (international $)"}
    ).plot(title="Pakistan: nominal vs PPP GDP")
    save_plot(ax, "03_nominal_ppp.png", "Billions (respective units)")

    print("\nQ4. How do economies compare in GDP per capita, growth and population?")
    latest = df[df.country_code != "WLD"].dropna(subset=["gdp_per_capita"])
    latest = latest.sort_values("year").groupby("country_code").tail(1)
    print(latest[["country", "year", "gdp_per_capita"]]
          .sort_values("gdp_per_capita", ascending=False).to_string(index=False))
    comparisons = [
        ("gdp_per_capita", "GDP per capita", "Current US$", "04_gdp_per_capita.png"),
        ("gdp_growth", "Real GDP growth", "Annual growth (%)", "05_real_growth.png"),
        ("population", "Population", "People", "06_population.png"),
    ]
    for col, title, units, filename in comparisons:
        ax = df.pivot(index="year", columns="country", values=col).plot(
            title=title, logy=(col != "gdp_growth")
        )
        save_plot(ax, filename, units)

    print("\nQ5. What constant nominal USD growth would reach $6T in 2050?")
    pair = pak[["gdp_nominal", "population"]].dropna()
    if pair.empty or int(pair.index[-1]) >= TARGET_YEAR:
        print("Insufficient shared GDP and population data for scenarios.")
        return
    last_year = int(pair.index[-1])
    gdp0, pop0 = pair.iloc[-1]
    years = TARGET_YEAR - last_year
    required = (TARGET / gdp0) ** (1 / years) - 1
    print(f"Base GDP ({last_year}): ${gdp0/1e9:.1f}B")
    print(f"Required annual nominal USD growth: {required*100:.2f}%")
    gdp_obs = pak["gdp_nominal"].loc[:last_year].dropna()
    if len(gdp_obs) >= 2:
        historical = (gdp0 / gdp_obs.iloc[0]) ** (1 / (last_year - int(gdp_obs.index[0]))) - 1
        print(f"Historical nominal CAGR ({gdp_obs.index[0]}-{last_year}): {historical*100:.2f}%")

    print("\nQ6. How do illustrative growth assumptions change outcomes?")
    rows = []
    for name, gdp_g, pop_g in [("Conservative", .05, .020),
                                ("Baseline", .07, .017), ("High", .10, .014)]:
        gdp50 = gdp0 * (1 + gdp_g) ** years
        pop50 = pop0 * (1 + pop_g) ** years
        rows.append({"Scenario": name, "GDP growth (%)": gdp_g*100,
                     "Population growth (%)": pop_g*100,
                     "GDP 2050 ($T)": gdp50/1e12, "Population 2050 (M)": pop50/1e6,
                     "GDP per capita 2050 ($)": gdp50/pop50,
                     "% of $6T target": gdp50/TARGET*100})
    result = pd.DataFrame(rows)
    print(result.round(2).to_string(index=False))
    print("These are constant-growth scenarios, not predictions or World Bank projections.")
    ax = result.set_index("Scenario")["GDP 2050 ($T)"].plot(
        kind="bar", color=["#16803c", "#22c55e", "#86efac"],
        title="Pakistan GDP in 2050 by scenario", rot=0
    )
    ax.axhline(6, color="red", linestyle="--", label="$6T target")
    ax.legend()
    save_plot(ax, "07_scenarios.png", "Nominal GDP (US$ trillion)")
    print(f"Plots saved to {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--show", action="store_true", help="Display plots as well as saving them")
    parser.add_argument("--from-year", type=int, help="Live pandas question: calculate mean growth from this year")
    args = parser.parse_args()
    df = load_csv()
    if args.from_year is not None:
        # A fresh filter and groupby, rather than a hard-coded answer.
        print(f"\nLive question: mean real GDP growth since {args.from_year}")
        print(df[df.year >= args.from_year].groupby("country")["gdp_growth"]
              .mean().sort_values(ascending=False).round(2).to_string())
    else:
        analyze(df, show=args.show)


if __name__ == "__main__":
    main()
