"""Two windows cannot race the wardrobe digest check and replace each other's file."""
import multiprocessing
from pathlib import Path
import tempfile
import unittest

from dfo_reader import wardrobe_state as states


def _save_wardrobe_state(path, source_key, start, ready, results):
    store = states.SessionStateStore(path)
    session = store.load()
    ready.put(source_key)
    if not start.wait(10.):
        results.put((source_key, "timeout"))
        return
    try:
        store.save(session.upsert_source(states.SourcePreferences(source_key, (), "")))
        results.put((source_key, "saved"))
    except states.SessionStoreError as exc:
        results.put((source_key, "conflict" if "另一個視窗" in str(exc) else str(exc)))


class ConcurrentWardrobeStateV062Tests(unittest.TestCase):
    def test_simultaneous_process_writers_preserve_first_save_and_reject_stale_second(self):
        context = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory(prefix="dfo-state-v062-") as folder:
            path = Path(folder) / "session.json"
            start = context.Event()
            ready, results = context.Queue(), context.Queue()
            processes = [context.Process(target=_save_wardrobe_state,
                args=(str(path), key, start, ready, results)) for key in ("window-a", "window-b")]
            try:
                for process in processes:
                    process.start()
                self.assertEqual({ready.get(timeout=10.), ready.get(timeout=10.)}, {"window-a", "window-b"})
                start.set()
                outcomes = [results.get(timeout=10.), results.get(timeout=10.)]
                self.assertEqual(sorted(status for _, status in outcomes), ["conflict", "saved"])
                winner = next(key for key, status in outcomes if status == "saved")
                saved = states.SessionStateStore(path).load()
                self.assertEqual([source.source_key for source in saved.sources], [winner])
                self.assertEqual(list(Path(folder).glob("*.tmp")), [])
            finally:
                start.set()
                for process in processes:
                    process.join(10.)
                    if process.is_alive():
                        process.terminate()
                        process.join(2.)
                ready.close()
                results.close()


if __name__ == "__main__":
    unittest.main()
