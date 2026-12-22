# PoC: event delivery that survives faults

Fixed before the measured runs. Links: risk R-01, ADR-001, ADR-002, requirements FR-09 and
FR-10, criterion S6 of Assignment 1.

**Question.** If the backend stops, an answer is lost or the recognition service itself is
killed, does each recognition event still end up stored exactly once, with the correct
session and charge?

**Success criterion** (every run, no averaging), for the outbox variant:

1. 0 of 20 events lost and 0 extra rows;
2. 10 of 10 visits with one session, the right status and the charge worked out by hand
   (`scenario.json`, 13,500 KZT in total);
3. 0 "open barrier" answers, because all 20 events are hours old when they are delivered.

**Variants.** `memory` is `BufferedBackendSink`, the queue in memory that the service used
before, one per camera. `outbox` is `OutboxSink`: SQLite on disk, one for the service, and an
`eventId` the backend stores under a unique constraint. Both talk to the same backend.

**Faults.** Real processes, killed without warning (`Popen.kill`).

| Fault | What happens |
|---|---|
| `outage` | The backend is killed; all 20 events happen; the backend starts again |
| `lost_answer` | The backend stores each event, but its first answer never arrives |
| `sender_crash` | As `outage`, and the sender is killed after 10 events and restarted |

A small proxy stands in for nginx: it answers 502 while the backend is down and drops answers
on request. Each run has its own database, copied from one migrated template.

**Input.** Synthetic: 10 visits of 10 to 600 minutes chosen at the edges of the tariff. No real
plates. Recognition itself is not part of this PoC.

## Run it

Needs Python 3.12 and a PostgreSQL 16 server whose role may create databases. Run from the
repository root. The databases are named `poc_*` and are dropped afterwards.

```bash
docker run -d --name poc-pg -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:16
python -m venv .venv-backend
.venv-backend/bin/pip install -r backend/requirements.txt
.venv-backend/bin/python poc/delivery/run_poc.py --runs 10 --check
```

On Windows use `.venv-backend/Scripts/python`. For another server set `POSTGRES_HOST`,
`POSTGRES_PORT`, `POSTGRES_USER` and `POSTGRES_PASSWORD`.
