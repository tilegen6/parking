"""Check the planning data and build the report: report.md + data/*.csv -> report.pdf.

usage: python docs/assignment-2/build.py [--check] [--commit SHA] [--mermaid FILE]
                                         [--browser FILE] [--out FILE] [--week3]
--week3 builds the Week 3 checkpoint: Sections 1 to 5, AI use and references.
--check only validates links between requirements, items, tests and risks (no packages
needed). Building needs `pip install markdown`, mermaid.min.js (npm package `mermaid`) and
Chrome or Edge.
"""

import argparse
import html
import re
import subprocess
import tempfile
from pathlib import Path

import estimate

HERE = Path(__file__).resolve().parent
IDS = re.compile(r"N?FR-\d\d")


def expand(text: str) -> list[str]:
    """'FR-01 to FR-03, NFR-02' -> every ID in the range."""
    found: list[str] = []
    for part in text.split(","):
        ids = IDS.findall(part)
        if " to " in part and len(ids) == 2:
            kind, first = ids[0].rsplit("-", 1)
            last = ids[1].rsplit("-", 1)[1]
            found += [f"{kind}-{n:02}" for n in range(int(first), int(last) + 1)]
        else:
            found += ids
    return found


def check(reqs: list, items: list, tests: list, risks: list) -> None:
    known = {r["id"] for r in reqs}
    test_ids = {t["id"] for t in tests}
    by_id = {i["id"]: i for i in items}
    for rows in (reqs, items, tests, risks):
        ids = [r["id"] for r in rows]
        assert len(ids) == len(set(ids)), "duplicate ID"
    for row in [*items, *tests]:
        ids = expand(row["requirements"])
        assert ids and set(ids) <= known, f"{row['id']}: unknown requirement"
    for r in reqs:
        named = set(re.findall(r"AT-\d\d", r["tests"]))
        assert named and named <= test_ids, f"{r['id']}: no test"
        for t in tests:
            if t["id"] in named:
                assert r["id"] in expand(t["requirements"]), f"{t['id']} != {r['id']}"
        if r["priority"] == "Must" and r["status"] != "Built":
            assert any(
                r["id"] in expand(i["requirements"]) and i["state"] != "Done"
                for i in items
            ), f"{r['id']}: nothing planned"
    for i in items:
        for test in re.findall(r"AT-\d\d", i["acceptance"]):
            assert test in test_ids, f"{i['id']}: unknown {test}"
        for before in filter(None, i["depends_on"].split(", ")):
            assert int(by_id[before]["week"]) <= int(i["week"]), f"{i['id']}: order"
    print(f"{len(reqs)} requirements, {len(items)} items, {len(tests)} tests: links ok")


def table(head: list[str], rows: list[list[str]], css: str) -> str:
    def cells(tag: str, row: list[str]) -> str:
        return "".join(f"<{tag}>{html.escape(str(c))}</{tag}>" for c in row)

    body = "".join(f"<tr>{cells('td', r)}</tr>" for r in rows)
    return (
        f'<table class="{css}"><thead><tr>{cells("th", head)}</tr></thead>'
        f"<tbody>{body}</tbody></table>"
    )


def tables(reqs: list, items: list, tests: list, risks: list) -> dict[str, str]:
    figures = estimate.main()
    order = {"Must": 0, "Should": 1}
    items = sorted(items, key=lambda i: (int(i["week"]), order[i["priority"]], i["id"]))
    covering = {
        r["id"]: [i["id"] for i in items if r["id"] in expand(i["requirements"])]
        for r in reqs
    }
    budget = {
        "Integrity": ("36", "Nursultan"),
        "Delivery": ("20", "Tilegen, Nursultan"),
        "Data": ("24", "Tilegen, all label"),
        "Evaluation": ("24", "Tilegen, Nursultan"),
        "Operations": ("18", "Akylbek"),
        "Core flow": ("in others", "Tilegen, Akylbek"),
        "Operator view": ("8", "Nursultan"),
        "Release": ("10", "All"),
    }
    done = {
        p: sum(
            estimate.pert(i) for i in items if (i["package"], i["state"]) == (p, "Done")
        )
        for p in budget
    }
    packages = [
        [
            p,
            first,
            f"{figures['packages'][p]}",
            f"{done[p]:.1f}" if done[p] else "0",
            who,
        ]
        for p, (first, who) in budget.items()
    ]
    total = figures["total_h"]
    packages += [
        ["Reserve", "10", f"{estimate.BUDGET - total}", "0", "All"],
        ["Total", "150", f"{estimate.BUDGET}", f"{figures['done_h']}", ""],
    ]
    levels = [(15, "high"), (8, "medium"), (0, "low")]
    risk_rows = []
    for r in risks:
        score = int(r["probability"]) * int(r["impact"])
        level = next(name for least, name in levels if score >= least)
        cost = figures["expected_cost_kzt"].get(r["id"])
        effect = f"{figures['expected_delay_h'][r['id']]} h"
        effect += f"; {cost:,} KZT" if cost else ""
        risk_rows.append(
            [r["id"], r["type"], r["cause"], f"{r['event']}. {r['consequence']}"]
            + [f"{r['probability']} × {r['impact']} = {score} {level}", effect]
            + [r["owner"], r["response"], r["mitigation"]]
            + [r["contingency"], r["trigger"]]
        )
    return {
        "requirements": table(
            ["ID", "Priority", "Requirement", "Acceptance", "Criterion", "State"],
            [
                [r["id"], r["priority"], r["requirement"], r["acceptance"]]
                + [r["criterion"], r["status"]]
                for r in reqs
            ],
            "req",
        ),
        "backlog": table(
            ["ID", "Item", "Requirements", "Priority", "Acceptance"]
            + ["Hours", "Mean", "After", "Owner", "Week", "State"],
            [
                [i["id"], i["item"], i["requirements"], i["priority"], i["acceptance"]]
                + [f"{i['low']} / {i['likely']} / {i['high']}"]
                + [f"{estimate.pert(i):.1f}", i["depends_on"] or "none"]
                + [i["owner"], i["week"], i["state"]]
                for i in items
            ],
            "log",
        ),
        "tests": table(
            ["ID", "Requirements", "Scenario", "Input or conditions", "Expected result"]
            + ["Level", "Evidence", "State"],
            [list(t.values()) for t in tests],
            "tst",
        ),
        "trace": table(
            ["Requirement", "Criterion", "Component", "Backlog items", "Tests"],
            [
                [r["id"], r["criterion"], r["component"]]
                + [", ".join(covering[r["id"]]) or "none: built before"]
                + [r["tests"]]
                for r in reqs
            ],
            "trc",
        ),
        "risks": table(
            ["ID", "Type", "Cause", "Event and consequence", "Rating", "Expected loss"]
            + ["Owner", "Response", "Mitigation", "Contingency", "Trigger"],
            risk_rows,
            "rsk",
        ),
        "packages": table(
            ["Package", "Assignment 1, h", "Now, h", "Of these done, h", "Lead"],
            packages,
            "pkg",
        ),
        "p_risk": f"{figures['chance_with_risks_within_budget']:.0%}",
        "p_should": f"{figures['chance_with_risks_without_should']:.0%}",
    }


CSS = """
@page{size:A4;margin:16mm 16mm 17mm;@bottom-right{content:counter(page);font:8pt Arial}}
@page wide{size:A4 landscape;margin:13mm 13mm 15mm}
body{font:10pt/1.42 "Segoe UI",Arial,sans-serif;color:#1b1f24;margin:0}
h1{font-size:21pt;margin:0;color:#123a5e}.sub{font-size:13pt;margin:2pt 0 12pt;color:#555}
h2{font-size:15pt;color:#123a5e;margin:18pt 0 6pt;border-bottom:1.2pt solid #123a5e}
h3{font-size:11.5pt;color:#123a5e;margin:13pt 0 4pt}h2,h3{break-after:avoid}
p,ul,ol{margin:5pt 0}li{margin:2pt 0}a{color:#0b5394;overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%;margin:6pt 0 9pt;font-size:8.8pt;line-height:1.32}
th,td{border:.6pt solid #b9c2cc;padding:3pt 5pt;text-align:left;vertical-align:top}
th{background:#e6edf4}tr{break-inside:avoid}thead{display:table-header-group}
code{font:8.6pt Consolas,monospace;background:#f1f3f5;padding:0 2pt;overflow-wrap:anywhere}
pre{background:#f1f3f5;padding:6pt;white-space:pre-wrap;break-inside:avoid}
.wide{page:wide}.wide table{font-size:7.9pt;line-height:1.26}
.id,.wide td:first-child{white-space:nowrap}
.log td:nth-child(6){white-space:nowrap}
.mermaid{break-inside:avoid;text-align:center;margin:8pt 0}
.mermaid svg{max-width:100%;max-height:205mm;height:auto}
.rsk{table-layout:fixed}.rsk td,.tst td{overflow-wrap:anywhere}
.rsk th:nth-child(1){width:4%}.rsk th:nth-child(2){width:6.5%}
.rsk th:nth-child(5){width:7%}.rsk th:nth-child(6){width:7.5%}
.rsk th:nth-child(7){width:6.5%}.rsk th:nth-child(8){width:6%}
.pkg tr:last-child{font-weight:600}
"""
STYLES = """
classDef person fill:#fff,stroke:#123a5e,color:#1b1f24
classDef sys fill:#dbe8f5,stroke:#123a5e,color:#1b1f24
classDef new fill:#d9f0dd,stroke:#1e7a34,stroke-width:2px,color:#1b1f24
classDef ext fill:#eceff1,stroke:#78838e,color:#1b1f24
classDef plan fill:#fff,stroke:#78838e,stroke-dasharray:4 3,color:#1b1f24
"""


def build(args: argparse.Namespace, parts: dict[str, str]) -> None:
    import markdown

    text = (HERE / "report.md").read_text(encoding="utf-8")
    if args.week3:
        start, end = text.index("## 6. Architecture"), text.index("## 13. AI Use")
        text = text[:start] + text[end:]
        text = text.replace("Design\n", "Design. Week 3 checkpoint\n", 1)
        text = text.replace("Section 9.4", "Section 9.4 of the full report")
    for key, value in {**parts, "commit": args.commit}.items():
        text = text.replace("{{" + key + "}}", value)
    assert "{{" not in text, "unknown placeholder"
    charts: list[str] = []

    def keep(match: re.Match) -> str:
        source = match.group(1)
        if source.startswith("flowchart"):
            source += STYLES
        charts.append(f'<pre class="mermaid">{html.escape(source)}</pre>')
        return f"CHART{len(charts) - 1}CHART"

    text = re.sub(r"```mermaid\n(.*?)```", keep, text, flags=re.S)
    page = markdown.markdown(text, extensions=["tables", "fenced_code", "md_in_html"])
    page = re.sub(r"<p>CHART(\d+)CHART</p>", lambda m: charts[int(m.group(1))], page)
    page = re.sub(r"<td>((?:BR|PC|SP)-\d\d)</td>", r'<td class="id">\1</td>', page)
    setup = (
        "mermaid.initialize({startOnLoad:true,theme:'neutral',securityLevel:'loose',"
        "themeVariables:{critBkgColor:'#f6c9c5',critBorderColor:'#b3261e',"
        "todayLineColor:'transparent'},"
        "flowchart:{htmlLabels:true},gantt:{useWidth:1000,fontSize:12}})"
    )
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        source = Path(folder) / "report.html"
        source.write_text(
            '<!doctype html><html lang="en"><meta charset="utf-8">'
            f"<title>Assignment 2: Smart Parking ANPR</title><style>{CSS}</style>"
            f"<body>{page}<script>{args.mermaid.read_text(encoding='utf-8')}</script>"
            f"<script>{setup}</script>",
            encoding="utf-8",
        )
        subprocess.run(
            [args.browser, "--headless=new", "--disable-gpu", "--no-first-run"]
            + [f"--user-data-dir={folder}/profile", "--virtual-time-budget=20000"]
            + ["--no-pdf-header-footer", f"--print-to-pdf={args.out.resolve()}"]
            + [source.as_uri()],
            check=True,
            timeout=90,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    assert args.out.exists(), "the browser wrote no PDF"
    print(args.out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--week3", action="store_true")
    parser.add_argument("--commit", default="local")
    parser.add_argument("--mermaid", type=Path)
    parser.add_argument("--browser")
    parser.add_argument("--out", type=Path, default=HERE / "report.pdf")
    args = parser.parse_args()
    data = [estimate.load(f"{n}.csv") for n in ("requirements", "backlog", "tests")]
    reqs, items, tests = data
    risks = estimate.load("risks.csv")
    check(reqs, items, tests, risks)
    if not args.check:
        build(args, tables(reqs, items, tests, risks))


if __name__ == "__main__":
    main()
