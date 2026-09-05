from pathlib import Path


def run_test_suite(test_dir: Path) -> int:
    import unittest
    result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover(str(test_dir)))
    return 0 if result.wasSuccessful() else 1
