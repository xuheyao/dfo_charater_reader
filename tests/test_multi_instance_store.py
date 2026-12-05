"""Cooperating windows cannot both replace the same loaded JSON revision."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from dfo_reader.action_projects import LocalLibrary, LocalLibraryStore, new_action
from dfo_reader.local_store_lock import LocalStoreLockError, local_store_lock


WORKER = r'''
from dataclasses import replace
import json, sys, time
from dfo_reader import action_projects as projects
store = projects.LocalLibraryStore(sys.argv[1])
library = store.load()
changed = library.upsert_action(replace(library.actions[0], label=sys.argv[2]))
original_replace = projects.os.replace
def delayed_replace(source, target):
    time.sleep(0.2)
    return original_replace(source, target)
projects.os.replace = delayed_replace
print("READY", flush=True)
sys.stdin.readline()
try:
    store.save(changed)
    print(json.dumps({"status": "ok", "label": sys.argv[2]}), flush=True)
except projects.LocalStoreError as error:
    print(json.dumps({"status": "conflict", "message": str(error)}), flush=True)
'''


class MultiInstanceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "local" / "actions.json"

    def test_two_processes_loaded_same_revision_have_one_commit_and_one_conflict(self):
        LocalLibraryStore(self.path).save(LocalLibrary().upsert_action(new_action("slayer", "original")))
        project = Path(__file__).resolve().parents[1]
        workers = [subprocess.Popen([sys.executable, "-c", WORKER, str(self.path), label], cwd=project,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
            for label in ("first window", "second window")]
        try:
            for process in workers:
                self.assertEqual(process.stdout.readline().strip(), "READY")
            for process in workers:
                process.stdin.write("save\n")
                process.stdin.flush()
            results = []
            for process in workers:
                output, errors = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0, errors)
                results.append(json.loads(output))
            self.assertEqual(sorted(result["status"] for result in results), ["conflict", "ok"])
            winner = next(result["label"] for result in results if result["status"] == "ok")
            loser = next(result for result in results if result["status"] == "conflict")
            self.assertIn("另一個視窗", loser["message"])
            self.assertEqual(LocalLibraryStore(self.path).load().actions[0].label, winner)
            self.assertEqual(list(self.path.parent.glob("*.tmp")), [])
        finally:
            for process in workers:
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=5)

    def test_lock_timeout_is_bounded_and_exception_releases_lock(self):
        with local_store_lock(self.path):
            with self.assertRaises(LocalStoreLockError):
                with local_store_lock(self.path, timeout=0.02):
                    self.fail("concurrent handle acquired the held lock")
        with self.assertRaisesRegex(RuntimeError, "fixture"):
            with local_store_lock(self.path):
                raise RuntimeError("fixture")
        with local_store_lock(self.path, timeout=0):
            self.assertTrue(self.path.with_name(self.path.name + ".lock").is_file())


if __name__ == "__main__":
    unittest.main()
