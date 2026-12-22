# Thin end-to-end flow

One car from entry to exit through the real code: synthetic video frames, plate detection,
template OCR, Kazakhstani format rules, voting, the outbox, the HTTP API, PostgreSQL, tariff
and simulated payment. A second car has a doubtful plate and goes to the operator.

**Not covered:** real video and the trained OCR model, photos, a real barrier, a real payment
provider and the operator's screen (the operator's action is called through the API).

Run from the repository root. PostgreSQL 16 as in [the delivery PoC](../delivery/README.md);
the database `poc_core_flow` is created and dropped. The two parts need separate environments.

```bash
python -m venv .venv-backend && .venv-backend/bin/pip install -r backend/requirements.txt
python -m venv .venv-cv && .venv-cv/bin/pip install -r cv/requirements.txt
.venv-cv/bin/python poc/core_flow/run.py --backend-python .venv-backend/bin/python
```

On Windows use `Scripts/python` instead of `bin/python`.
