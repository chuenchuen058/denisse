"""Entry point for the Stop hook that asks for a checked handoff when context is large:
python <repo>/atrium/nudge_hook.py  (works from any working directory, like hook.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from atrium.handoff_nudge import main  # noqa: E402

sys.exit(main())
