import os
from pathlib import Path
import unittest

class TestBOMCompliance(unittest.TestCase):
    def test_no_utf8_bom_in_production_code(self) -> None:
        ada_dir = Path(__file__).resolve().parent.parent / 'ada'
        self.assertTrue(ada_dir.exists(), f'ada/ directory not found at {ada_dir}')

        bom_files = []
        for root, _, files in os.walk(ada_dir):
            for file in files:
                if file.endswith('.py'):
                    full_path = Path(root) / file
                    with open(full_path, 'rb') as f:
                        header = f.read(3)
                        if header == b'\xef\xbb\xbf':
                            bom_files.append(str(full_path.relative_to(ada_dir.parent)))

        self.assertEqual(
            bom_files,
            [],
            f'Found UTF-8 BOM in production files: {bom_files}.',
        )

if __name__ == '__main__':
    unittest.main()