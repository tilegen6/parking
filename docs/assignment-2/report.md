# Assignment 2: Project Plan, Requirements and Design

<p class="sub">Smart Parking ANPR</p>

| Item | Details |
|---|---|
| Team | Tilegen Tolegenuly, Nursultan Meirambekov, Akylbek Sabyrzhan |
| Group | SE-2424, 3rd year |
| Instructor | Gulnaz Zunimova |
| Project supervisor | Aigerim Kydyrbekova |
| Repository | <https://github.com/tilegen6/parking> |
| Task board | <https://meirambekovn.youtrack.cloud/issues> |
| Version described | Branch `pa2-outbox-poc`, commit `{{commit}}` |
| Input from Assignment 1 | Problem, objectives, baseline B0 to B3, scope, MVP, success criteria S1 to S12 |

**Summary.** Assignment 1 set the goal: turn uncertain plate readings into correct parking sessions and charges. This report makes that goal buildable. It specifies 23 requirements, 26 backlog items and 24 acceptance tests, and explains the architecture with three decision records.

The riskiest technical part was event delivery, so we tested it first. In 30 fault runs on PostgreSQL 16, the new design lost no event and produced no wrong visit. The previous design lost 10 of 20 events whenever the recognition service was killed. A thin version of the core workflow already runs from synthetic video to a paid, closed session.

The remaining work is estimated at 109 of the 150 hours. The largest open risk is permission to record at the site, and Section 9.4 gives the plan if it does not arrive.

## 1. Changes since Assignment 1

The aim, scope, MVP and success criteria are unchanged. Only these points affect the design.

| Change | Why | Effect |
|---|---|---|
| Events get a key and wait on disk | S6 could not be met with a queue in memory | ADR-001, ADR-002, migration 0016 |
| Real personal data stays on a computer in Kazakhstan | Article 12 of the Law on Personal Data [1] requires storage in the country | The rented server is used only with synthetic data |
| Photos must not be public | Review of the code showed that the photo bucket allows anonymous reading | NFR-08, ADR-003, item SP-05 |
| Requirement list version 1.0 replaces the draft of October 2026 (0.1) | The draft had no privacy or missed-exit requirements | FR-01 to FR-12 keep their numbers and subject. NFR-07 to NFR-09 have new meanings |
| The prior-work boundary is now commit `4ffd944` | The repository history was rewritten on 23 December 2026, so `e394900` no longer exists | Tag `prob-period-1` still marks the same point |

**What counts as new here.** We offer the commits of branch `pa2-outbox-poc` that follow `5d49096`. The eight commits from `bef7e93` to `5d49096` were published on 23 December 2026. Their Git dates (25 October to 13 December) were assigned at publication and do not show when the work was done.

## 2. Software requirements specification

### 2.1 Business rules

The values below are the current settings of the backend. The site can change them.

| ID | Rule |
|---|---|
| BR-01 | Repeated entry readings within 10 min of the first one move the start of the session to the last reading, so the driver does not pay for waiting outside. This stops once a debt is known. |
| BR-02 | A plate has at most one active session at a gate. |
| BR-03 | Charge = started hours after the free period × hourly price, up to a daily limit. |
| BR-04 | Free list: no charge. Time-limited list: no charge until the stated time, then BR-03. Denied list: no entry, and the operator is alerted. |
| BR-05 | Exit is allowed only when nothing is due. |
| BR-06 | A reading is doubtful if its confidence is below 0.85, its format is unknown or ambiguous, its direction is unknown, or it differs by one character from an active plate. |
| BR-07 | A new entry more than 60 min after the last sighting means that the exit was missed. The old session goes to review, or stays unpaid if its debt is already known. |
| BR-08 | An event that is repeated or older than 30 s changes the records but never opens the barrier. |
| BR-09 | An exit earlier than its entry is a clock error and goes to review. |
| BR-10 | An operator's correction is recorded with the user's name. The original OCR text is kept. |

### 2.2 Security and privacy constraints

| ID | Constraint | Source |
|---|---|---|
| PC-01 | No recording at the site before its written permission. | Assignment 1, 1.6; Law, Art. 7 and 8 |
| PC-02 | Plate texts and photos are stored in a database in Kazakhstan. No cloud OCR. | Law, Art. 12 |
| PC-03 | Unauthorised access to personal data is prevented and can be noticed. | Law, Art. 22 |
| PC-04 | Personal data is destroyed when its storage period ends. We propose 30 days; the site has not confirmed it. | Law, Art. 12 and 18 |
| PC-05 | Secrets come only from the environment. The backend does not start with a short signing key. | Assignment 1, 3.2 |

<div class="wide" markdown="1">

### 2.3 Functional and non-functional requirements

"Must" items belong to the MVP. "Criterion" is the success criterion of Assignment 1. "State" describes the code on 23 December 2026.

{{requirements}}

## 3. Backlog, acceptance tests and traceability

### 3.1 Product backlog

Hours are a three-point estimate (low / likely / high). "Mean" is (low + 4 × likely + high) / 6. Items are ordered by week and then by priority. The same data is in `data/backlog.csv`. On the task board, SP-01 to SP-26 are PARK-181 to PARK-206 in the same order, with owner, priority and state.

{{backlog}}

### 3.2 Acceptance tests

{{tests}}

### 3.3 Traceability

The table is generated from the three lists above. The build stops if a requirement has no test, a Must requirement that is not built has no open item, or an item depends on later work.

{{trace}}

</div>

<div class="wide" markdown="1">

## 4. Risk register

### 4.1 Scales and method

| Score | Probability until week 10 | Value used | Impact on hours or goals |
|---|---|---|---|
| 1 | up to 10% | 5% | Under 1 h |
| 2 | 10 to 20% | 15% | 1 to 2 h, no goal affected |
| 3 | 20 to 50% | 35% | 3 to 5 h, or one Should item lost |
| 4 | 50 to 70% | 60% | 6 to 10 h, or one success criterion missed |
| 5 | over 70% | 90% | Over 10 h, a legal breach, or a core criterion missed |

Rating = probability × impact: 15 or more is high, 8 to 14 medium, under 8 low. The scores are the team's judgement, because we have no history of similar projects. Expected delay is the probability value × hours lost. Expected cost is the probability value × cost.

### 4.2 Register

Response: "Reduce" lowers the probability or impact, "Avoid" removes the cause for this project, "Accept" keeps the risk and watches the trigger.

{{risks}}

</div>

### 4.3 What the numbers say

**After the PoC, R-01 falls from 4 × 5 = 20 to 1 × 5 = 5.** The register shows the score before the PoC. The PoC also revealed R-11, which was not on the first list.

**Time.** The open risks add an expected 19.5 h. We simulated the plan 100,000 times: triangular effort for each item, and each risk occurring or not.

| Case | Middle result | 80% of runs under | Chance to stay within 150 h |
|---|---|---|---|
| Work only | 134 h | 138 h | over 99% |
| Work and risks | 153 h | 163 h | {{p_risk}} |
| Work and risks, without the three Should items | 142 h | 152 h | {{p_should}} |

The plan fits only if few risks occur. The response is therefore decided now: if the reserve is used up, SP-06, SP-10 and SP-11 are dropped first (10.7 h). The model treats risks as independent, which is probably too kind.

**Money.** Two amounts can be defended.

- **R-04:** a fine for a small business is 60 MCI [3]. At 4,693 KZT per MCI from January 2027 [2], that is 281,580 KZT, or an expected 98,553 KZT. It would fall on the site owner. Whether this article applies needs a lawyer's opinion.
- **R-07:** assuming 3,000 visits a month, 2% wrong charges and 1,000 KZT each, a one-month pilot would lose 60,000 KZT, or an expected 21,000 KZT. The 2% is an assumption until S10 is measured.

With R-08 (5,400 KZT) the expected total is about 125,000 KZT. R-02, R-03, R-05, R-06, R-09 and R-11 are given in hours, because we have no price for a missed criterion.

## 5. Evaluation protocol

The protocol is fixed before any site data is collected. A later change is recorded with its reason and date.

### 5.1 Data

| Step | Rule |
|---|---|
| Source | One entry and one exit camera, recorded with written permission. No public release. |
| Size | 350 passages: 50 for settings (validation) and 300 for the test, at least 75 of those at night. |
| Provenance | For each file: camera, date and time, light, weather, permission number, SHA-256 checksum. |
| Labels | Two people label each plate without seeing the other's label or the OCR result. A third settles differences. We report the share of agreement. |
| Split | By vehicle, before the first run. No plate appears in both sets. |
| Storage | On an encrypted team computer in Kazakhstan. The repository holds only checksums and results without plates. |

### 5.2 Preventing leakage

1. The threshold (0.85) and the voting window (3 s) may be changed only on validation data.
2. The settings file and model versions are then committed and tagged `eval-freeze`.
3. The test set is run once per version after that tag. A repeat after a bug fix is reported as a repeat.
4. The frame for B0 and B1 is the one nearest the middle of the event, chosen by code.

### 5.3 Measures

| Measure | Definition | Interval |
|---|---|---|
| Exact match (S3) | Passages read fully correctly / all passages | Wilson, 95% |
| False accept (S4) | Wrong plates accepted / all accepted | Wilson, 95% |
| Coverage (S5) | Accepted / all passages | Wilson, 95% |
| Wrong outcome (S10) | Visits with a wrong session or charge / all complete visits | Bootstrap by vehicle, 95% |
| B0 to B3 compared | Difference on the same passages or visits | Paired bootstrap by vehicle, 95% |

An unreadable plate stays in the set and counts against exact match and coverage. S3 to S5 are met when the measured value reaches the target. The interval is reported beside it, as explained in Assignment 1.

### 5.4 Procedure for each success criterion

| Criterion | Conditions and data | Threshold | Evidence | Test |
|---|---|---|---|---|
| S1 | PostgreSQL 16; 20 parallel entries, 10 repeats in 30 s | 0 extra sessions | CI log | AT-03, AT-04 |
| S2 | At least 20 amounts worked out by hand by two members | 100% equal | Table and CI log | AT-07 |
| S3 to S5 | 300 test passages; B0, B1, B2 | 90%, 1%, 80% | Result files, error list | AT-17 |
| S6 | 20 events per run; backend killed, answers lost, sender killed; 10 runs each | 0 lost, 0 extra, 0 wrong | `poc/delivery/results.json` | AT-14 |
| S7 | Every endpoint that changes data, 3 roles and no sign-in | 100% refused as required | Matrix in CI | AT-02, AT-10, AT-22 |
| S8 | 4 vCPU, 8 GB, synthetic data; 5 requests/s, 10 min | 95th percentile 500 ms | Raw timings | AT-18 |
| S9 | New machine, another member, 100 events with photos | 60 min, equal counts | Signed log | AT-20, AT-21 |
| S10 | All complete visits; B0 and B3 | B3 lower than B0 | Result files | AT-17 |
| S11 | 20 sessions drawn by a fixed random seed | 20 of 20 | Checklist | AT-06 |
| S12 | At least 10 scripted cases | 100% to the operator | CI log | AT-05 |

## 6. Architecture

The views follow the C4 levels: system context, containers and components. A sequence view, a data view and a deployment view answer questions that those levels leave open. Solid parts exist in the code. Dashed parts are planned or simulated.

### 6.1 Context: who uses the system

```mermaid
flowchart LR
  driver(["Driver"]):::person
  operator(["Parking operator"]):::person
  admin(["Site administrator"]):::person
  engineer(["Maintenance engineer"]):::person
  sys["<b>Smart Parking ANPR</b><br/>turns plate readings into<br/>sessions, charges and decisions"]:::sys
  cam["Hikvision cameras<br/>video or plate events"]:::ext
  kaspi["Payment provider<br/>simulated"]:::plan
  gate["Barrier controller<br/>decision is recorded only"]:::plan
  cam -->|"video, events"| sys
  operator -->|"reviews doubtful plates"| sys
  admin -->|"tariffs, lists, roles"| sys
  engineer -->|"health, restore"| sys
  driver -->|"pays"| kaspi
  sys <-->|"payment, confirmation"| kaspi
  sys -.->|"open / deny / none"| gate
```

### 6.2 Containers: what runs, and how the parts talk

```mermaid
flowchart TB
  cam["Cameras"]:::ext
  subgraph S["Smart Parking ANPR"]
    cv["<b>Recognition service</b><br/>Python, OpenCV, ONNX<br/>detect, read, check format, vote"]:::sys
    box[("<b>Outbox</b><br/>SQLite file<br/>events not yet delivered")]:::new
    api["<b>Backend API</b><br/>FastAPI<br/>rules, charges, roles, audit"]:::sys
    ui["<b>Operator interface</b><br/>React"]:::sys
    db[("<b>PostgreSQL 16</b><br/>events, sessions,<br/>payments, audit")]:::sys
    st[("<b>MinIO</b><br/>photos")]:::sys
  end
  user(["Operator,<br/>administrator"]):::person
  cam -->|"RTSP video"| cv
  cam -->|"plate events, HTTP"| api
  cv -->|"1 store"| box
  box -->|"2 send: JSON, event key,<br/>shared secret"| api
  api -->|"SQL"| db
  api -->|"S3"| st
  user -->|"HTTPS"| ui
  ui -->|"JSON, signed token"| api
```

The backend remains one application, as chosen in Assignment 1. The outbox is the new part.

### 6.3 Components: how one event is handled

```mermaid
flowchart TB
  subgraph B["Backend API"]
    direction LR
    intake["<b>Event intake</b><br/>recognition.py<br/>device check, validation,<br/>repeat check"]:::new
    rules["<b>Session rules</b><br/>session.py<br/>BR-01, BR-02, BR-05 to BR-09"]:::sys
    lists["<b>Access lists</b><br/>access.py<br/>BR-04"]:::sys
    money["<b>Tariff and payment</b><br/>tariff.py, payment.py<br/>BR-03, BR-05"]:::sys
    auth["<b>Accounts and audit</b><br/>auth.py<br/>roles, BR-10"]:::sys
  end
  db[("PostgreSQL 16")]:::sys
  intake -->|"new event"| rules
  rules -->|"which list?"| lists
  rules -->|"how much is due?"| money
  intake -->|"device or operator?"| auth
  intake -->|"event, key, decision"| db
  rules -->|"session"| db
  money -->|"payment"| db
```

One database transaction covers the event, the session and the recorded decision. If any step fails, none is stored, and the sender tries again.

### 6.4 Sequence: a lost answer

```mermaid
sequenceDiagram
  participant R as Recognition service
  participant O as Outbox (disk)
  participant A as Backend API
  participant D as PostgreSQL
  R->>O: store event with new key K
  O->>A: POST event, key K
  A->>D: insert event K, open session, commit
  A--xO: answer lost
  Note over O: no answer, so K stays in the outbox
  O->>A: POST event, key K again
  A->>D: find K
  D-->>A: already stored
  A-->>O: 201 replayed, first result, barrier "none"
  O->>O: delete K
```

### 6.5 Interfaces

| Interface | Request | Answers |
|---|---|---|
| Event intake: `POST /api/v1/hikvision/anpr-event` | JSON, XML or multipart, with header `X-Ingest-Token` | 201 stored or replayed; 400 damaged; 401 unknown sender. Other errors and no answer: the sender tries again |
| Operator review: `POST /api/v1/recognition/events/{id}/confirm` | Checked plate, and direction if unknown; operator role | 200 with the session action; 400 if not waiting for review; 403 wrong role |
| Payment: `POST /api/v1/payments/create`, `/webhook` | Session number; provider's payment number | 201 with the amount; a repeat changes nothing; 409 for a declined payment |
| Reading: `GET /api/v1/parking-sessions`, `/recognition/events` | Filters and page; any role | 200 with the decision fields of each event |

```json
{"eventId": "6f1c...", "plateNumber": "123ABC02", "plateRaw": "123ABC02", "direction": "ENTRY",
 "confidence": 0.97, "normalizationStatus": "ok", "dateTime": "2026-12-23T09:15:02+05:00",
 "channelName": "entry-camera"}

{"status": "ok", "id": 41, "plate_number": "123ABC02", "session_action": "created",
 "session_id": 17, "barrier": "open"}
```

### 6.6 Data design

```mermaid
erDiagram
  GATE ||--o{ CAMERA : has
  GATE ||--o{ PARKING_SESSION : "counts at"
  GATE ||--o{ ACCESS_ENTRY : "applies to"
  CAMERA ||--o{ RECOGNITION_EVENT : sends
  RECOGNITION_EVENT }o--o| PARKING_SESSION : "acts on"
  PARKING_SESSION ||--o{ PAYMENT : "is paid by"
  APP_USER ||--o{ AUDIT_LOG : causes
  RECOGNITION_EVENT {
    int id PK
    string event_id UK "new: key from the sender"
    string plate_number "after format rules"
    string plate_raw "original OCR text"
    datetime event_time
    float confidence
    string flag "why it needs review"
    string session_action "new: what was decided"
    int session_id "new"
    string barrier "new: open, deny, none"
  }
  PARKING_SESSION {
    int id PK
    string plate_number
    string status
    datetime entry_time
    datetime exit_time
    float price
    float paid_amount
  }
  PAYMENT {
    int id PK
    int session_id FK
    string provider_payment_id UK
    float amount
    string status
  }
```

The database itself protects three rules, even if the code has a fault:

| Rule | Protection |
|---|---|
| One active session per plate and gate (BR-02) | Partial unique index `uq_active_session_plate_gate` |
| One row per event key (FR-12) | Unique constraint `uq_recognition_event_event_id` |
| One row per payment confirmation (FR-06) | Unique constraint `uq_payment_provider_ref` |

`session_id` in an event is a plain number, not a foreign key, so a journal entry survives any change to the session. Amounts are stored as floating-point numbers and rounded to 0.01. This is a known weakness and is acceptable only while payment is simulated.

### 6.7 Deployment and trust boundaries

```mermaid
flowchart LR
  subgraph L["Site network"]
    cam["Cameras"]:::ext
  end
  subgraph H["One host in Kazakhstan, Docker Compose"]
    nginx["nginx<br/>HTTPS"]:::plan
    cv["Recognition service<br/>+ volume cv_outbox"]:::sys
    api["Backend API"]:::sys
    db[("PostgreSQL<br/>+ daily backup")]:::sys
    st[("MinIO<br/>photos")]:::sys
  end
  pc(["Operator's browser"]):::person
  cam -->|"RTSP"| cv
  cam -->|"events + secret"| api
  pc -->|"password, signed token"| nginx
  nginx --> api
  cv -->|"secret"| api
  api --> db
  api --> st
  pc -.->|"today: open to anyone (R-04)"| st
```

| Boundary | Control today | Gap |
|---|---|---|
| Camera or recognition service to API | Shared secret, input checks, size limits | One secret for all devices |
| Browser to API | Signed token valid for 12 h; three roles | The role matrix is not fully tested (SP-02) |
| Browser to photos | None | Closed by SP-05 |
| API to storage | Separate passwords from the environment | Not tested on a clean host (SP-19) |

## 7. Architecture decisions

Each decision was scored on the same criteria: 0 = does not meet, 1 = partly, 2 = meets. Weights come from the leading characteristics in Assignment 1.

### ADR-001. Keep undelivered events in one outbox on the recognition side

**Status:** accepted on 23 December 2026 after the PoC. **Requirements:** FR-12, FR-10, NFR-03. **Risk:** R-01.

**Issue.** A car passes once. If the backend is down at that moment, the event must wait somewhere that survives a restart. Entries must also arrive before exits.

| Criterion (weight) | Queue in memory, as before | SQLite outbox | RabbitMQ | Backend polls the service |
|---|---|---|---|---|
| Survives a crash of the sender (3) | 0 | 2 | 1 | 0 |
| Keeps order across cameras (3) | 0 | 2 | 2 | 1 |
| Few parts to run at one site (2) | 2 | 2 | 0 | 2 |
| Effort within 20 h (2) | 2 | 2 | 1 | 1 |
| Several senders later (1) | 1 | 1 | 2 | 1 |
| **Weighted total (of 22)** | **9** | **21** | **13** | **10** |

RabbitMQ gets 1 for a crash because the sender would still need its own storage while the broker is unreachable.

**Decision.** `OutboxSink` writes each event to SQLite with full synchronisation, then sends events in order and deletes each one after a 2xx answer. All cameras of the service share one outbox.

**Consequences.** Delivery becomes "at least once", so the backend must recognise repeats (ADR-002). One stuck event delays those behind it, so an event the backend rejects as invalid is set aside. Each event costs one disk write. If the disk is lost, its waiting events are lost too.

### ADR-002. Recognise repeats by a key from the sender

**Status:** accepted on 23 December 2026 after the PoC. **Requirements:** FR-12, FR-09, FR-02. **Risks:** R-01, R-11.

**Issue.** After a lost answer, the sender cannot know whether the event was stored. The backend must tell a repeated delivery from a second reading of a waiting car. The first must change nothing; the second moves the start of the session (BR-01).

| Criterion (weight) | Time window, as before | Plate + camera + time | Key from the sender |
|---|---|---|---|
| Separates a repeat from a new reading (3) | 0 | 1 | 2 |
| Correct however late the repeat comes (3) | 0 | 2 | 2 |
| Safe when copies arrive in parallel (2) | 0 | 2 | 2 |
| Works for cameras we cannot change (2) | 2 | 2 | 0 |
| **Weighted total (of 20)** | **4** | **17** | **16** |

**Decision.** We chose the sender's key although plate + camera + time scores one point more. That option fails for unreadable plates, which have no text to compare, and for cameras that round time to a second. A real passage would then be dropped without a trace, and we rate this worse than an extra row. For cameras that send no key, item SP-11 will test the second option as an addition.

**Consequences.** `event_id` is unique in the database. A repeat returns the first result with the barrier decision "none". Events from cameras without a key still depend on the time window (R-11).

### ADR-003. Serve photos through the backend

**Status:** accepted, to be built in week 6 (SP-05). **Requirements:** NFR-08, NFR-09, NFR-04. **Risk:** R-04.

**Issue.** The interface shows photos by a direct link, so the bucket was opened for anonymous reading. The link contains the plate.

| Criterion (weight) | Public bucket, as today | Signed links, valid 5 min | Through the backend |
|---|---|---|---|
| Only signed-in users (3) | 0 | 1 | 2 |
| Access can be recorded (2) | 0 | 1 | 2 |
| Load on the backend (1) | 2 | 2 | 1 |
| Few changes to the interface (1) | 2 | 1 | 1 |
| **Weighted total (of 14)** | **4** | **8** | **12** |

**Decision.** The bucket becomes private. The backend checks the role, reads the photo and passes it on. New object names are random and do not contain the plate.

**Consequences.** The browser must request photos with its token. The backend carries the traffic, which is small for one site. If S8 fails because of photos, we will move to signed links; this changes one endpoint.

## 8. Standards and national requirements

We use the standards as guidance and do not claim certification.

### 8.1 ISO/IEC/IEEE 29148:2018, requirements

| Guidance | How it is applied | Example |
|---|---|---|
| Each requirement is necessary | Every requirement names a success criterion or a section of Assignment 1 | FR-12 to S6 |
| Singular and unambiguous | One obligation in each; doubtful cases are defined once, in BR-06 | FR-03 |
| Verifiable | Acceptance is a number or an observable result, with a test | NFR-02: 500 ms at 5 requests/s |
| Feasible | Targets are marked as not measured until evidence exists | NFR-01 |
| Set is consistent and traceable | The build checks links in both directions | Section 3.3 |
| Attributes | Identifier, priority, source, owner (through the backlog), state | Section 2.3 |

### 8.2 ISO/IEC/IEEE 42010:2022, architecture description

| View | Stakeholders | Concerns answered | Requirements |
|---|---|---|---|
| Context (6.1) | Site owner, supervisor | Scope; what is simulated | FR-06, FR-09 |
| Containers (6.2) | Developers, engineer | Parts, protocols, where data waits | FR-01, FR-12 |
| Components (6.3) | Developers | Which part owns which rule | FR-02 to FR-09 |
| Sequence (6.4) | Developers, operator | What happens after a failure | FR-12 |
| Data (6.6) | Developers, auditor | Traceability, integrity | FR-04, NFR-03 |
| Deployment (6.7) | Engineer, site owner | Trust, storage place, backup | NFR-04, NFR-05, NFR-08 |

Decisions and rejected options are recorded in Section 7. The views share the names used in the "Component" column of Section 2.3.

### 8.3 National requirements

The list is our proposal. Confirmation by the project supervisor is pending and is part of SP-12.

| Requirement | Relevance | Evidence in the project |
|---|---|---|
| Law No. 94-V "On Personal Data and Their Protection" [1] | A plate with time and photo can identify a person | PC-01 to PC-04; NFR-04, NFR-08, NFR-09; SP-05, SP-06, SP-12 |
| Code of Administrative Offences, Art. 79 [3] | Fines for breaches of personal data rules | Impact of R-04 |
| ST RK 986, vehicle registration plates [4] | Defines valid plates | FR-11. The rules were written from known formats; the text of the standard has not yet been checked |
| Rules on cash registers and online payments | Apply to real charging | Not applicable now, because payment is simulated. Must be checked before any pilot |

## 9. Proof of concept

### 9.1 Question, criterion and method

R-01 had the highest rating (20) and could be tested without site data. We asked: **if the backend stops, an answer is lost or the recognition service is killed, is every event still stored exactly once, with the correct session and charge?**

| Element | Choice, committed in `04e9524` before the measured runs |
|---|---|
| Criterion | In every run: 0 of 20 events lost, 0 extra rows, 10 of 10 visits with the right session, status and charge, and no "open" answer for an old event |
| Compared | The queue in memory (before) and the outbox with a key (after), on the same backend |
| Faults | Backend killed during all 20 events; first answer to every event lost; backend and sender both killed |
| Input | 10 synthetic visits of 10 to 600 min at the edges of the tariff; charges worked out by hand, 13,500 KZT in total |
| Setup | Real backend process and PostgreSQL 16.2, Python 3.12, Windows 11 laptop; a new database for each run; 10 runs per case, 60 in total |

### 9.2 Results

Each cell shows the lowest and highest value over 10 runs. The results are from the second series, run after the correction described in 9.3. The first series (`2c2b4b6`) met the criterion too.

| Fault | Design | Lost events (of 20) | Extra rows | Wrong visits (of 10) | Charged, KZT |
|---|---|---|---|---|---|
| Backend stopped | In memory | 0 | 0 | 0 to 10 | 0 to 13,500 |
| Backend stopped | **Outbox** | **0** | **0** | **0** | **13,500** |
| Answers lost | In memory | 0 | 20 | 2 | 13,500 |
| Answers lost | **Outbox** | **0** | **0** | **0** | **13,500** |
| Sender killed too | In memory | 10 | 0 | 8 | 6,000 |
| Sender killed too | **Outbox** | **0** | **0** | **0** | **13,500** |

**The criterion was met in all 30 runs of the new design.** All 20 repeats per run were recognised, and no old event opened the barrier.

### 9.3 Findings and decision

1. **Losing events was not the only problem.** With the backend stopped, the old design kept all 20 events but still gave wrong visits in 6 of 10 runs. It had one queue per camera, so an exit could arrive before its entry. We had not expected this. It is why the outbox is shared.
2. **A repeat can open a false session.** After lost answers, two visits went wrong in every run, which matches the two free visits: their session was already closed when the entry came again. This explanation comes from reading the code and from test AT-11.
3. **The new code had a fault that the PoC did not measure.** On GitHub Actions the core flow failed once. The background sender had delivered an event first, so the camera thread lost the answer with the barrier decision. The event itself was stored correctly. We reproduced this in three tests, corrected it in `98d5275` and repeated all 60 runs. The core flow then passed 5 of 5 times.
4. **The decision** is to adopt ADR-001 and ADR-002. S6 is met for events from our recognition service.

**Limits.** The events were synthetic, on one computer. We did not test a power cut, a full disk or a real network. Cameras that send events directly have no key and are not covered (R-11).

### 9.4 Contingency for the critical open risk: no site data (R-02)

If no signed permission exists on 10 January 2027, we switch on that day.

| Area | Effect |
|---|---|
| Scope | S3 to S5 and S10 are reported as not confirmed for the site. Single images from the public Central Asian dataset are used instead [5]. Voting (B2) cannot be judged on them |
| Architecture | None. The runner reads images or video through the same interface |
| Schedule | SP-14 is dropped. SP-15 shrinks to labelling public images. SP-18 uses scripted visits with errors at the rate measured on images. Up to 14 h of rework is absorbed by the 7.5 h of SP-14 and the reserve |
| Cost | No change in money. No personal data is collected, so R-04 falls |

## 10. Initial implementation

A thin version of the critical workflow runs end to end: `poc/core_flow/run.py` passed 12 of 12 steps on 23 December 2026.

| Step of the workflow | State | Left for the Midterm (week 5) |
|---|---|---|
| Video to plate text | Works on synthetic video with a simple reader | Recorded video and the trained OCR model (SP-23) |
| Format check and voting | Works | None |
| Delivery through the outbox | Works; tested with faults | Warning for waiting events (SP-10) |
| Session and barrier decision | Works on PostgreSQL | More scripted cases (SP-04) |
| Doubtful plate to the operator | Works through the API | Check in the browser (SP-24) |
| Charge and simulated payment | Works: 500 KZT due, repeat ignored, exit allowed after payment | 27 cases pass; a second member checks the amounts (SP-03) |
| Session history | Decision and reason are stored and returned by the API | Session page (SP-24) |
| Start with Docker Compose | Files updated, **not run** | First start (SP-23) |

**Automated checks on 23 December 2026, on the team's computer:** 254 backend tests, including 4 on PostgreSQL 16, and 152 recognition tests passed. Style and type checks passed. GitHub Actions repeats the checks on a clean machine, with the PoC (2 runs per case) and the core flow. The runs are listed in [pull request 4](https://github.com/tilegen6/parking/pull/4/checks).

**To reproduce:** commands are in `poc/delivery/README.md` and `poc/core_flow/README.md`. The first needs only Python 3.12 and PostgreSQL 16.

## 11. Project plan

### 11.1 Effort and cost

{{packages}}

Assignment 1 planned the same packages at 140 h plus a reserve of 10 h. The new estimate is lower for evaluation and operations, because the items are now small enough to estimate. The difference goes to the reserve, now 21.5 h. Hours for finished items are estimates, not time records. From week 4 the team records actual hours on the board.

**Remaining workload.** 109 h are left for weeks 4 to 9, about 6 h per person each week. The highest single load is 10.5 h (Nursultan, week 5). We assume that each member can give up to 11 h in a week beside other courses.

| Cost | Basis | KZT |
|---|---|---|
| Work, not paid out | 150 h × 2,800 KZT; the average wage of 463,834 KZT a month [6] divided by about 165 h | 420,000 |
| Rented server for the load test | One month at most: 4 vCPU, 8 GB, about EUR 36 [7] at 496.52 KZT [8] | 17,900 |
| Encrypted external disk for site data | Assumed price, no quotation yet | 25,000 |
| Software | Open source | 0 |
| **Total** | Cash needed: 42,900 KZT | **462,900** |

The wage is a national average for all sectors, so it is only a rough value for student work. The server price comes from a secondary source and must be checked before ordering.

### 11.2 Schedule

Week 1 began on 7 December 2026. Week dates are counted from there. Public holidays are 1, 2 and 7 January.

```mermaid
gantt
  dateFormat YYYY-MM-DD
  axisFormat %d %b
  tickInterval 1week
  section Delivery
  SP-08, 09, 22 outbox, PoC, thin flow :done, 2026-12-21, 2026-12-28
  SP-10 queue warning :2027-01-04, 7d
  SP-11 direct cameras :2027-01-18, 7d
  section Integrity
  SP-03 charge table :2026-12-28, 7d
  SP-02, 04 roles, doubtful cases :2027-01-04, 7d
  SP-05, 06 photos, storage period :2027-01-11, 7d
  SP-07 security check :2027-01-25, 7d
  section Core flow and view
  SP-23, 24 real video, history :crit, 2027-01-04, 7d
  section Data
  SP-12, 13 permission, fallback :crit, 2026-12-28, 7d
  SP-14 recording :crit, 2027-01-11, 7d
  SP-15 labelling :crit, 2027-01-18, 7d
  section Evaluation
  SP-16 runner :2027-01-18, 7d
  SP-17, 18 B0 to B3 :crit, 2027-01-25, 7d
  section Operations
  SP-19, 25 install, release :2027-01-11, 7d
  SP-20, 21 load, restore :2027-01-18, 7d
  section Completion
  SP-26 documents, defence :crit, 2027-02-01, 14d
```

The critical path is SP-12, SP-14, SP-15, SP-17, SP-26 (red). A late permission moves every later step on it.

| Week | Dates | Milestone and evidence | Items | Hours |
|---|---|---|---|---|
| 3 | 21 to 27 Dec | SRS, risks, PoC | SP-01, 08, 09, 22 | 19.8 |
| 4 | 28 Dec to 3 Jan | Assignment 2; permission requested | SP-03, 12, 13 | 8.7 |
| 5 | 4 to 10 Jan | **Midterm:** core scenario in the browser | SP-02, 04, 10, 23, 24 | 24.3 |
| 6 | 11 to 17 Jan | **Assignment 3:** tagged release, CI, reviews | SP-05, 06, 14, 19, 25 | 23.5 |
| 7 | 18 to 24 Jan | Load test, restore, labels, evaluation runner | SP-11, 15, 16, 20, 21 | 26.2 |
| 8 | 25 to 31 Jan | **Assignment 4:** evaluation report | SP-07, 17, 18 | 15.7 |
| 9 to 10 | 1 to 14 Feb | **Endterm:** complete package | SP-26 | 10.3 |

**Now:** delivery, integrity, core flow, operator history. **Later, still in the MVP:** photo access, evaluation, restore. **Deferred, outside the MVP as before:** real Kaspi payment, physical barrier, several sites, own model training.

### 11.3 Sprint plan for week 5 (4 to 10 January 2027)

**Goal:** a reviewer follows one car in the browser, from recorded video to a paid exit, and sees why each decision was made.

| Item | Owner | Second check | Tasks | Done when | Hours |
|---|---|---|---|---|---|
| SP-23 | Tilegen, Akylbek | Nursultan | Start Compose; load the OCR model; replay a recorded video with staged plates; fix what fails | Entry, payment and exit are visible in the browser | 6.5 |
| SP-24 | Nursultan | Tilegen | Endpoint for the events of a session; list on the session page with original text, action and reason | AT-06: 20 of 20 sessions | 5.2 |
| SP-02 | Nursultan | Akylbek | Generate the list of endpoints; set the allowed roles; test 4 callers for each | AT-10: 100% | 5.3 |
| SP-04 | Tilegen | Nursultan | 10 repeats in 30 s; missing doubtful and missed-exit cases | AT-04 and AT-05 pass | 4.2 |
| SP-10 | Akylbek | Tilegen | Show waiting and rejected events; warn after 60 s | AT-12 passes | 3.2 |

- **Order:** Compose on 4 January, because SP-24 is shown on it. If Compose does not start by 8 January, the demonstration runs from separate processes, as the PoC does (R-06).
- **Load:** Nursultan 10.5 h, Tilegen 7.4 h, Akylbek 6.4 h. SP-10 is dropped first if time is short.
- **Finished means:** tests pass in CI, another member has reviewed the change, and the board item links to it.

## 12. Individual contributions

Work is divided by the roles from Assignment 1. Each member checks the listed parts, can change them, and presents them at the design review. The table shows responsibility, not who typed the code: Claude drafted the branch (Section 13), and its commits are under Tilegen's name. Later changes by each member appear under their own accounts.

| Member | Responsible for in this assignment | Shows at the review | Second check |
|---|---|---|---|
| Tilegen Tolegenuly (tilegen6) | Outbox, PoC and thin flow (SP-08, 09, 22); Sections 5, 7 (ADR-001) and 9; risks R-01 to R-03 | FR-12 to ADR-001, SP-08 and AT-14; runs the PoC | Nursultan |
| Nursultan Meirambekov (kimbiled) | Backend rules and event key (SP-01); Sections 2, 3, 6.3 to 6.6, 7 (ADR-002, ADR-003); risks R-04, R-07, R-09 to R-11 | FR-09 to ADR-002, SP-08 and AT-11; explains the data model | Akylbek |
| Akylbek Sabyrzhan (sabyrzzhan) | CI step for the PoC, Compose volume; Sections 4, 6.7, 8 and 11; risks R-05, R-06, R-08 | NFR-05 to SP-21 and AT-20; defends the estimate and the simulation | Tilegen |

## 13. AI Use Statement

| Tool | Purpose | Affected parts |
|---|---|---|
| Claude Opus 5.6 (Anthropic, Claude Code), 23 December 2026 | Read the assignment, Assignment 1 and the repository; wrote first versions of code, tests and text; ran the tests, the PoC and the simulation | Code in branch `pa2-outbox-poc`; all sections of this report, including estimates and risk scores |

The key prompt and the checks are kept in `docs/ai-log.md`. Test and PoC results come from real runs, and the result files are in the repository. Estimates, probabilities and scores are proposals that the team must be able to defend. The team is responsible for the content.

## References

Web sources were accessed on 23 December 2026.

1. Republic of Kazakhstan, Law No. 94-V "On Personal Data and Their Protection," 21 May 2013, as amended. Articles 7, 8, 12, 18 and 22. <https://zakon.uchet.kz/eng/docs/Z1300000094>
2. Kapital.kz, new MCI for 2027, 1 December 2026 (in Russian). <https://kapital.kz/economic/156264/novye-mrp-mzp-i-minimalnaya-pensiya-utverzhdeny-na-2027-god.html>
3. Zakon.kz, fines from 13 March 2025, including Article 79 of the Code of Administrative Offences (in Russian). <https://www.zakon.kz/pravo/6463938-za-kakie-narusheniya-i-naskolko-uvelichat-shtrafy-v-kazakhstane-s-13-marta-2025-goda.html>
4. Kazinform, plates under ST RK 986-2022 (in Russian). <https://www.inform.kz/ru/nomernye-znaki-kazahstanskih-avto-teper-dolzhny-imet-special-nye-elementy_a3978904>
5. A. Chazhabaev, U. Sadyk and A. Bazarkulova, "Dataset of Central Asia vehicle number plate with Annotations," Mendeley Data, v2, 2024. <https://doi.org/10.17632/4c5z833m6m.2>
6. Bureau of National Statistics, wages in the third quarter of 2026, 9 December 2026 (in Russian). <https://stat.gov.kz/ru/news/zarabotnaya-plata-za-iii-kvartal-2026-goda/>
7. Bitdoze, "Hetzner Cloud Pricing 2026" (secondary source). <https://www.bitdoze.com/hetzner-cloud-cost-optimized-plans/>
8. National Bank of Kazakhstan, official rate on 23 December 2026. <https://nationalbank.kz/ru/exchangerates/ezhednevnye-oficialnye-rynochnye-kursy-valyut>
9. ISO/IEC/IEEE 29148:2018, Systems and software engineering. Life cycle processes. Requirements engineering.
10. ISO/IEC/IEEE 42010:2022, Software, systems and enterprise. Architecture description.
11. C. Richardson, "Pattern: Transactional outbox." <https://microservices.io/patterns/data/transactional-outbox>
12. S. Brown, "The C4 model for visualising software architecture." <https://c4model.com/>
13. Assignment 1 of this team, "PA1 Report: Problem Definition and Related Work," December 2026.
