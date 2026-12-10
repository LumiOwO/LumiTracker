"""Combined CV recognition and runtime behavior regression suite."""

from pathlib import Path
import sys
import unittest


TEST_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(TEST_ROOT), str(TEST_ROOT.parents[1])]

import test_cv_engine
import test_cv_tasks


def load_tests(loader, tests, pattern):
    loader.testMethodPrefix = "Test"
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromModule(test_cv_engine))
    suite.addTests(loader.loadTestsFromModule(test_cv_tasks))
    return suite


if __name__ == "__main__":
    unittest.main(verbosity=2)
