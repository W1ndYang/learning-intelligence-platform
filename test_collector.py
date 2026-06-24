import tempfile
import unittest
from pathlib import Path

from collector import SingleInstanceLock


class CollectorTests(unittest.TestCase):
    def test_single_instance_lock_rejects_second_process_slot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "collector.lock"
            first = SingleInstanceLock(path)
            second = SingleInstanceLock(path)
            first.acquire()
            try:
                with self.assertRaises(RuntimeError):
                    second.acquire()
            finally:
                first.release()

            second.acquire()
            second.release()


if __name__ == "__main__":
    unittest.main()
