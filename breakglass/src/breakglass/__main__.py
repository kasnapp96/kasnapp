"""Entry point: python -m breakglass ..."""

import sys
from pathlib import Path

# Make the package importable when run from a clean clone without install.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from breakglass.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
