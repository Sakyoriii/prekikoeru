from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.scheduling import ExtractionGate, GlobalExtractionLimiter  # noqa: E402
from prekikoeru.infra.sevenzip.errors import SevenZipCancelled  # noqa: E402


class GlobalExtractionLimiterTest(unittest.TestCase):
    def test_never_exceeds_limit(self):
        limiter = GlobalExtractionLimiter(2)
        active = 0
        peak = 0
        lock = threading.Lock()

        def worker():
            nonlocal active, peak
            with limiter.slot():
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.03)
                with lock:
                    active -= 1

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertLessEqual(peak, 2)
        self.assertEqual(peak, 2)
        self.assertEqual(limiter.active, 0)

    def test_release_on_exception(self):
        limiter = GlobalExtractionLimiter(1)
        with self.assertRaises(RuntimeError):
            with limiter.slot():
                raise RuntimeError("boom")
        self.assertEqual(limiter.active, 0)

    def test_cancel_wakes_waiter(self):
        limiter = GlobalExtractionLimiter(1)
        limiter.acquire()
        cancel = threading.Event()
        errors = []

        def worker():
            try:
                limiter.acquire(cancel)
            except BaseException as err:  # noqa: BLE001
                errors.append(err)
            finally:
                limiter.release()

        thread = threading.Thread(target=worker)
        thread.start()
        time.sleep(0.1)
        cancel.set()
        thread.join(timeout=3)
        limiter.release()
        self.assertTrue(errors)
        self.assertIsInstance(errors[0], SevenZipCancelled)

    def test_close_wakes_waiter(self):
        limiter = GlobalExtractionLimiter(1)
        limiter.acquire()
        errors = []

        def worker():
            try:
                limiter.acquire()
            except BaseException as err:  # noqa: BLE001
                errors.append(err)

        thread = threading.Thread(target=worker)
        thread.start()
        time.sleep(0.1)
        limiter.close()
        thread.join(timeout=3)
        limiter.release()
        self.assertTrue(errors)
        self.assertIsInstance(errors[0], SevenZipCancelled)


class ExtractionGateTest(unittest.TestCase):
    def test_st_shared_cap(self):
        gate = ExtractionGate(st_limit=2, io_limit=1)
        gate.acquire("st")
        gate.acquire("st")
        acquired = threading.Event()

        def worker():
            gate.acquire("st")
            acquired.set()
            gate.release("st")

        thread = threading.Thread(target=worker)
        thread.start()
        self.assertFalse(acquired.wait(0.15))
        gate.release("st")
        self.assertTrue(acquired.wait(2))
        gate.release("st")
        thread.join(timeout=3)

    def test_io_shared_cap(self):
        gate = ExtractionGate(st_limit=2, io_limit=2)
        gate.acquire("io")
        gate.acquire("io")
        acquired = threading.Event()

        def worker():
            gate.acquire("io")
            acquired.set()
            gate.release("io")

        thread = threading.Thread(target=worker)
        thread.start()
        self.assertFalse(acquired.wait(0.15))
        gate.release("io")
        self.assertTrue(acquired.wait(2))
        gate.release("io")
        thread.join(timeout=3)

    def test_io_conservative_limit_one(self):
        gate = ExtractionGate(st_limit=2, io_limit=1)
        gate.acquire("io")
        acquired = threading.Event()

        def worker():
            gate.acquire("io")
            acquired.set()
            gate.release("io")

        thread = threading.Thread(target=worker)
        thread.start()
        self.assertFalse(acquired.wait(0.15))
        gate.release("io")
        self.assertTrue(acquired.wait(2))
        thread.join(timeout=3)

    def test_mt_is_exclusive(self):
        gate = ExtractionGate(st_limit=2, io_limit=2)
        gate.acquire("st")
        acquired = threading.Event()

        def worker():
            gate.acquire("mt")
            acquired.set()
            gate.release("mt")

        thread = threading.Thread(target=worker)
        thread.start()
        self.assertFalse(acquired.wait(0.15))
        gate.release("st")
        self.assertTrue(acquired.wait(2))
        thread.join(timeout=3)

    def test_mt_waiting_blocks_new_readers(self):
        gate = ExtractionGate(st_limit=2, io_limit=2)
        gate.acquire("st")
        mt_acquired = threading.Event()
        st_acquired = threading.Event()

        def mt_worker():
            gate.acquire("mt")
            mt_acquired.set()
            time.sleep(0.05)
            gate.release("mt")

        def st_worker():
            gate.acquire("st")
            st_acquired.set()
            gate.release("st")

        mt_thread = threading.Thread(target=mt_worker)
        mt_thread.start()
        time.sleep(0.1)  # 让 MT 先登记等待
        st_thread = threading.Thread(target=st_worker)
        st_thread.start()
        self.assertFalse(st_acquired.wait(0.15))

        gate.release("st")
        self.assertTrue(mt_acquired.wait(2))
        self.assertTrue(st_acquired.wait(2))
        mt_thread.join(timeout=3)
        st_thread.join(timeout=3)

    def test_cancel_wakes_gate_waiter(self):
        gate = ExtractionGate(st_limit=1, io_limit=1)
        gate.acquire("st")
        cancel = threading.Event()
        errors = []

        def worker():
            try:
                gate.acquire("st", cancel)
            except BaseException as err:  # noqa: BLE001
                errors.append(err)

        thread = threading.Thread(target=worker)
        thread.start()
        time.sleep(0.1)
        cancel.set()
        thread.join(timeout=3)
        gate.release("st")
        self.assertTrue(errors)
        self.assertIsInstance(errors[0], SevenZipCancelled)


if __name__ == "__main__":
    unittest.main()
