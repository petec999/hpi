#!/usr/bin/env python3
"""Attended install of the already approved NFW plan using ordinary CO pause.
Local root only. No changes to the restricted SSH gateway, raw bus, or GPIO.
Uses the original pinned CO-OFF evidence and backup/rollback helpers.
"""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import signal
import stat
import sys
import time
import types
import urllib.request

sys.dont_write_bytecode = True
PLAN_ID = "cf053fc13f9cd12f61eac54777530f08"
DIGEST = "1414cbb71123d8fcbcace23a446429cec3e1a3a00014399ef72dbee51c34a56e"
OLD_MAIN = "a7af93fb618485d5c83d42b05a345bb00813f71263b7a4d3d07f83a1d9d64696"
NEW_MAIN = "6e71512f82646f64762bb74d055a7751327ee315f5808f5be3ae049dc09e5a67"
V2_PATH = Path("/usr/local/sbin/haierpi-maintenance-v2")
# Exact gateway bytes from the reviewed Unified Audit report-only patch
# bc9234adabd8962e3af9574315207c3fa02f3b22 applied to cef63f4d2d4f635c54ea7e608586e95773fbca1b.
V2_PIN = "d94c50d936de2e091f312e88a5faf99a8afa33e18609dec9ef07ecc8035d98c2"
REF = "84ef351ee1c4e87380e7adab410fe321137804a0"
PINS = {
    "install-unified-shadow-v02-pause.py":
        "552d55fddb48647bd458456ba356b2e2f10cb1af636e96efab01833f0b78a6eb",
    "install-unified-shadow-v02-ha-pause.py":
        "fc708921310bba5cd73e2e7e75ab451ca403fa9aeaad57ec0acf8168db210162",
}


def need(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load_module(raw, pin, name, filename):
    need(sha(raw) == pin, "helper hash mismatch: " + name)
    m = types.ModuleType(name)
    m.__file__ = str(filename)
    exec(compile(raw, str(filename), "exec"), m.__dict__)
    return m


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def load_helpers():
    st = V2_PATH.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1
         and not st.st_mode & 0o022 and st.st_size <= 1024*1024,
         "unexpected local maintenance helper")
    v2 = load_module(V2_PATH.read_bytes(), V2_PIN, "nfw_v2", V2_PATH)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    helpers = []
    for name, pin in PINS.items():
        url = "https://raw.githubusercontent.com/petec999/hpi/" + REF + "/tools/" + name
        with opener.open(url, timeout=15) as response:
            raw = response.read(256*1024+1)
        need(len(raw) <= 256*1024, "helper size limit")
        helpers.append(load_module(raw, pin, "nfw_" + name.replace("-", "_").replace(".", "_"),
                                   Path(__file__).parent / name))
    return v2, helpers[0], helpers[1]


def run(v2, pause, external, apply):
    v2.localdir()
    with v2.lock(15):
        p = v2.plan_status()
        raw, candidate = v2.verify_plan(p, PLAN_ID, DIGEST, "staged")
        need(sha(raw) == OLD_MAIN and sha(candidate) == NEW_MAIN,
             "unexpected staged source or target")
        v2.validate_candidate(candidate)
        base = v2.base()
        with open(base.LOCK, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            current, st = base.read_main()
            need(current == raw, "source changed")
            panel = pause.Panel()
            pause.can_pause(base, panel)
            page = panel.get("/v2/", "text/html").decode("utf-8")
            need(pause.re.search(r'<meta name="wv-csrf" content="[0-9a-f]{64}">', page),
                 "normal authenticated CO control unavailable")
            print("PREFLIGHT OK:", PLAN_ID, flush=True)
            print("Candidate SHA256:", NEW_MAIN, flush=True)
            if not apply:
                print("DRY RUN ONLY: no CO command, no files changed.", flush=True)
                return
            # This is an explicitly attended local transaction. The HA queue
            # must already have been stopped, and the same v2 lock serializes
            # staging, apply and other plan mutations until restoration.
            p.update(state="running", started_at=time.time(),
                     deployment_mode="local_attended_co_pause")
            p.pop("approval", None)
            v2.store(p)
            original_idle = base.require_idle
            attempted = False
            install_ok = False
            try:
                def idle():
                    return external.require_external_off(pause, base, panel)
                base.require_idle = idle
                try:
                    print("Requesting ordinary CO OFF; no power cut.", flush=True)
                    attempted = True
                    panel.set_co("off", "on")
                    deadline = time.monotonic() + 240
                    while True:
                        need(base.read_main()[0] == raw, "application changed while waiting")
                        try:
                            idle()
                            break
                        except base.Blocked:
                            need(time.monotonic() < deadline,
                                 "CO-OFF evidence timeout; no service restart")
                            time.sleep(3)
                    print("Verified CO OFF and three fresh zero-frequency samples.", flush=True)
                    base.install(raw, candidate, st)
                    need(base.read_main()[0] == candidate, "installed hash mismatch")
                    install_ok = True
                finally:
                    base.require_idle = original_idle
                    if attempted:
                        try:
                            pause.restore(panel)
                        except BaseException:
                            print("CO_RESTORE_REQUIRED: enable CO in HA and verify readback.",
                                  file=sys.stderr, flush=True)
                            raise
                need(install_ok and base.read_main()[0] == candidate,
                     "installation not confirmed")
                p.update(state="applied", main_sha256=NEW_MAIN,
                         co_restore_confirmed=True, finished_at=time.time())
                v2.store(p)
                print("APPLIED: Native Frame Watch v0.2; CO ON confirmed.", flush=True)
            except BaseException as exc:
                p.update(state="failed", reason=type(exc).__name__ + ": " + str(exc)[:240],
                         finished_at=time.time(), install_ok=install_ok)
                try:
                    p["observed_main_sha256"] = sha(base.read_main()[0])
                    v2.store(p)
                except Exception:
                    print("Plan status write failed; verify service and CO in HA.",
                          file=sys.stderr, flush=True)
                raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply-with-co-pause", metavar="APPROVAL")
    args = parser.parse_args()
    need(os.geteuid() == 0 and not os.environ.get("SSH_ORIGINAL_COMMAND"),
         "attended local root terminal required")
    if args.apply_with_co_pause is not None:
        need(args.apply_with_co_pause == "APPLY:" + DIGEST[:16], "wrong approval")
    v2, pause, external = load_helpers()
    run(v2, pause, external, args.apply_with_co_pause is not None)


if __name__ == "__main__":
    def interrupted(signum, frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print("STOP:", type(exc).__name__ + ": " + str(exc)[:300],
              file=sys.stderr, flush=True)
        sys.exit(1)
