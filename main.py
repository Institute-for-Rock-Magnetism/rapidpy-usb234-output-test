"""Launch the USB-234 bench test from a source checkout."""
from pathlib import Path
import sys

rapidpy_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(rapidpy_root / "rapid_main"))
sys.path.insert(0, str(rapidpy_root))

from usb234_output_test.app import main

if __name__ == "__main__":
    raise SystemExit(main())
