"""Effort, load and risk figures for Sections 4, 8 and 9 (standard library only).

usage: python docs/assignment-2/estimate.py
"""

import csv
import json
import random
from pathlib import Path

DATA = Path(__file__).parent / "data"
BUDGET, RATE = 150, 2800  # hours, KZT per hour
# Middle of each step of the 1-5 probability scale
CHANCE = {1: 0.05, 2: 0.15, 3: 0.35, 4: 0.6, 5: 0.9}
RUNS, SEED = 100_000, 2026


def load(name: str) -> list[dict]:
    with open(DATA / name, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def pert(row: dict) -> float:
    return (int(row["low"]) + 4 * int(row["likely"]) + int(row["high"])) / 6


def percentile(values: list[float], share: float) -> float:
    return sorted(values)[int(share * len(values))]


def main() -> dict:
    items, risks = load("backlog.csv"), load("risks.csv")
    packages: dict[str, float] = {}
    weeks: dict[int, float] = {}
    people: dict[tuple[str, int], float] = {}
    for row in items:
        hours = pert(row)
        packages[row["package"]] = packages.get(row["package"], 0) + hours
        week = int(row["week"])
        weeks[week] = weeks.get(week, 0) + hours
        names = row["owner"].split(", ")
        if names == ["All"]:
            names = ["Tilegen", "Nursultan", "Akylbek"]
        for name in names:
            key = (name, week)
            people[key] = people.get(key, 0) + hours / len(names)

    done = sum(pert(r) for r in items if r["state"] == "Done")
    total = sum(packages.values())
    open_items = [r for r in items if r["state"] != "Done"]
    # A risk already treated by finished work (R-01) no longer delays the plan
    open_risks = [r for r in risks if r["id"] != "R-01"]
    delay = {r["id"]: CHANCE[int(r["probability"])] * int(r["delay_h"]) for r in risks}
    money = {r["id"]: CHANCE[int(r["probability"])] * int(r["cost_kzt"]) for r in risks}

    # Should items are dropped first when time runs short
    should = sum(pert(r) for r in open_items if r["priority"] == "Should")
    rng = random.Random(SEED)
    work, with_risks = [], []
    for _ in range(RUNS):
        hours = done + sum(
            rng.triangular(int(r["low"]), int(r["high"]), int(r["likely"]))
            for r in open_items
        )
        work.append(hours)
        with_risks.append(
            hours
            + sum(
                int(r["delay_h"])
                for r in open_risks
                if rng.random() < CHANCE[int(r["probability"])]
            )
        )
    return {
        "total_h": round(total, 1),
        "done_h": round(done, 1),
        "left_h": round(total - done, 1),
        "packages": {k: round(v, 1) for k, v in packages.items()},
        "weeks": {k: round(v, 1) for k, v in sorted(weeks.items())},
        "people": {f"{n} w{w}": round(h, 1) for (n, w), h in sorted(people.items())},
        "labour_kzt": BUDGET * RATE,
        "expected_delay_h": {k: round(v, 1) for k, v in delay.items()},
        "expected_delay_open_h": round(sum(delay[r["id"]] for r in open_risks), 1),
        "expected_cost_kzt": {k: round(v) for k, v in money.items() if v},
        "expected_cost_total_kzt": round(sum(money.values())),
        "work_p50_p80": [round(percentile(work, p)) for p in (0.5, 0.8)],
        "risk_p50_p80": [round(percentile(with_risks, p)) for p in (0.5, 0.8)],
        "chance_work_within_budget": round(sum(h <= BUDGET for h in work) / RUNS, 2),
        "chance_with_risks_within_budget": round(
            sum(h <= BUDGET for h in with_risks) / RUNS, 2
        ),
        "should_h": round(should, 1),
        "chance_with_risks_without_should": round(
            sum(h - should <= BUDGET for h in with_risks) / RUNS, 2
        ),
    }


if __name__ == "__main__":
    print(json.dumps(main(), indent=1))
