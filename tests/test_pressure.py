import tempfile
import unittest
from pathlib import Path

from task_console import pressure_percent, pressure_totals


class PressureTests(unittest.TestCase):
    def test_read_some_totals_and_ignore_unsupported_resources(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "cpu").write_text("some avg10=1.25 total=1000\nfull avg10=0.00 total=0\n")
            (directory / "memory").write_text("some avg10=0.00 total=invalid\n")
            self.assertEqual(pressure_totals(directory), {"cpu": 1000})

    def test_percent_uses_elapsed_time_and_leaves_gaps_for_resets(self):
        self.assertEqual(
            pressure_percent({"cpu": 1_000_000, "io": 30, "memory": 10},
                             {"cpu": 2_500_000, "io": 29, "memory": 10}, 6),
            {"cpu": 25.0, "memory": 0.0},
        )
        self.assertEqual(pressure_percent({}, {"cpu": 1234}, 5), {})
        self.assertEqual(pressure_percent({"cpu": 0}, {"cpu": 1}, 0), {})
