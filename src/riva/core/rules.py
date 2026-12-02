"""Policy rule loading and injection into AI agent config files."""

from __future__ import annotations

import locale
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

RULES_DIR = "rules"
MARKER_BEGIN = "<!-- RIVA:BEGIN -->"
MARKER_END = "<!-- RIVA:END -->"
# The handoff brief lives in its own block so rules injection and handoff
# injection never overwrite each other.  Neither rules marker is a substring
# of these.
HANDOFF_MARKER_BEGIN = "<!-- RIVA-HANDOFF:BEGIN -->"
HANDOFF_MARKER_END = "<!-- RIVA-HANDOFF:END -->"


@dataclass
class RuleSet:
    """Loaded rules from ``.riva/rules/*.md``."""

    files: list[Path] = field(default_factory=list)
    contents: dict[str, str] = field(default_factory=dict)

    @property
    def combined(self) -> str:
        """Return all rules concatenated with file headers."""
        parts: list[str] = []
        for path in self.files:
            content = self.contents.get(path.name, "")
            if content.strip():
                parts.append(f"## {path.stem}\n\n{content.strip()}")
        return "\n\n---\n\n".join(parts)

    @property
    def is_empty(self) -> bool:
        return not any(c.strip() for c in self.contents.values())


def load_rules(riva_dir: Path) -> RuleSet:
    """Load all ``.md`` files from ``.riva/rules/``."""
    rules_dir = riva_dir / RULES_DIR
    if not rules_dir.is_dir():
        return RuleSet()

    files = sorted(rules_dir.glob("*.md"))
    contents: dict[str, str] = {}
    for f in files:
        try:
            contents[f.name] = f.read_text()
        except OSError:
            logger.warning("Could not read rule file %s", f, exc_info=True)

    return RuleSet(files=files, contents=contents)


def _wrap_with_markers(content: str, begin: str = MARKER_BEGIN, end: str = MARKER_END) -> str:
    """Wrap content in riva marker comments."""
    return f"{begin}\n{content}\n{end}"


def _block_pattern(begin: str, end: str) -> re.Pattern[str]:
    return re.compile(rf"{re.escape(begin)}.*?{re.escape(end)}", re.DOTALL)


def _has_block(text: str, begin: str = MARKER_BEGIN, end: str = MARKER_END) -> bool:
    return _block_pattern(begin, end).search(text) is not None


def _strip_markers(text: str, begin: str = MARKER_BEGIN, end: str = MARKER_END) -> str:
    """Remove any riva-marked block from text.

    The blank line that separated a block from the content above it goes with
    the block, so removing and re-adding blocks never accumulates whitespace.
    """
    pattern = re.compile(rf"(?:\r?\n){{0,2}}{re.escape(begin)}.*?{re.escape(end)}", re.DOTALL)
    return pattern.sub("", text).strip()


def _newline_of(text: str) -> str:
    """Return the line ending *text* uses (the more common one; ``\\n`` for new files)."""
    crlf = text.count("\r\n")
    return "\r\n" if crlf and crlf >= text.count("\n") - crlf else "\n"


def _read_target(target: Path) -> tuple[str, str]:
    """Read *target* without translating line endings.  Returns ``(text, encoding)``.

    Injection targets are read and written as UTF-8 whatever the locale says:
    injected blocks are not limited to the locale's character set.  A file
    that is not valid UTF-8 is handled in the locale encoding, with any
    undecodable byte carried through unchanged.
    """
    data = target.read_bytes()
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        encoding = locale.getpreferredencoding(False)
        return data.decode(encoding, errors="surrogateescape"), encoding


def _write_target(target: Path, text: str, encoding: str = "utf-8") -> None:
    errors = "strict" if encoding == "utf-8" else "surrogateescape"
    target.write_bytes(text.encode(encoding, errors=errors))


def _upsert_block(existing: str, block: str, begin: str, end: str) -> str:
    """Return *existing* with *block* as its only ``begin``..``end`` block.

    A block already in the file is replaced where it stands, so everything
    outside it (user content and other riva blocks) is left untouched.
    Otherwise the block is appended after a blank line.

    The block is written with the line ending the file already uses, so the
    lines around it keep theirs.
    """
    newline = _newline_of(existing)
    block = newline.join(block.splitlines())
    pattern = _block_pattern(begin, end)
    match = pattern.search(existing)
    if match:
        head = existing[: match.start()]
        # Drop any further copies so the block never accumulates.
        tail = re.sub(rf"(?:\r?\n){{0,2}}{pattern.pattern}", "", existing[match.end() :], flags=re.DOTALL)
        new_content = f"{head}{block}{tail}"
    else:
        body = existing.rstrip()
        new_content = f"{body}{newline}{newline}{block}" if body.strip() else block
    return new_content.rstrip() + newline


def _inject_block(target: Path, block: str, begin: str = MARKER_BEGIN, end: str = MARKER_END) -> Path:
    existing, encoding = _read_target(target) if target.is_file() else ("", "utf-8")
    _write_target(target, _upsert_block(existing, block, begin, end), encoding)
    return target


def _remove_block(target: Path, begin: str, end: str) -> bool:
    """Strip one marker block from *target*; delete the file if nothing else is left.

    Returns True when the file had such a block.  Files without one are not touched.
    """
    if not target.is_file():
        return False
    original, encoding = _read_target(target)
    if not _has_block(original, begin, end):
        return False
    cleaned = _strip_markers(original, begin, end)
    if cleaned:
        _write_target(target, cleaned + _newline_of(original), encoding)
    else:
        target.unlink()
    return True


def inject_rules_claude_code(rules: RuleSet, project_dir: Path) -> Path:
    """Inject rules into ``CLAUDE.md`` using idempotent marker block.

    Creates the file if it doesn't exist; updates the marker block if it does.
    Returns the path to the modified file.
    """
    return _inject_block(project_dir / "CLAUDE.md", _wrap_with_markers(rules.combined))


def inject_rules_cursor(rules: RuleSet, project_dir: Path) -> Path:
    """Inject rules into ``.cursorrules`` using idempotent marker block.

    Returns the path to the modified file.
    """
    return _inject_block(project_dir / ".cursorrules", _wrap_with_markers(rules.combined))


def inject_rules_codex(rules: RuleSet, project_dir: Path) -> Path:
    """Inject rules into ``AGENTS.md`` using idempotent marker block.

    Returns the path to the modified file.
    """
    return _inject_block(project_dir / "AGENTS.md", _wrap_with_markers(rules.combined))


# Map of agent slug -> injection function
INJECTION_FUNCTIONS = {
    "claude-code": inject_rules_claude_code,
    "cursor": inject_rules_cursor,
    "codex-cli": inject_rules_codex,
}


def inject_rules(rules: RuleSet, project_dir: Path, agent_slug: str) -> Path | None:
    """Inject rules for a specific agent by slug.

    Returns the path to the modified file, or None if the agent is unknown.
    """
    func = INJECTION_FUNCTIONS.get(agent_slug)
    if func is None:
        return None
    return func(rules, project_dir)


def remove_injected_rules(project_dir: Path) -> list[Path]:
    """Strip riva-marked content from all known injection targets.

    Returns the list of files that were modified.
    """
    targets = [
        project_dir / "CLAUDE.md",
        project_dir / ".cursorrules",
        project_dir / "AGENTS.md",
    ]
    return [target for target in targets if _remove_block(target, MARKER_BEGIN, MARKER_END)]


# ---------------------------------------------------------------------------
# Handoff brief block (CLAUDE.md only)
# ---------------------------------------------------------------------------

_ALL_MARKERS = (MARKER_BEGIN, MARKER_END, HANDOFF_MARKER_BEGIN, HANDOFF_MARKER_END)


def _neutralise_markers(text: str) -> str:
    """Defuse marker literals quoted inside a block body so they cannot end it early."""
    for marker in _ALL_MARKERS:
        text = text.replace(marker, marker.replace("<!--", "&lt;!--"))
    return text


def inject_handoff(brief: str, project_dir: Path) -> Path:
    """Write a handoff brief into ``CLAUDE.md`` inside its own marker block.

    Replaces any previous handoff block and leaves the rules block and user
    content alone.  Returns the path to the modified file.
    """
    block = _wrap_with_markers(_neutralise_markers(brief.strip()), HANDOFF_MARKER_BEGIN, HANDOFF_MARKER_END)
    return _inject_block(project_dir / "CLAUDE.md", block, HANDOFF_MARKER_BEGIN, HANDOFF_MARKER_END)


def remove_injected_handoff(project_dir: Path) -> list[Path]:
    """Strip the handoff block from ``CLAUDE.md``.

    Returns the list of files that were modified.
    """
    target = project_dir / "CLAUDE.md"
    return [target] if _remove_block(target, HANDOFF_MARKER_BEGIN, HANDOFF_MARKER_END) else []


def remove_all_injected(project_dir: Path) -> list[Path]:
    """Strip every riva block (rules and handoff) from the injection targets.

    Returns the list of files that were modified.
    """
    modified = remove_injected_handoff(project_dir)
    for path in remove_injected_rules(project_dir):
        if path not in modified:
            modified.append(path)
    return modified
