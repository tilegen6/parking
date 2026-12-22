# AI use log

## Assignment 2, 23 December 2026

**Tool:** Claude Opus 5.6 (Anthropic) in Claude Code. **Requested by:** Tilegen Tolegenuly.

**Key prompt, unchanged.** Two files were attached: the Assignment 1 report (PDF) and the Assignment 2 task (DOCX).

> сделай асик 2
> что бы по критериям было 100/100
> https://github.com/tilegen6/parking

In English: "Do assignment 2 so that it gets 100/100 by the criteria." Two later messages, "Отправить ветку" (send the branch) and "да / перепроверь и доделай все / чтобы по критериям было 100/100" (yes / recheck and finish everything / so that it gets 100/100 by the criteria), led to the pull request and the second check.

**What the AI did**

| Part | Files |
|---|---|
| Outbox, event key, barrier decision, migration 0016 and their tests | `cv/`, `backend/` in branch `pa2-outbox-poc` |
| Proof of concept and core flow, including the runs | `poc/` |
| Requirements, backlog, tests, risks, estimates, simulation | `docs/assignment-2/data/`, `estimate.py` |
| Report text, diagrams, decision records | `docs/assignment-2/report.md` |

**What was checked by running it**

- 254 backend tests (4 on PostgreSQL 16.2) and 152 recognition tests passed. Style and type checks passed.
- PoC: 60 runs, saved in `poc/delivery/results.json`. The criterion was committed in `04e9524`, the first results in `2c2b4b6`. All 60 runs were repeated after the correction below; the saved file (`cb6e5cc`) is from the second series.
- GitHub Actions found a fault in the AI-written outbox: the camera thread could lose the barrier answer. It was corrected in `98d5275` with three tests.
- Earlier trial runs were discarded because the Python environment was incomplete. They are not in the results.
- Second check: the business rules were compared with the code. BR-01 and BR-07 were corrected, and the table of 27 charges (AT-07) was added.
- Core flow: 12 of 12 steps, saved in `poc/core_flow/results.json`.

**What was not checked**

- Docker Compose was not started. GitHub Actions passed on this branch, but does not start the full stack.
- Effort, probabilities, impacts and ADR scores are AI proposals. The team has to review them.
- The full texts of the ISO standards and of ST RK 986 were not read. The legal reading needs the supervisor's confirmation.

**Team review:** not recorded yet. Each member adds a line here with the date, the part checked and what was changed.

## Earlier work

Assignment 1 refers to this file, but it was not in the repository before 23 December 2026. Prompts from that work are not reconstructed here.
