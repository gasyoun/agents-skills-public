"""Discovery shim for the portable offline skill tests."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "meta-harness/dots-end-to-end"))
from test_pack import PackTests  # noqa: E402,F401
from test_flash import FlashTests  # noqa: E402,F401

if __name__ == "__main__":
    import unittest
    unittest.main()
