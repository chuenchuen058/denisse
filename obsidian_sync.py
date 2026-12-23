"""
Mirrors Denisse's own memory (conversation history + remembered facts) into
the Denisse section of Chuen's Obsidian vault, and reads back whatever
Claude has written there so Denisse could fold it into context.

Denisse writes into one section of the vault (`Denisse/Brain`). The
read-back half is disabled in brain.py -- see read_claude_memory() below.

Best-effort only: if the vault (e.g. an unsynced OneDrive path) isn't
there, every function here is a silent no-op -- this must never be why a
normal chat turn fails.
"""

import datetime
import json
import os
import re

import settings

# The vault is shared across assistants, not Denisse's -- Denisse is one
# section inside it. The folder is named "Denisse" because it's the
# registered Obsidian vault path.
# DENISSE_VAULT overrides it, as in vault_search/instincts: tests point it at
# a temp folder (when this ignored it, until 2026-11-02, test runs overwrote
# the real Denisse/Brain/conversation.json and read the real Tasks.md).
VAULT_DIR = settings.vault()  # DENISSE_VAULT, config.json, or Obsidian's own registry
DENISSE_DIR = os.path.join(VAULT_DIR, "Denisse")
BRAIN_DIR = os.path.join(DENISSE_DIR, "Brain")
CLAUDE_MEMORY_DIR = os.path.join(VAULT_DIR, "Dev", "Memory")

# The full, unfiltered contents of Dev/Memory/ (4KB+ of notes, including YAML
# frontmatter and meta-commentary about another AI session's own past
# confusion about Denisse's identity) measurably broke her replies when
# injected whole -- tested directly: the exact same question came back
# wrong 3/3 times with it in the system prompt (even at low sampling
# temperature) and correct 4/4 times with it removed. Trimmed rather than
# dropped entirely, since the cross-tool memory sharing is a deliberate
# feature (see README.md in the vault) -- just capped hard and with
# the noisiest part (frontmatter) stripped, so a little context still
# comes through without dominating/confusing her.
# \r?: notes saved on Windows can have CRLF line ends, and their frontmatter
# is the part that must not get through.
_FRONTMATTER_RE = re.compile(r"^---\r?\n.*?\r?\n---\r?\n", re.DOTALL)
MAX_CLAUDE_CONTEXT_CHARS = 600


def _vault_available() -> bool:
    return os.path.isdir(VAULT_DIR)


def sync_conversation(messages: list) -> None:
    """Mirror the conversation history into the vault as JSON (for
    round-tripping) and Markdown (for reading in Obsidian)."""
    if not _vault_available():
        return
    try:
        os.makedirs(BRAIN_DIR, exist_ok=True)
        with open(os.path.join(BRAIN_DIR, "conversation.json"), "w", encoding="utf-8") as f:
            json.dump(messages, f, indent=2)

        lines = ["# Denisse Conversation", ""]
        for m in messages:
            if not isinstance(m, dict):
                continue
            role = m.get("role", "?")
            content = m.get("content", "")
            if not content:
                continue
            lines.append(f"**{role}:** {content}")
            lines.append("")
        with open(os.path.join(BRAIN_DIR, "conversation.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    except (OSError, TypeError, ValueError):
        # TypeError/ValueError: json.dump met something it can't write. The
        # history is already saved in memory/; the mirror must not fail the turn.
        pass


def sync_facts(facts: dict) -> None:
    """Mirror remembered facts into the vault as JSON and Markdown."""
    if not _vault_available():
        return
    try:
        os.makedirs(BRAIN_DIR, exist_ok=True)
        with open(os.path.join(BRAIN_DIR, "facts.json"), "w", encoding="utf-8") as f:
            json.dump(facts, f, indent=2)

        lines = ["# Denisse: Known Facts", ""]
        for k, v in facts.items():
            lines.append(f"- **{k}:** {v}")
        with open(os.path.join(BRAIN_DIR, "facts.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    except (OSError, TypeError, ValueError):  # as in sync_conversation
        pass


def read_claude_memory() -> str:
    """Read whatever Claude Code / Claude Desktop have written to the
    shared vault's Dev/Memory folder, concatenated for use as extra context --
    trimmed hard (frontmatter stripped, length capped at
    MAX_CLAUDE_CONTEXT_CHARS) since the raw unfiltered version measurably
    degraded reply quality (see the module comment above)."""
    if not _vault_available() or not os.path.isdir(CLAUDE_MEMORY_DIR):
        return ""
    parts = []
    try:
        for name in sorted(os.listdir(CLAUDE_MEMORY_DIR)):
            if not name.endswith(".md"):
                continue
            try:
                # utf-8-sig: a BOM would hide the frontmatter from the pattern.
                with open(os.path.join(CLAUDE_MEMORY_DIR, name), "r", encoding="utf-8-sig",
                          errors="replace") as f:
                    content = _FRONTMATTER_RE.sub("", f.read()).strip()
            except OSError:
                continue
            if content:
                parts.append(content)
    except OSError:
        return ""
    combined = "\n\n---\n\n".join(parts)
    if len(combined) > MAX_CLAUDE_CONTEXT_CHARS:
        combined = combined[:MAX_CLAUDE_CONTEXT_CHARS].rstrip() + "…"
    return combined


# The daily CNA briefing is not saved to the vault, at Chuen's request
# (2026-09-06): he never re-read the dated notes, and one per day became an
# unlinked node cluttering Obsidian's graph view. It still notifies from
# the tray.
