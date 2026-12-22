"""Fresh config and runtime paths. Importing this package never opens the vault."""
import json
import os
from pathlib import Path


def load():
    source = Path(os.environ.get("KEATS_CONFIG") or Path(__file__).with_name("config.json"))
    return json.loads(source.read_text(encoding="utf-8-sig"))


def profile(config):
    value = os.path.expandvars(config["paths"]["profile"])
    if "%" in value:
        raise ValueError("Profile environment variable is unset: " + value)
    return Path(value).expanduser().resolve()


def vault():
    import settings
    return Path(settings.vault()).resolve()


def inside(root, relative, config):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    parts = path.relative_to(root).parts
    # Compared as Windows opens them: ".GIT" and ".git." are the same folder as ".git".
    banned = {name.casefold() for name in config["paths"]["never_write"]}
    if not parts or any(part.rstrip(" .").casefold() in banned for part in parts):
        raise ValueError("Unsafe vault path: " + str(relative))
    return path
