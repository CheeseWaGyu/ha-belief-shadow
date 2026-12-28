"""Ensure the HACS-facing integration stays in sync with its canonical copy."""

from __future__ import annotations

import unittest
from pathlib import Path

SHADOW_DIR = Path(__file__).resolve().parents[1]
CANONICAL_INTEGRATION = (
    SHADOW_DIR / "companion" / "custom_components" / "belief_shadow"
)
HACS_INTEGRATION = (
    SHADOW_DIR.parent / "custom_components" / "belief_shadow"
)


class CompanionSyncTest(unittest.TestCase):
    def test_hacs_copy_matches_canonical_integration(self) -> None:
        self.assertTrue(CANONICAL_INTEGRATION.is_dir())
        if not HACS_INTEGRATION.is_dir():
            self.skipTest("repository-root custom_components copy is not present")

        canonical_files = {
            path.relative_to(CANONICAL_INTEGRATION)
            for path in CANONICAL_INTEGRATION.rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix != ".pyc"
        }
        hacs_files = {
            path.relative_to(HACS_INTEGRATION)
            for path in HACS_INTEGRATION.rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix != ".pyc"
        }
        self.assertEqual(canonical_files, hacs_files, "integration file lists differ")

        for relative_path in sorted(canonical_files):
            with self.subTest(path=relative_path):
                self.assertEqual(
                    (CANONICAL_INTEGRATION / relative_path).read_bytes(),
                    (HACS_INTEGRATION / relative_path).read_bytes(),
                    f"integration file differs: {relative_path}",
                )


if __name__ == "__main__":
    unittest.main()
