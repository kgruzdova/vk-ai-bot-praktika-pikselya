from pathlib import Path
import tempfile
import unittest

from config import ConfigError
from runtime import running_instance


class RuntimeTests(unittest.TestCase):
    def test_second_instance_is_rejected_and_lock_is_reusable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.bot.lock'
            with running_instance(path):
                with self.assertRaises(ConfigError):
                    with running_instance(path):
                        self.fail('Second instance acquired the lock')
            with running_instance(path):
                self.assertTrue(path.exists())

    def test_lock_is_released_on_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.bot.lock'
            with self.assertRaises(ValueError):
                with running_instance(path):
                    raise ValueError('synthetic failure')
            with running_instance(path):
                pass
