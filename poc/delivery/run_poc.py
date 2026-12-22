"""PoC: does an event survive faults and count exactly once? (ADR-001, ADR-002)

Compares the queue in memory (before) with the outbox on disk (after) on the real
backend and PostgreSQL. Processes are really killed. Protocol: README.md.

usage: python poc/delivery/run_poc.py [--runs 10] [--jobs 4] [--out FILE] [--check]
PostgreSQL server: POSTGRES_HOST / PORT / USER / PASSWORD (role may create databases).
"""

import argparse
import asyncio
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import asyncpg

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
SCENARIO = json.loads((HERE / "scenario.json").read_text(encoding="utf-8"))
PG = {
    "host": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
    "port": int(os.environ.get("POSTGRES_PORT", "5432")),
    "user": os.environ.get("POSTGRES_USER", "postgres"),
    "password": os.environ.get("POSTGRES_PASSWORD", "postgres"),
}
TOKEN = "poc-only-ingest-token"
TEMPLATE = "poc_template"
FAULTS = ("outage", "lost_answer", "sender_crash")
VARIANTS = ("memory", "outbox")
WAIT = 40  # seconds before a step counts as hung


def backend_env(database: str) -> dict[str, str]:
    return {
        **os.environ,
        "POSTGRES_HOST": PG["host"],
        "POSTGRES_PORT": str(PG["port"]),
        "POSTGRES_USER": PG["user"],
        "POSTGRES_PASSWORD": PG["password"],
        "POSTGRES_DB": database,
        "MINIO_ROOT_PASSWORD": "poc-only",
        "JWT_SECRET_KEY": "poc-only-jwt-signing-key-at-least-32-bytes",
        "INGEST_TOKEN": TOKEN,
        "DEBUG": "false",
        "LOG_LEVEL": "WARNING",
        "PYTHONUTF8": "1",
    }


def sql(database: str, *statements: str) -> list:
    async def go() -> list:
        conn = await asyncpg.connect(database=database, **PG)
        try:
            return [await conn.fetch(s) for s in statements]
        finally:
            await conn.close()

    return asyncio.run(go())


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Backend:
    def __init__(self, database: str) -> None:
        self.database, self.port = database, free_port()
        self.process: subprocess.Popen | None = None

    def start(self) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "src.main:app", "--host", "127.0.0.1"]
            # Without the startup hook: it only prepares photo storage and an admin
            + ["--port", str(self.port), "--log-level", "warning", "--lifespan", "off"],
            cwd=ROOT / "backend",
            env=backend_env(self.database),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
                conn.request("GET", "/health")
                if conn.getresponse().status == 200:
                    return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("backend did not start")

    def kill(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait()


class Proxy(ThreadingHTTPServer):
    """Stands in for nginx: 502 while the backend is down; can lose an answer."""

    daemon_threads = True

    def __init__(self, backend_port: int, lose: set[tuple[str, str]]) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.backend_port, self.lose = backend_port, lose
        self.answers: list[dict] = []


class _Handler(BaseHTTPRequestHandler):
    server: Proxy

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        headers = {k: self.headers[k] for k in ("Content-Type", "X-Ingest-Token")}
        try:
            up = http.client.HTTPConnection(
                "127.0.0.1", self.server.backend_port, timeout=15
            )
            up.request("POST", self.path, body, headers)
            answer = up.getresponse()
            status, data = answer.status, answer.read()
        except OSError:
            status, data = 502, b"{}"
        if status == 201:
            self.server.answers.append(json.loads(data))
            event = json.loads(body)
            key = (event["plateNumber"], event["direction"])
            if key in self.server.lose:  # stored, but the sender never hears it
                self.server.lose.discard(key)
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        pass


def make_events() -> list[dict]:
    """20 events in time order: 10 entries and the 10 matching exits."""
    base = datetime.now(timezone.utc) - timedelta(hours=20)
    events = []
    for i, visit in enumerate(SCENARIO["visits"]):
        entry = base + timedelta(minutes=3 * i)
        for camera, direction, at in (
            ("entry", "ENTRY", entry),
            ("exit", "EXIT", entry + timedelta(minutes=visit["stay_min"])),
        ):
            events.append(
                {
                    "plateNumber": visit["plate"],
                    "direction": direction,
                    "confidence": 0.97,
                    "dateTime": at.isoformat(),
                    "channelName": camera,
                }
            )
    return sorted(events, key=lambda e: e["dateTime"])


class Sender:
    def __init__(self, variant: str, port: int, work: Path, first: int, last: int):
        self.process = subprocess.Popen(
            [sys.executable, str(HERE / "sender.py"), variant]
            + [f"http://127.0.0.1:{port}", str(work / "outbox.db")]
            + [str(work / "events.json"), str(first), str(last)],
            env={**os.environ, "INGEST_TOKEN": TOKEN, "PYTHONUTF8": "1"},
            stdout=subprocess.PIPE,
            text=True,
        )

    def wait_for(self, word: str) -> None:
        # A hung sender must fail the run, not block it
        timer = threading.Timer(WAIT, self.process.kill)
        timer.start()
        try:
            for line in self.process.stdout:  # type: ignore[union-attr]
                if line.strip() == word:
                    return
        finally:
            timer.cancel()
        raise RuntimeError(f"sender ended before {word}")

    def kill(self) -> None:
        self.process.kill()
        self.process.wait()


def play(fault: str, variant: str, backend: Backend, proxy: Proxy, work: Path) -> None:
    port = proxy.server_address[1]
    if fault == "lost_answer":  # backend stays up
        sender = Sender(variant, port, work, 0, 20)
    else:  # all 20 events happen while the backend is dead
        backend.kill()
        if fault == "sender_crash":
            sender = Sender(variant, port, work, 0, 10)
            sender.wait_for("SENT")
            sender.kill()
            sender = Sender(variant, port, work, 10, 20)
        else:
            sender = Sender(variant, port, work, 0, 20)
        sender.wait_for("SENT")
        backend.start()
    try:
        sender.wait_for("DRAINED")
    finally:
        sender.kill()


def measure(database: str, events: list[dict], answers: list[dict]) -> dict:
    rows, sessions = sql(
        database,
        "SELECT plate_number, direction FROM recognition_event",
        "SELECT plate_number, status, price, paid_amount FROM parking_session",
    )
    stored = Counter((r["plate_number"], r["direction"]) for r in rows)
    wanted = {(e["plateNumber"], e["direction"]) for e in events}
    by_plate: dict[str, list] = {}
    for s in sessions:
        by_plate.setdefault(s["plate_number"], []).append(s)
    wrong = 0
    for visit in SCENARIO["visits"]:
        found = by_plate.get(visit["plate"], [])
        # Free visits must be closed; paid ones stay open until paid, with the price
        status = "paid" if visit["charge_kzt"] == 0 else "active"
        ok = (
            len(found) == 1
            and found[0]["price"] == visit["charge_kzt"]
            and found[0]["status"] == status
        )
        wrong += not ok
    return {
        "lost_events": sum(1 for key in wanted if stored[key] == 0),
        "extra_rows": sum(n - 1 for n in stored.values() if n > 1),
        "wrong_visits": wrong,
        "charged_kzt": int(sum(s["price"] or 0 for s in sessions)),
        "barrier_opens": sum(a.get("barrier") == "open" for a in answers),
        "replays_recognised": sum(a["status"] == "replayed" for a in answers),
    }


def one_run(job: tuple[str, str, int]) -> dict:
    fault, variant, number = job
    database = f"poc_{fault}_{variant}_{number}"
    backend = Backend(database)
    lose: set[tuple[str, str]] = set()
    if fault == "lost_answer":
        lose = {(v["plate"], d) for v in SCENARIO["visits"] for d in ("ENTRY", "EXIT")}
    proxy = Proxy(backend.port, lose)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        work, events = Path(folder), make_events()
        (work / "events.json").write_text(json.dumps(events))
        try:
            backend.start()
            play(fault, variant, backend, proxy, work)
            result = measure(database, events, proxy.answers)
        finally:
            backend.kill()
            proxy.shutdown()
            sql("postgres", f"DROP DATABASE {database} WITH (FORCE)")
    return {"fault": fault, "variant": variant, "run": number, **result}


def prepare(jobs: list[tuple[str, str, int]]) -> str:
    names = [TEMPLATE] + [f"poc_{f}_{v}_{n}" for f, v, n in jobs]
    sql("postgres", *[f"DROP DATABASE IF EXISTS {n} WITH (FORCE)" for n in names])
    sql("postgres", f"CREATE DATABASE {TEMPLATE}")
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT / "backend",
        env=backend_env(TEMPLATE),
        check=True,
        capture_output=True,
        timeout=60,
    )
    t = SCENARIO["tariff"]
    sql(
        TEMPLATE,
        "INSERT INTO tariff (name, free_minutes, price_per_hour, daily_cap, currency, "
        f"is_active) VALUES ('{t['name']}', {t['free_minutes']}, "
        f"{t['price_per_hour']}, {t['daily_cap']}, 'KZT', true)",
    )
    # Copied one by one: PostgreSQL allows one copy of a template at a time
    sql("postgres", *[f"CREATE DATABASE {n} TEMPLATE {TEMPLATE}" for n in names[1:]])
    return sql("postgres", "SHOW server_version")[0][0][0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--check", action="store_true", help="fail if outbox misses")
    args = parser.parse_args()

    jobs = [(f, v, n) for n in range(args.runs) for f in FAULTS for v in VARIANTS]
    started = datetime.now(timezone.utc)
    version = prepare(jobs)
    try:
        with ThreadPoolExecutor(args.jobs) as pool:
            runs = list(pool.map(one_run, jobs))
    finally:
        sql("postgres", f"DROP DATABASE IF EXISTS {TEMPLATE} WITH (FORCE)")

    keys = [k for k in runs[0] if k not in ("fault", "variant", "run")]
    reference = sum(v["charge_kzt"] for v in SCENARIO["visits"])
    print(f"PostgreSQL {version}; {args.runs} runs per cell; min-max per run")
    print(f"reference: 20 events, 10 visits, {reference} KZT")
    print(f"{'fault':<13}{'variant':<9}" + "".join(f"{k:>20}" for k in keys))
    for f in FAULTS:
        for v in VARIANTS:
            cell = [r for r in runs if (r["fault"], r["variant"]) == (f, v)]
            spans = [(min(r[k] for r in cell), max(r[k] for r in cell)) for k in keys]
            text = [f"{a}" if a == b else f"{a}-{b}" for a, b in spans]
            print(f"{f:<13}{v:<9}" + "".join(f"{t:>20}" for t in text))
    good = all(
        r["lost_events"] == r["extra_rows"] == r["wrong_visits"] == 0
        and r["barrier_opens"] == 0
        for r in runs
        if r["variant"] == "outbox"
    )
    print("OUTBOX CRITERION:", "MET" if good else "NOT MET")
    if args.out:
        report = {
            "started_utc": started.isoformat(timespec="seconds"),
            "seconds": round((datetime.now(timezone.utc) - started).total_seconds()),
            "postgresql": version,
            "python": sys.version.split()[0],
            "reference_charge_kzt": reference,
            "criterion_met": good,
            "runs": runs,
        }
        args.out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    if args.check and not good:
        sys.exit(1)


if __name__ == "__main__":
    main()
