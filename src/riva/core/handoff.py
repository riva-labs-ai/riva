"""Handoff briefs: a short Markdown summary for whoever picks a session up next.

The brief is a pure function of the parsed transcript: the same transcript
always renders to the same bytes, and nothing in it depends on the clock.
(The one thing looked up outside the transcript is which repository the
recorded working directory belongs to.)
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path

from riva.core.forensic import ForensicSession, _parse_ts
from riva.core.rules import inject_handoff
from riva.core.sessions import (
    STATUS_DONE,
    HumanTurn,
    SessionAnalysis,
    SessionSummary,
    analyze,
    collapse_ws,
    is_substantive,
    prompt_gist,
    select_project,
    short_id,
    truncate_words,
)

MAX_DECISIONS = 10
MAX_READ_PATHS = 10
STOPPED_TURNS = 2

_GOAL_TURNS = 3
_GOAL_SCAN_TURNS = 5
_GOAL_FIRST_CHARS = 400
_GOAL_NEXT_CHARS = 200
_GOAL_NEXT_MIN_WORDS = 8
_DECISION_MIN_CHARS = 25
_DECISION_MAX_CHARS = 220
_PROMPT_GIST_CHARS = 200
_REPLY_TAIL_CHARS = 300


class HandoffError(Exception):
    """A handoff brief could not be delivered (no clipboard tool, unknown project root, ...)."""


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


@dataclass
class Decision:
    """One sentence in which the agent states a choice, with the turn it came from."""

    turn: int  # 1-based human turn number
    text: str
    source: str = "text"  # tag, text or thinking


_TAG_RE = re.compile(r"^(?:DECISION|CONVENTION|CONSTRAINT):\s*\S")
NO_DECISIONS = "None detected (only sentences with an explicit decision cue are picked up)."

# Cues that state a choice outright.  "decided" needs someone deciding ("I
# decided", "decided to"); "how the status is decided" is description.
_STRONG_CUE_RE = re.compile(
    r"\b(?:I|we)(?:['’]ve| have| had)?(?: \w+)? decided\b"
    r"|\bdecided (?:to|on|against)\b"
    r"|^going with\b"
    r"|\b(?:I['’]m|I am|we['’]re|we are)(?: \w+)? going with\b"
    r"|\b(?:we|I)(?:['’]ll| will) use\b",
    re.I,
)
# Contrast cues also show up in plain description ("returns X instead of Y"),
# so they only count when the sentence is about a choice: someone choosing, a
# change just made ("now ... instead of"), or a recommendation in the
# imperative ("rather than copying the file, move ...").
_CONTRAST_CUE_RE = re.compile(r"\b(?:instead of|rather than)\b", re.I)
_AGENCY_RE = re.compile(
    r"\b(?:I|I['’]ll|I['’]m|I['’]ve|I['’]d|[Ww]e|[Ww]e['’]ll|[Ww]e['’]re|[Ww]e['’]ve|[Ll]et['’]s|"
    r"chose to|opted for|settled on|went with)\b"
)
_CHANGE_RE = re.compile(r"\bnow\b.*\b(?:instead of|rather than)\b", re.I)
_IMPERATIVE_RE = re.compile(
    r"\b(?:instead of|rather than)\b[^,;]{3,100}, "
    r"(?:add|build|call|check|copy|create|keep|load|make|merge|move|pass|pick|point|prefer|put|read|return|run|"
    r"send|set|split|start|store|try|use|wrap|write)\b",
    re.I,
)
_FENCE_RE = re.compile(r"```.*?(?:```|\Z)", re.S)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'`(\[*])")
_BULLET_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
_SOURCE_RANK = {"tag": 0, "text": 1, "thinking": 2}


def _sentences(text: str) -> list[str]:
    """Split prose into sentences, dropping code fences, tables, headings and quotes."""
    sentences: list[str] = []
    for line in _FENCE_RE.sub("\n", text).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("|", "#", ">")):
            continue
        stripped = _BULLET_RE.sub("", stripped).replace("**", "").replace("__", "").strip()
        for sentence in _SENTENCE_SPLIT_RE.split(stripped):
            sentence = collapse_ws(sentence)
            if sentence:
                sentences.append(sentence)
    return sentences


def _is_decision(sentence: str) -> str | None:
    """Return ``"tag"`` or ``"cue"`` when *sentence* states a decision, else ``None``."""
    if _TAG_RE.match(sentence):
        return "tag"
    if len(sentence) < _DECISION_MIN_CHARS or sentence.endswith("?"):
        return None
    if _STRONG_CUE_RE.search(sentence):
        return "cue"
    if _CONTRAST_CUE_RE.search(sentence) and (
        _AGENCY_RE.search(sentence) or _CHANGE_RE.search(sentence) or _IMPERATIVE_RE.search(sentence)
    ):
        return "cue"
    return None


def detect_decisions(turns: list[HumanTurn], limit: int = MAX_DECISIONS) -> list[Decision]:
    """Pick out sentences where the agent states a decision.  Precision over recall.

    Looks for explicit ``DECISION:`` / ``CONVENTION:`` / ``CONSTRAINT:`` tags
    and for cue phrases ("decided", "going with", "instead of", "we'll use",
    "I'll use", "rather than") in assistant replies and thinking.  A cue only
    counts where the sentence reads as a choice, not as description.  One
    sentence each, deduplicated, at most *limit*; when there are more,
    explicit tags win over replies, replies over thinking.  Returned in turn
    order.
    """
    found: list[tuple[int, int, Decision]] = []
    seen: set[str] = set()
    order = 0
    for turn in turns:
        sources = [("text", text) for text in turn.texts] + [("thinking", text) for text in turn.thinking]
        for source, text in sources:
            for sentence in _sentences(text):
                kind = _is_decision(sentence)
                if kind is None:
                    continue
                clean = truncate_words(sentence, _DECISION_MAX_CHARS)
                key = re.sub(r"\W+", " ", clean.lower()).strip()
                if key in seen:
                    continue
                seen.add(key)
                label = "tag" if kind == "tag" else source
                found.append((_SOURCE_RANK[label], order, Decision(turn=turn.number, text=clean, source=label)))
                order += 1
    kept = sorted(found, key=lambda item: (item[0], item[1]))[:limit]
    return [decision for _, _, decision in sorted(kept, key=lambda item: item[1])]


# ---------------------------------------------------------------------------
# Brief rendering
# ---------------------------------------------------------------------------


def _fmt_ts(ts: str | None) -> str:
    """Render a transcript timestamp in UTC, independent of the local timezone."""
    if not ts:
        return "?"
    parsed = _parse_ts(ts)
    if parsed is None:
        return ts
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return parsed.strftime("%Y-%m-%d %H:%M")


def _goal_lines(turns: list[HumanTurn]) -> list[str]:
    parts: list[tuple[int, str]] = []
    keys: list[str] = []
    for turn in turns[:_GOAL_SCAN_TURNS]:
        text = prompt_gist(turn.prompt, 10_000)
        if turn.prompt.startswith("/") or not is_substantive(text):
            continue
        # After the opener, only a further instruction extends the goal; short
        # follow-ups and questions do not.
        if parts and (text.endswith("?") or len(text.split()) < _GOAL_NEXT_MIN_WORDS):
            continue
        key = text.lower()
        # The same prompt retyped after an error or interruption, possibly with
        # a few words added: keep one copy, the longer one.
        retyped = next(
            (i for i, earlier in enumerate(keys) if key.startswith(earlier) or earlier.startswith(key)), None
        )
        if retyped is not None:
            if len(key) > len(keys[retyped]):
                limit = _GOAL_NEXT_CHARS if retyped else _GOAL_FIRST_CHARS
                keys[retyped] = key
                parts[retyped] = (turn.number, truncate_words(text, limit))
            continue
        if len(parts) >= _GOAL_TURNS:
            break
        keys.append(key)
        parts.append((turn.number, truncate_words(text, _GOAL_NEXT_CHARS if parts else _GOAL_FIRST_CHARS)))
    if not parts:
        return []
    if len(parts) == 1:
        return [parts[0][1]]
    return [f"- {text} (turn {number})" for number, text in parts]


def _action_counts(turn: HumanTurn) -> str:
    counts = Counter(action.tool_name for action in turn.actions)
    if not counts:
        return "none"
    detail = ", ".join(f"{name} {count}" for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    return f"{sum(counts.values())} ({detail})"


def _tail(text: str, limit: int) -> str:
    text = collapse_ws(text)
    if len(text) <= limit:
        return text
    cut = text[-(limit - 1) :]
    space = cut.find(" ")
    if 0 <= space <= limit // 2:
        cut = cut[space + 1 :]
    return "…" + cut


def _turn_list(numbers: list[int]) -> str:
    label = "turn" if len(numbers) == 1 else "turns"
    return f"{label} {', '.join(str(n) for n in numbers)}"


def _render(analysis: SessionAnalysis) -> str:
    session = analysis.session
    turns = analysis.turns
    turn_label = "turn" if len(turns) == 1 else "turns"
    started = _fmt_ts(session.first_message_at or session.timestamp_start)
    ended = _fmt_ts(session.last_message_at or session.timestamp_end)

    out: list[str] = [
        f'# Handoff — {analysis.project} — "{analysis.intent}"',
        "",
        f"`{short_id(session.session_id)}` · {session.agent} · {started} → {ended} · {len(turns)} {turn_label}",
        "",
        "## Goal",
        "",
    ]
    out.extend(_goal_lines(turns) or [analysis.intent])

    out += ["", "## Decisions", ""]
    decisions = detect_decisions(turns)
    out.extend([f"- {d.text} (turn {d.turn})" for d in decisions] or [NO_DECISIONS])

    out += ["", "## Changed", ""]
    out.extend(
        [f"- `{analysis.display_path(path)}` ({_turn_list(numbers)})" for path, numbers in analysis.changed.items()]
        or ["No files changed."]
    )

    out += ["", "## Read but not changed", ""]
    read_only = analysis.read_only
    if read_only:
        file_label = "file" if len(read_only) == 1 else "files"
        shown = read_only[:MAX_READ_PATHS]
        suffix = f", first {len(shown)} shown" if len(read_only) > len(shown) else ""
        out.append(f"{len(read_only)} {file_label}{suffix}:")
        out.append("")
        out.extend(f"- `{analysis.display_path(path)}`" for path in shown)
    else:
        out.append("None.")

    out += ["", "## Open loops", ""]
    out.extend([f"- {loop}" for loop in analysis.open_loops] or ["None detected."])

    out += ["", "## Where it stopped", ""]
    tail_turns = turns[-STOPPED_TURNS:]
    if not tail_turns:
        out.append("No turns recorded.")
    for position, turn in enumerate(tail_turns):
        if position:
            out.append("")
        gist = prompt_gist(turn.prompt, _PROMPT_GIST_CHARS)
        out.append(f"**Turn {turn.number}**")
        out.append("")
        out.append(f'- User: "{gist}"' if gist else "- User: (no typed prompt)")
        out.append(f"- Actions: {_action_counts(turn)}")
        if turn.last_text.strip():
            out.append(f'- Assistant: "{_tail(turn.last_text, _REPLY_TAIL_CHARS)}"')
        else:
            out.append("- Assistant: (no reply)")
        if turn.interrupted:
            out.append("- Interrupted by the user.")

    return "\n".join(out) + "\n"


def render_brief(session: ForensicSession) -> str:
    """Render the handoff brief for a parsed session.  Deterministic."""
    return _render(analyze(session))


@dataclass
class Handoff:
    """A rendered brief plus what a caller needs to deliver and describe it."""

    session_id: str
    agent: str
    project: str
    project_root: str | None
    intent: str
    text: str

    @property
    def short_id(self) -> str:
        return short_id(self.session_id)

    @property
    def line_count(self) -> int:
        return len(self.text.splitlines())

    def confirmation(self, action: str) -> str:
        """One-line receipt, e.g. ``confirmation("copied")``."""
        return f"Brief for {self.short_id} ({self.agent}, {self.project}) {action} — {self.line_count} lines."


def build_handoff(session: ForensicSession) -> Handoff:
    """Analyse a parsed session and render its brief."""
    analysis = analyze(session)
    return Handoff(
        session_id=session.session_id,
        agent=session.agent,
        project=analysis.project,
        project_root=analysis.project_root,
        intent=analysis.intent,
        text=_render(analysis),
    )


# ---------------------------------------------------------------------------
# Selection and delivery
# ---------------------------------------------------------------------------


def pick_latest(summaries: list[SessionSummary], project: str | None = None) -> SessionSummary | None:
    """Return the most recent session that is not done (optionally within one project).

    *summaries* must be newest first and carry a status, as returned by
    :func:`riva.core.sessions.list_sessions`.
    """
    for summary in select_project(summaries, project) if project else summaries:
        if summary.status == STATUS_DONE or summary.is_empty:
            continue
        return summary
    return None


def default_handoffs_dir() -> Path:
    return Path.home() / ".config" / "riva" / "handoffs"


def save_brief(handoff: Handoff, handoffs_dir: Path | None = None) -> Path:
    """Save a brief as ``<handoffs_dir>/<session-id>.md`` (default ``~/.config/riva/handoffs``)."""
    directory = handoffs_dir or default_handoffs_dir()
    directory.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", handoff.session_id) or "session"
    path = directory / f"{name}.md"
    path.write_text(handoff.text, encoding="utf-8")
    return path


def write_brief(handoff: Handoff, out_path: Path | str) -> Path:
    """Write a brief to an arbitrary path, creating parent directories."""
    path = Path(out_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(handoff.text, encoding="utf-8")
    return path


def clipboard_command() -> list[str] | None:
    """Return the platform's copy-to-clipboard command, or ``None`` if there is none."""
    if sys.platform == "darwin":
        candidates = [["pbcopy"]]
    elif sys.platform == "win32":
        candidates = [["clip"]]
    else:
        candidates = [["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
        if os.environ.get("WAYLAND_DISPLAY"):
            candidates.insert(0, ["wl-copy"])
        else:
            candidates.append(["wl-copy"])
    for command in candidates:
        if shutil.which(command[0]):
            return command
    return None


def copy_to_clipboard(text: str) -> str:
    """Copy *text* to the system clipboard.  Returns the tool used.

    Raises :class:`HandoffError` when no clipboard tool is available or it fails.
    """
    command = clipboard_command()
    if command is None:
        raise HandoffError("no clipboard tool found (need pbcopy, clip, wl-copy, xclip or xsel)")
    try:
        subprocess.run(command, input=text.encode("utf-8"), check=True, timeout=10, capture_output=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise HandoffError(f"clipboard tool '{command[0]}' failed: {exc}") from exc
    return command[0]


def inject_brief(handoff: Handoff, project_dir: Path | str | None = None) -> Path:
    """Write the brief into ``<project root>/CLAUDE.md`` in its own marker block.

    Replaces any earlier handoff block; the rules block and user content are
    left alone.  Raises :class:`HandoffError` when the project root is unknown
    or is not a directory on this machine.
    """
    root = Path(project_dir) if project_dir else (Path(handoff.project_root) if handoff.project_root else None)
    if root is None:
        raise HandoffError("the transcript does not record a project directory, so there is no CLAUDE.md to write to")
    if not root.is_dir():
        raise HandoffError(f"project directory not found: {root}")
    return inject_handoff(handoff.text, root)
