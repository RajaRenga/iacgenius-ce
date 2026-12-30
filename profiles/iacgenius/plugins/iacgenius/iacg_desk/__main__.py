"""Run as `python -I <plugin>/iacg_desk/__main__.py ...`: isolated mode keeps the current directory,
PYTHONPATH and user site-packages off the import path, so only this copy of the engine can load."""
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iacg_desk.cli import main  # noqa: E402

sys.exit(main())
