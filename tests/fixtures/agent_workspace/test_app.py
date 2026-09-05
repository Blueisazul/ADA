import unittest

from app import is_even


class IsEvenTests(unittest.TestCase):
    def test_even_number(self):
        self.assertTrue(is_even(2))

    def test_odd_number(self):
        self.assertFalse(is_even(3))


if __name__ == "__main__":
    unittest.main()
