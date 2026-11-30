import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REF = "b" * 40
WORKER = "haierpi-adaptive-update.service"
REQUEST = f"haierpi-adaptive-request-{REF}.service"


class InstallQueueTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        stage = tempfile.TemporaryDirectory(prefix="haier-adaptive-preview.", dir="/tmp")
        self.addCleanup(stage.cleanup)
        self.stage = Path(stage.name)
        (self.stage / "tools").mkdir()
        self.script = self.stage / "tools/queue-adaptive-preview.sh"
        shutil.copy(ROOT / "tools" / self.script.name, self.script)
        self.log = self.temp / "request.log"
        self.calls = self.temp / "calls"
        self.env = dict(os.environ, PATH=str(self.temp) + ":" + os.environ["PATH"],
                        CALLS=str(self.calls), TEMP_ROOT=str(self.temp))
        self.command("sleep", "exit 0")

    def command(self, name, body):
        path = self.temp / name
        path.write_text('#!/bin/bash\nset -eu\necho "' + name + ' $*" >> "$CALLS"\n' + body + '\n')
        path.chmod(0o700)

    def run_waiter(self):
        return subprocess.run(["bash", self.script, "wait", REF, self.log],
                              env=self.env, capture_output=True, text=True, timeout=5)

    def occupied_then_release(self, state):
        self.command("systemctl", f"printf '%s\\n' LoadState=loaded Transient=yes ActiveState={state}")
        self.command("systemd-run", '''
if ! test -f "$TEMP_ROOT/first"; then
  touch "$TEMP_ROOT/first"
  echo "Failed to start transient service unit: Unit haierpi-adaptive-update.service already exists." >&2
  exit 1
fi
[[ "$*" == *"--unit=haierpi-adaptive-update.service --collect --wait"* ]]
[[ "$*" == *" apply "* ]]
''')
        result = self.run_waiter()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls.read_text()
        self.assertEqual(calls.count("systemd-run "), 2)
        self.assertNotIn("systemctl stop ", calls)
        self.assertFalse(self.stage.exists())
        self.assertIn("wcześniejsza aktualizacja", self.log.read_text())
        return calls

    def test_legacy_worker_busy_then_release(self):
        self.assertNotIn("systemctl reset-failed", self.occupied_then_release("active"))

    def test_retained_failed_unit(self):
        self.assertIn("systemctl reset-failed " + WORKER, self.occupied_then_release("failed"))

    def test_failure_does_not_retry(self):
        self.command("systemd-run", 'echo "Worker failed" >&2; exit 29')
        self.assertEqual(self.run_waiter().returncode, 29)
        self.assertEqual(self.calls.read_text().count("systemd-run "), 1)
        self.assertFalse(self.stage.exists())
        self.assertIn("Worker failed", self.log.read_text())

    def test_worker_failure_keeps_idle_mode_and_log(self):
        self.command("systemd-run", 'while [[ "$1" != /bin/bash ]]; do shift; done; exec "$@"')
        self.command("python3", '[[ "$*" == *"--apply-when-idle" ]]; echo "install failed"; exit 13')
        self.assertEqual(self.run_waiter().returncode, 13)
        self.assertFalse(self.stage.exists())
        self.assertIn("install failed", self.log.read_text())
        self.assertNotIn("Zakończono", self.log.read_text())

    def test_new_release_waits_for_previously_accepted_request(self):
        older = "haierpi-adaptive-request-" + "a"*40 + ".service"
        self.command("systemctl", 'if [[ ! -e "$TEMP_ROOT/checked" ]]; then touch "$TEMP_ROOT/checked"; echo active; else echo inactive; fi')
        self.command("systemd-run", 'exit 0')
        result = subprocess.run(["bash", self.script, "wait", REF, self.log, older],
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls.read_text().splitlines()[1], "sleep 15")
        self.assertEqual(self.calls.read_text().count("systemd-run "), 1)

    def test_duplicate_submission_keeps_first_request(self):
        self.command("systemd-run", f'echo "Failed to start transient service unit: Unit {REQUEST} already exists." >&2; exit 1')
        self.command("systemctl", f'[[ "$1" == "list-units" || "$*" == "is-active --quiet {REQUEST}" ]]')
        result = subprocess.run(["bash", self.script, "submit", REF, self.log],
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.stage.exists())
        self.assertIn("już jest w kolejce", result.stdout)
        self.assertNotIn("systemctl stop", self.calls.read_text())
