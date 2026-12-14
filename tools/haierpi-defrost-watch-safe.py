#!/usr/bin/env python3
"""Local-only passive register capture. No HA, controller or service changes."""
import fcntl
import json
import os
from pathlib import Path
import runpy
import tempfile
import time

INTERVAL = 20
STATUS_INTERVAL = 60
MAX_SECONDS = 86400
V1 = Path("/usr/local/sbin/haierpi-maintenance-v1")

def main():
    if os.geteuid() != 0 or "SSH_ORIGINAL_COMMAND" in os.environ:
        raise SystemExit("Local root only")
    m = runpy.run_path(str(V1))
    directory, data, status = m["DIR"], m["DATA"], m["STATUS"]
    m["secure_dir"](directory)
    fd = m["lockfd"]()
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Existing monitor holds lock; nothing changed")

        panel = m["panel"]()
        first = m["sample"](panel)
        for path in (data, status):
            if path.exists() or path.is_symlink():
                m["checked_file"](path)
        archive = Path(tempfile.mkdtemp(prefix="previous-", dir=directory))
        for path in (data, status):
            if path.exists():
                os.replace(path, archive / path.name)
        print("Previous capture preserved:", archive, flush=True)

        started = time.monotonic()
        s = dict(state="running", started=time.time(), pid=os.getpid(),
                 samples=0, errors=0, first_on=None, first_off=None,
                 last=None, interval_sec=INTERVAL)
        m["save"](s)
        last_save = started
        last_good = None
        previous = None
        failures = 0
        stop_at = None
        with os.fdopen(os.open(data, os.O_CREAT | os.O_EXCL | os.O_WRONLY |
                               os.O_NOFOLLOW, 0o600), "w", buffering=1) as out:
            try:
                while time.monotonic() - started < MAX_SECONDS:
                    tick = time.monotonic()
                    event = False
                    try:
                        if panel is None:
                            panel = m["panel"]()
                        row = first if first is not None else m["sample"](panel)
                        first = None
                    except Exception as exc:
                        s["errors"] += 1
                        s["last_error"] = type(exc).__name__ + ": " + str(exc)[:120]
                        failures += 1
                        panel = None
                        previous = None
                        last_good = None
                        if s["first_off"] is None:
                            s["first_on"] = None
                        event = True
                    else:
                        row["gap"] = last_good is None or tick - last_good > 45
                        if row["gap"] and s["first_off"] is None:
                            s["first_on"] = None
                        if not row["gap"]:
                            if previous is False and row["defrost"] is True and s["first_on"] is None:
                                s["first_on"] = row["at"]
                                event = True
                            if previous is True and row["defrost"] is False and s["first_on"] is not None and s["first_off"] is None:
                                s["first_off"] = row["at"]
                                stop_at = tick + 120
                                event = True
                        out.write(json.dumps(row, separators=(",", ":")) + "\n")
                        s["samples"] += 1
                        s["last"] = row["at"]
                        previous = row["defrost"]
                        last_good = tick
                        failures = 0
                    if event or tick - last_save >= STATUS_INTERVAL or s["samples"] == 1:
                        m["save"](s)
                        last_save = tick
                    if failures >= 3:
                        s["state"] = "panel_unavailable"
                        break
                    if stop_at is not None and tick >= stop_at:
                        s["state"] = "complete"
                        break
                    if out.tell() >= m["LIMIT"] - 2048:
                        s["state"] = "limit_reached"
                        break
                    time.sleep(max(0, (60 if failures else INTERVAL) - (time.monotonic() - tick)))
                else:
                    s["state"] = "limit_reached"
            finally:
                if s["state"] == "running":
                    s["state"] = "interrupted"
                s["finished"] = time.time()
                m["save"](s)
    finally:
        os.close(fd)

if __name__ == "__main__":
    main()
