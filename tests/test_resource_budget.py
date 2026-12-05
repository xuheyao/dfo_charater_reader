"""Cooperative process admission, crash cleanup and lossless pinned disk cache."""
from concurrent.futures import ThreadPoolExecutor
import gc
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from dfo_reader import resource_budget as resources
from dfo_reader.resource_budget import (
    BudgetExceeded, DiskCacheFull, InstanceAlreadyRunning, ResourceBudget,
    ResourceBudgetError, _process_observation,
)


def png(color=(19, 41, 83, 255), size=(3, 2)):
    image = Image.new("RGBA", size, color)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def zero_native_probe(pid):
    observation = _process_observation(pid)
    if observation.get("private_bytes") is not None:
        observation["private_bytes"] = observation["working_set_bytes"] = 0
    return observation


CHILD = r'''
import base64, json, os, sys
from pathlib import Path
root, runtime, mode = sys.argv[1:]
sys.path[:0] = [str(Path(root) / "vendor"), root]
from dfo_reader.resource_budget import ResourceBudget, ResourceBudgetError, _process_observation
def probe(pid):
    value = _process_observation(pid)
    if value.get("private_bytes") is not None:
        value["private_bytes"] = value["working_set_bytes"] = 0
    return value
print(json.dumps({"ready": True}), flush=True)
sys.stdin.readline()
manager = reservation = handle = None
try:
    manager = ResourceBudget(runtime, process_probe=probe, startup_headroom=70 if mode == "startup" else 0)
    if mode in ("reserve", "crash"):
        reservation = manager.try_reserve(80)
        admitted = reservation is not None
    else:
        admitted = True
    if mode == "crash":
        data = base64.b64decode(sys.stdin.readline())
        handle = manager.put_png(data, image_size=(3, 2), key="crash", alpha_bounds=(0, 0, 3, 2))
    print(json.dumps({"admitted": admitted, "pid": os.getpid(), "disk_path": handle.path if handle else None}), flush=True)
    if mode == "crash":
        os._exit(0)
    sys.stdin.readline()
except ResourceBudgetError as error:
    print(json.dumps({"admitted": False, "error": type(error).__name__, "pid": os.getpid()}), flush=True)
    sys.stdin.readline()
finally:
    handle = None
    if reservation is not None: reservation.close()
    if manager is not None: manager.close()
'''


class ResourceBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.runtime = Path(self.temp.name) / "runtime"
        self.processes = {
            101: {"alive": True, "start_id": "start-a", "private_bytes": 10,
                  "working_set_bytes": 17, "measurement_kind": "fixture-private"},
            102: {"alive": True, "start_id": "start-b", "private_bytes": 20,
                  "working_set_bytes": 29, "measurement_kind": "fixture-private"},
        }
        self.managers = []

    def tearDown(self):
        for manager in reversed(self.managers):
            manager.close()
        gc.collect()
        self.temp.cleanup()

    def manager(self, pid=101, **kwargs):
        manager = ResourceBudget(self.runtime, process_probe=lambda process: dict(self.processes.get(process, {"alive": False})), pid=pid, **kwargs)
        self.managers.append(manager)
        return manager

    def sql(self, statement, parameters=()):
        with sqlite3.connect(self.runtime / "resources.sqlite3") as db:
            return db.execute(statement, parameters).fetchall()

    def test_native_process_identity_private_commit_and_working_set(self):
        observation = _process_observation(os.getpid())
        self.assertTrue(observation["alive"])
        self.assertTrue(observation["start_id"])
        self.assertGreater(observation["private_bytes"], 0)
        self.assertGreater(observation["working_set_bytes"], 0)
        if os.name == "nt":
            self.assertEqual(observation["measurement_kind"], "private_commit")
        with ResourceBudget(self.runtime) as manager:
            status = manager.status()
            self.assertEqual(status["tracked_processes"], 1)
            self.assertFalse(status["hard_os_ram_cap"])
            self.assertEqual(status["scope"], "registered_updated_instances")

    def test_same_pid_is_counted_once_and_one_close_preserves_sibling(self):
        first, second = self.manager(), self.manager()
        first.configure(100)
        self.assertEqual(second.status()["private_bytes"], 10)
        self.assertEqual(second.status()["tracked_processes"], 1)
        first.close()
        self.assertEqual(second.status()["private_bytes"], 10)
        with second.reserve_or_raise(80):
            self.assertEqual(second.status()["accounted_bytes"], 90)

    def test_policy_is_shared_and_process_measurements_include_retained_allocations(self):
        first, second = self.manager(), self.manager(102)
        policy = first.configure(100, disk_budget_bytes=1000, allow_multiple_instances=False)
        self.assertEqual(second.read_policy(), policy)
        self.assertEqual(second.status()["private_bytes"], 30)
        with first.reserve_or_raise(60):
            self.assertEqual(second.status()["reserved_bytes"], 60)
            self.assertIsNone(second.try_reserve(11))
        self.processes[101]["private_bytes"] = 80
        self.assertEqual(second.status()["private_bytes"], 100)
        self.assertEqual(second.status()["reserved_bytes"], 0)
        self.assertIsNone(second.try_reserve(1))

    def test_alive_unmeasurable_peer_stays_registered_and_denies_new_work(self):
        first, second = self.manager(), self.manager(102)
        first.configure(100)
        self.processes[102]["private_bytes"] = None
        self.processes[102]["start_id"] = None
        status = first.status()
        self.assertEqual(status["tracked_processes"], 2)
        self.assertTrue(status["measurement_incomplete"])
        self.assertEqual(status["available_bytes"], 0)
        self.assertIsNone(first.try_reserve(1))
        with self.assertRaises(BudgetExceeded):
            self.manager()
        self.assertEqual(len(self.sql("SELECT owner FROM instances")), 2)
        self.assertFalse(second._closed)

    def test_pid_reuse_reclaims_only_old_identity_reservations_and_pins(self):
        first, second = self.manager(), self.manager(102)
        reservation = first.reserve_or_raise(20)
        handle = first.put_png(png(), image_size=(3, 2), key="old", alpha_bounds=(0, 0, 3, 2))
        self.processes[101]["start_id"] = "reused-identity"
        status = second.status()
        self.assertEqual(status["tracked_processes"], 1)
        self.assertEqual(status["reserved_bytes"], 0)
        self.assertEqual(status["disk_pinned_bytes"], 0)
        self.assertEqual(handle.read_bytes(), png())
        with self.assertRaises(ResourceBudgetError):
            first.try_reserve(1)
        reservation.close()

    def test_lossless_png_preserves_exact_bytes_and_hidden_rgb(self):
        image = Image.new("RGBA", (3, 2), (123, 47, 209, 0))
        image.putpixel((1, 1), (7, 31, 99, 128))
        stream = BytesIO(); image.save(stream, format="PNG")
        data = stream.getvalue()
        manager = self.manager()
        handle = manager.put_png(data, image_size=image.size, key="pixels")
        self.assertEqual(handle.read_bytes(), data)
        self.assertEqual(handle.alpha_bounds, (1, 1, 2, 2))
        with Image.open(BytesIO(handle.read_bytes())) as decoded:
            self.assertEqual(decoded.convert("RGBA").tobytes(), image.tobytes())
        self.assertEqual(manager.get_png("pixels").alpha_bounds, handle.alpha_bounds)

    def test_transparent_bounds_persist_without_decoding_on_lookup(self):
        manager = self.manager()
        handle = manager.put_png(png((83, 51, 29, 0)), image_size=(3, 2), key="transparent")
        self.assertIsNone(handle.alpha_bounds)
        del handle; gc.collect()
        with patch("PIL.Image.open", side_effect=AssertionError("lookup must not decode")):
            reopened = manager.get_png("transparent")
        self.assertIsNone(reopened.alpha_bounds)
        self.assertEqual(json.loads(self.sql("SELECT alpha FROM blobs")[0][0]), None)

    def test_schema_migrates_unknown_alpha_as_miss_then_worker_restages(self):
        manager = self.manager()
        handle = manager.put_png(png(), image_size=(3, 2), key="old")
        del handle; gc.collect(); manager.close()
        self.sql("ALTER TABLE blobs DROP COLUMN alpha")
        reopened = self.manager()
        self.assertIn("alpha", [item[1] for item in self.sql("PRAGMA table_info(blobs)")])
        self.assertIsNone(reopened.get_png("old"))
        new = reopened.put_png(png(), image_size=(3, 2), key="old")
        self.assertEqual(new.alpha_bounds, (0, 0, 3, 2))

    def test_pinned_full_refuses_without_deleting_live_data(self):
        manager = self.manager()
        data = png()
        manager.configure(disk_budget_bytes=len(data))
        handle = manager.put_png(data, image_size=(3, 2), alpha_bounds=(0, 0, 3, 2))
        with self.assertRaises(DiskCacheFull):
            manager.put_png(png((7, 9, 11, 255)), image_size=(3, 2), alpha_bounds=(0, 0, 3, 2))
        self.assertEqual(handle.read_bytes(), data)
        self.assertEqual(manager.status()["disk_files"], 1)

    def test_unpinned_lru_eviction_obeys_bytes_and_entry_limit(self):
        manager = self.manager()
        first = manager.put_png(png(), image_size=(3, 2), key="first", alpha_bounds=(0, 0, 3, 2))
        old_path = Path(first.path)
        second = manager.put_png(png((7, 9, 11, 255)), image_size=(3, 2), key="second", alpha_bounds=(0, 0, 3, 2))
        self.sql("UPDATE blobs SET accessed=1 WHERE sha=?", (first.sha256,))
        del first; gc.collect()
        manager.configure(disk_budget_bytes=second.byte_length)
        self.assertFalse(old_path.exists())
        self.assertEqual(manager.get_png("second").read_bytes(), second.read_bytes())
        self.assertIsNone(manager.get_png("first"))
        del second; gc.collect()
        manager.configure(disk_budget_bytes=10000)
        with patch.object(resources, "MAX_CACHE_ENTRIES", 1):
            current = manager.put_png(png((21, 23, 25, 255)), image_size=(3, 2), alpha_bounds=(0, 0, 3, 2))
            self.assertEqual(manager.status()["disk_files"], 1)
            self.assertEqual(current.read_bytes(), png((21, 23, 25, 255)))

    def test_closed_manager_keeps_live_handle_pin_until_handle_collection(self):
        manager, peer = self.manager(), self.manager(102)
        handle = manager.put_png(png(), image_size=(3, 2), alpha_bounds=(0, 0, 3, 2))
        manager.close()
        self.assertEqual(peer.status()["tracked_processes"], 2)
        self.assertGreater(peer.status()["disk_pinned_bytes"], 0)
        self.assertEqual(handle.read_bytes(), png())
        del handle; gc.collect()
        self.assertEqual(peer.status()["tracked_processes"], 1)
        self.assertEqual(peer.status()["disk_pinned_bytes"], 0)

    def test_disabled_cache_retains_existing_handles(self):
        manager = self.manager()
        handle = manager.put_png(png(), image_size=(3, 2), key="old", alpha_bounds=(0, 0, 3, 2))
        manager.configure(disk_cache_enabled=False)
        self.assertEqual(handle.read_bytes(), png())
        self.assertIsNone(manager.get_png("old"))
        with self.assertRaises(DiskCacheFull):
            manager.put_png(png(), image_size=(3, 2), alpha_bounds=(0, 0, 3, 2))

    def test_same_length_corruption_is_detected_and_repaired_at_cap(self):
        manager = self.manager(); data = png()
        manager.configure(disk_budget_bytes=len(data))
        handle = manager.put_png(data, image_size=(3, 2), key="repair", alpha_bounds=(0, 0, 3, 2))
        corrupt = bytearray(data); corrupt[-1] ^= 1
        Path(handle.path).write_bytes(corrupt)
        with self.assertRaises(ResourceBudgetError):
            handle.read_bytes()
        repaired = manager.put_png(data, image_size=(3, 2), key="repair", alpha_bounds=(0, 0, 3, 2))
        self.assertEqual(repaired.read_bytes(), data)
        self.assertEqual(handle.read_bytes(), data)
        self.assertEqual(manager.status()["disk_bytes"], len(data))

    def test_startup_headroom_is_reserved_and_released(self):
        first = self.manager(); first.configure(100)
        second = self.manager(102, startup_headroom=60)
        self.assertEqual(first.status()["accounted_bytes"], 90)
        with self.assertRaises(BudgetExceeded):
            self.manager(102, startup_headroom=11)
        second.finish_startup()
        self.assertEqual(first.status()["reserved_bytes"], 0)
        self.assertEqual(first.status()["available_bytes"], 70)


class RealProcessBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.runtime = Path(self.temp.name) / "runtime"
        self.project = Path(__file__).resolve().parents[1]
        self.children = []
        self.executor = ThreadPoolExecutor(max_workers=4)
        self.manager = ResourceBudget(self.runtime, process_probe=zero_native_probe)
        self.manager.configure(100)

    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                try:
                    child.stdin.write("release\n"); child.stdin.flush()
                    child.communicate(timeout=15)
                except (OSError, subprocess.TimeoutExpired):
                    # Only our isolated test children are eligible for cleanup.
                    child.kill(); child.communicate(timeout=10)
            else:
                child.communicate(timeout=10)
        self.executor.shutdown(wait=True)
        self.manager.close()
        gc.collect(); self.temp.cleanup()

    def read(self, child):
        line = self.executor.submit(child.stdout.readline).result(timeout=15)
        if not line:
            self.fail("child exited before response: " + child.stderr.read())
        return json.loads(line)

    def launch(self, mode):
        child = subprocess.Popen([sys.executable, "-B", "-u", "-c", CHILD, str(self.project), str(self.runtime), mode],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.children.append(child)
        self.assertTrue(self.read(child)["ready"])
        return child

    def compete(self, mode):
        children = [self.launch(mode), self.launch(mode)]
        for child in children:
            child.stdin.write("go\n"); child.stdin.flush()
        return [self.read(child) for child in children]

    def test_atomic_two_process_reservation_cannot_overadmit(self):
        results = self.compete("reserve")
        self.assertEqual(sum(row["admitted"] for row in results), 1, results)
        status = self.manager.status()
        self.assertEqual(status["tracked_processes"], 3)
        self.assertEqual(status["reserved_bytes"], 80)
        self.assertLessEqual(status["accounted_bytes"], 100)

    def test_atomic_single_instance_gate_allows_exactly_one_launch(self):
        self.manager.configure(allow_multiple_instances=False)
        self.manager.close()
        results = self.compete("single")
        self.assertEqual(sum(row["admitted"] for row in results), 1, results)
        self.assertEqual([row.get("error") for row in results if not row["admitted"]], ["InstanceAlreadyRunning"])

    def test_multiple_enabled_still_denies_second_startup_under_pressure(self):
        results = self.compete("startup")
        self.assertEqual(sum(row["admitted"] for row in results), 1, results)
        self.assertEqual([row.get("error") for row in results if not row["admitted"]], ["BudgetExceeded"])
        self.assertEqual(self.manager.status()["reserved_bytes"], 70)

    def test_crashed_child_reclaims_reservation_and_pin_before_eviction(self):
        import base64
        data = png()
        self.manager.configure(disk_budget_bytes=len(data))
        child = self.launch("crash")
        child.stdin.write("go\n" + base64.b64encode(data).decode("ascii") + "\n"); child.stdin.flush()
        result = self.read(child)
        self.assertTrue(result["admitted"])
        child.wait(timeout=15)
        self.assertEqual(self.manager.status()["tracked_processes"], 1)
        self.assertEqual(self.manager.status()["reserved_bytes"], 0)
        self.assertEqual(self.manager.status()["disk_pinned_bytes"], 0)
        replacement = self.manager.put_png(png((21, 23, 25, 255)), image_size=(3, 2), alpha_bounds=(0, 0, 3, 2))
        self.assertFalse(Path(result["disk_path"]).exists())
        self.assertEqual(replacement.read_bytes(), png((21, 23, 25, 255)))


if __name__ == "__main__":
    unittest.main()
