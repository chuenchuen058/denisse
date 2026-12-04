"""tutor/session.json, read once: the study session's and the error log's settings (Rule 0)."""
import json
import os

from .conf import HERE

with open(os.path.join(HERE, "session.json"), encoding="utf-8-sig") as _f:
    S = json.load(_f)
