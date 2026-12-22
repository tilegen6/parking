"""Event source for the PoC: plays the CV service, in its own process so it can be killed.

usage: sender.py VARIANT URL OUTBOX EVENTS_JSON FIRST LAST
Prints SENT when events[FIRST:LAST] were handed over, then DRAINED once none wait.
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cv"))

from recognizer.outbox import OutboxSink  # noqa: E402
from recognizer.sink import BufferedBackendSink  # noqa: E402

RETRY_SECONDS = 0.3


def main() -> None:
    variant, url, outbox, events_file, first, last = sys.argv[1:]
    # As in cv/service.py: the queue in memory is one per camera, the outbox is shared
    if variant == "memory":
        sinks = {c: BufferedBackendSink(url, RETRY_SECONDS) for c in ("entry", "exit")}
    else:
        sinks = dict.fromkeys(("entry", "exit"), OutboxSink(url, outbox, RETRY_SECONDS))
    for event in json.loads(Path(events_file).read_text())[int(first) : int(last)]:
        try:
            sinks[event["channelName"]].send(event)
        except Exception:  # noqa: BLE001 - queued; the service only logs this
            pass
    print("SENT", flush=True)
    while any(s.pending for s in sinks.values()):
        time.sleep(0.05)
    print("DRAINED", flush=True)


if __name__ == "__main__":
    main()
