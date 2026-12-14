import unittest
from pathlib import Path
import sys

BENCH = Path(__file__).resolve().parent.parent / "bench"
if str(BENCH) not in sys.path:
    sys.path.insert(0, str(BENCH))

import regress  # noqa: E402


class BenchRegressTest(unittest.TestCase):
    def test_validate_expectations_catches_missing_mutant(self):
        errors = regress.validate_expectations(["a", "b"], {"a": ["x"]}, {"x"})
        self.assertTrue(any("mutant 'b' has no expectation entry" in e for e in errors))

    def test_validate_expectations_catches_unknown_check(self):
        errors = regress.validate_expectations(["a"], {"a": ["nope"]}, {"real"})
        self.assertTrue(any("references unknown checks" in e for e in errors))

    def test_reason_ok_false_when_failed_for_other_reason(self):
        self.assertFalse(regress.mutant_failed_for_expected_reason(False, ["no_wipe_recreate"], ["ambiguous_write_no_duplicates"]))

    def test_reason_ok_true_when_expected_check_failed(self):
        self.assertTrue(regress.mutant_failed_for_expected_reason(False, ["no_wipe_recreate", "ambiguous_write_no_duplicates"], ["ambiguous_write_no_duplicates"]))


if __name__ == "__main__":
    unittest.main()
