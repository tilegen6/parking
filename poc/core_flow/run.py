"""Thin end-to-end flow: synthetic video -> OCR -> outbox -> API -> PostgreSQL.

Follows one car from entry to exit with a simulated payment, and one doubtful plate to the
operator. Everything between the video frames and the database is the product's own code.

usage: python poc/core_flow/run.py --backend-python PATH [--out FILE]
Run with the CV environment; PATH is Python of the backend environment. PostgreSQL server:
POSTGRES_HOST / PORT / USER / PASSWORD (role may create databases). See README.md.
"""

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "cv"))

from recognizer import synth  # noqa: E402
from recognizer.config import RecognizerConfig  # noqa: E402
from recognizer.detect import SyntheticPlateDetector  # noqa: E402
from recognizer.outbox import OutboxSink  # noqa: E402
from recognizer.pipeline import Pipeline  # noqa: E402
from recognizer.sources import DemoSource, Frame  # noqa: E402
from recognizer.stream import StreamPipeline  # noqa: E402

DATABASE = "poc_core_flow"
CAR, DOUBTFUL = "123ABC02", "12OABC02"  # the second has the letter O for a digit
STEPS: list[dict] = []


def step(name: str, expected: object, actual: object) -> None:
    ok = expected == actual
    STEPS.append({"step": name, "expected": expected, "actual": actual, "ok": ok})
    print(f"{'ok  ' if ok else 'FAIL'} {name}: {actual}")


class OneCar(DemoSource):
    """One car driving up to the barrier, then an empty road."""

    def __init__(self, plate: str) -> None:
        super().__init__(target_fps=10)
        self._plate = plate

    def frames(self):  # noqa: ANN201
        image = synth.render_plate(self._plate)
        for i in range(self.dwell + self.gap * 2):
            here = i < self.dwell
            scene = self._scene(image, i / self.dwell) if here else self._canvas()
            yield Frame(scene, i, datetime.now(timezone.utc), self.name)
            time.sleep(1 / self.target_fps)


def drive(plate: str, direction: str, sink: OutboxSink) -> list[dict]:
    """Show the car to the camera; return the backend's answers."""
    cfg = RecognizerConfig(direction=direction, camera_name=f"{direction}-camera")
    pipeline = Pipeline(cfg, detector=SyntheticPlateDetector())
    stream = StreamPipeline(pipeline, cfg, sinks={"backend": [sink]})
    records = []
    for frame in OneCar(plate).frames():
        records += stream.process(frame)
    records += stream.flush()
    for r in records:
        if "backend_error" in r:
            raise RuntimeError(r["backend_error"])
    return [r["backend_response"] for r in records]


def flow(url: str, password: str, outbox: Path) -> None:
    api = httpx.Client(base_url=url + "/api/v1", timeout=10)

    def call(method: str, path: str, **body: object) -> dict:
        r = api.request(method, path, json=body or None)
        r.raise_for_status()
        return r.json()

    login = call("POST", "/auth/login", username="admin", password=password)
    api.headers["Authorization"] = "Bearer " + login["access_token"]
    gate = call("POST", "/gates", name="Main")
    for direction in ("entry", "exit"):
        name = f"{direction}-camera"
        call("POST", "/cameras", name=name, direction=direction, gate_id=gate["id"])
    call("POST", "/tariffs", name="poc", free_minutes=0, price_per_hour=500)
    sink = OutboxSink(url, str(outbox), retry_seconds=0.5)
    try:
        answers = drive(CAR, "entry", sink)
        first = answers[0]
        step("entry read from video", CAR, first["plate_number"])
        step("entry decision", ["created", "open"], _decision(first))
        session_id = first["session_id"]
        drive(CAR, "entry", sink)
        active = call("GET", "/parking-sessions/active")
        step("active sessions after repeated readings", 1, len(active))

        answers = drive(DOUBTFUL, "entry", sink)
        step(
            "doubtful plate decision", ["low_confidence", "none"], _decision(answers[0])
        )
        active = call("GET", "/parking-sessions/active")
        step("active sessions after doubtful plate", 1, len(active))
        path = f"/recognition/events/{answers[0]['id']}/confirm"
        reply = call("POST", path, plate_number="120ABC02")
        step("operator confirms the plate", "created", reply["session_action"])

        answers = drive(CAR, "exit", sink)
        step(
            "exit before payment", ["exit_denied_unpaid", "deny"], _decision(answers[0])
        )
        payment = call("POST", "/payments/create", session_id=session_id)
        step("amount due, KZT", 500.0, payment["amount"])
        paid = {"provider_payment_id": payment["provider_payment_id"], "status": "paid"}
        for _ in range(2):  # the provider may repeat its confirmation
            call("POST", "/payments/webhook", **paid)
        answers = drive(CAR, "exit", sink)
        step("exit after payment", ["closed", "open"], _decision(answers[0]))
        session = call("GET", f"/parking-sessions/{session_id}")
        step(
            "session closed with the right amount",
            ["paid", 500.0, 500.0],
            [session["status"], session["price"], session["paid_amount"]],
        )
        events = call("GET", f"/recognition/events?plate={CAR}&limit=100")["items"]
        linked = [e for e in events if e["session_id"] == session_id]
        step("every event of the car leads to its session", len(events), len(linked))
        step("events left in the outbox", 0, sink.pending)
    finally:
        sink.close()


def _decision(answer: dict) -> list:
    return [answer["session_action"], answer["barrier"]]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend-python", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    os.environ["INGEST_TOKEN"] = secrets.token_hex(16)
    password = secrets.token_hex(16)
    env = {
        **os.environ,
        "POSTGRES_DB": DATABASE,
        "MINIO_ROOT_PASSWORD": "poc-only",
        "MINIO_ENDPOINT": "127.0.0.1:1",  # photo storage is not part of this flow
        "JWT_SECRET_KEY": secrets.token_hex(32),
        "DEFAULT_ADMIN_PASSWORD": password,
        "DEBUG": "false",
        "LOG_LEVEL": "WARNING",
        "PYTHONUTF8": "1",
    }
    admin = [args.backend_python, str(Path(__file__).with_name("database.py"))]
    subprocess.run([*admin, "create", DATABASE], check=True, env=env, timeout=30)
    backend = None
    try:
        subprocess.run(
            [args.backend_python, "-m", "alembic", "upgrade", "head"],
            cwd=ROOT / "backend",
            env=env,
            check=True,
            capture_output=True,
            timeout=60,
        )
        backend = subprocess.Popen(
            [args.backend_python, "-m", "uvicorn", "src.main:app", "--port", str(port)]
            + ["--host", "127.0.0.1", "--log-level", "warning"],
            cwd=ROOT / "backend",
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        url = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                if httpx.get(url + "/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            flow(url, password, Path(folder) / "outbox.db")
    finally:
        if backend is not None:
            backend.kill()
            backend.wait()
        subprocess.run([*admin, "drop", DATABASE], check=True, env=env, timeout=30)
    ok = all(s["ok"] for s in STEPS)
    print(f"{sum(s['ok'] for s in STEPS)} of {len(STEPS)} steps as expected")
    if args.out:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        report = {"finished_utc": now, "all_ok": ok, "steps": STEPS}
        args.out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
