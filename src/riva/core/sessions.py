"""Session index: what each agent session was about and whether it is finished.

Sits above :mod:`riva.core.forensic`.  The forensic parser owns everything
that is specific to one agent's transcript format; this module only reads the
parsed :class:`~riva.core.forensic.ForensicSession` and derives:

- a short *intent* for the session (from the first substantive human prompt),
- the project it belongs to,
- *open loops* — things the session visibly left unfinished,
- a heuristic status (live / idle / done / stale).

Summaries are cached in the SQLite store and re-derived only when a
transcript's ``(mtime, size)`` changes.  The cache holds metadata, counts and
the open-loop strings; transcript bodies are never stored.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from riva.core.forensic import Action, ForensicSession, QueuedPrompt, Turn, _parse_ts, _unique, parse_session

if TYPE_CHECKING:
    from riva.core.storage import RivaStorage

logger = logging.getLogger(__name__)

# Bump when the derivation rules change so cached rows are rebuilt.
INDEX_VERSION = 2

INTENT_MAX_CHARS = 80
SHORT_ID_CHARS = 8

LIVE_WINDOW_SECONDS = 120.0
STALE_AFTER_SECONDS = 24 * 3600.0

STATUS_LIVE = "live"
STATUS_IDLE = "idle"
STATUS_DONE = "done"
STATUS_STALE = "stale"
STATUSES = (STATUS_LIVE, STATUS_IDLE, STATUS_DONE, STATUS_STALE)

WRITE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")

_MAX_FAILURE_LOOPS = 3
_MAX_PENDING_LOOPS = 3
_MAX_TODO_LOOPS = 5
_FINAL_TURNS = 3  # how many trailing turns count as "the end" for dead ends


# ---------------------------------------------------------------------------
# Text cleaning
# ---------------------------------------------------------------------------

# The closing tag may repeat the opening tag's attributes (``</pasted_content id="7">``).
_PASTE_RE = re.compile(r"<pasted_content\b[^>]*>(.*?)</pasted_content\b[^>]*>", re.S)
_BLOCK_TAGS = (
    "system-reminder",
    "local-command-stdout",
    "local-command-stderr",
    "local-command-caveat",
    "command-name",
    "command-message",
    "command-args",
    "command-contents",
    "skill-format",
    "task-notification",
    "tools-used-before-summary",
    "bash-input",
    "bash-stdout",
    "bash-stderr",
    "user-prompt-submit-hook",
    "ide_opened_file",
    "ide_selection",
    "ide_diagnostics",
    "new-diagnostics",
    "persisted-output",
    "user-memory-input",
)
_BLOCK_RE = re.compile(r"<(%s)\b[^>]*>.*?</\1>" % "|".join(map(re.escape, _BLOCK_TAGS)), re.S)
_MARK_RE = re.compile(r"\[Request interrupted by user[^\]]*\]|\[Pasted text #\d+(?: \+\d+ lines)?\]|\[Image #\d+\]")
_CONT_RE = re.compile(r"^\s*This session is being continued from a previous conversation", re.I)
_SLASH_RE = re.compile(r"^/[A-Za-z][\w:-]*(\s|$)")
_INLINE_TAG_RE = re.compile(r"</?[A-Za-z][\w:-]*(?:\s[^<>]*)?>")
# Unicode-aware: a prompt in any script counts, not only Latin ones.
_WORD_RE = re.compile(r"[^\W_][\w'-]*")
_LETTERS_RE = re.compile(r"[^\W\d_]{3,}")
# Scripts written without spaces between words (CJK, kana, Thai, ...), where
# counting whitespace-separated words says nothing.
_UNSPACED_RE = re.compile(
    "[\u0e00-\u0e7f\u0e80-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"
)
_UNSPACED_MIN_CHARS = 4
_HEAD_RE = re.compile(r"^\s{0,3}#{1,3}\s+(.+?)\s*#*\s*$")
_COMMAND_NAME_RE = re.compile(r"<command-name>\s*(.*?)\s*</command-name>", re.S)
_COMMAND_ARGS_RE = re.compile(r"<command-args>\s*(.*?)\s*</command-args>", re.S)
_CODE_PREFIXES = ("{", "[", "<", "```", "$", "import ", "from ", "def ", "class ", "//", "/*")
_MD_EDGE_CHARS = "*_#>-` \t"
_MD_EMPHASIS_RE = re.compile(r"\*\*|__")
_PASTE_PLACEHOLDER = "(pasted content)"

_PASTE_LEAD_MAX_WORDS = 8
_PASTE_MIN_LINES = 4
_PASTE_TITLE_SCAN_LINES = 15


@dataclass
class CleanedPrompt:
    """A user prompt with harness boilerplate removed."""

    text: str
    pastes: list[str] = field(default_factory=list)


def clean_prompt(raw: str) -> CleanedPrompt:
    """Strip harness boilerplate from a user prompt.

    Removes wrapper blocks (system reminders, slash-command wrappers, local
    command output, task notifications), interruption and paste markers, and
    lifts ``<pasted_content>`` bodies out into ``pastes``.
    """
    pastes = [body.strip() for body in _PASTE_RE.findall(raw) if body.strip()]
    text = _PASTE_RE.sub("\n", raw)
    text = _BLOCK_RE.sub("", text)
    text = _MARK_RE.sub("", text)
    return CleanedPrompt(text=text.strip(), pastes=pastes)


def collapse_ws(text: str) -> str:
    """Collapse every whitespace run to a single space."""
    return " ".join(text.split())


def truncate_words(text: str, limit: int = INTENT_MAX_CHARS) -> str:
    """Collapse whitespace and cut *text* to *limit* chars on a word boundary."""
    text = collapse_ws(text)
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def _strip_markup(line: str) -> str:
    line = _MD_EMPHASIS_RE.sub("", _INLINE_TAG_RE.sub("", line))
    return line.strip().strip(_MD_EDGE_CHARS).strip()


def is_substantive(text: str) -> bool:
    """True when *text* reads like a request: 3+ words and a real word in it.

    Works for any script.  Text in a script written without spaces counts
    once it has a handful of letters, since it has no word boundaries to count.
    """
    if len(_UNSPACED_RE.findall(text)) >= _UNSPACED_MIN_CHARS:
        return True
    return len(_WORD_RE.findall(text)) >= 3 and bool(_LETTERS_RE.search(text))


def _nonempty_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def _paste_title(lines: list[str]) -> str | None:
    """Best title line of a pasted document: first heading, else first prose line."""
    head = lines[:_PASTE_TITLE_SCAN_LINES]
    for line in head:
        match = _HEAD_RE.match(line)
        if match:
            title = _strip_markup(match.group(1))
            if title:
                return title
    for line in head:
        if line.lstrip().startswith(_CODE_PREFIXES):
            continue
        candidate = _strip_markup(line)
        if len(_WORD_RE.findall(candidate)) >= 3:
            return candidate
    return None


def intent_from_prompt(raw: str) -> str | None:
    """Derive an intent line from one raw user prompt, or ``None`` if it has none."""
    return _intent_from_prompt(raw)[0]


def _intent_from_prompt(raw: str) -> tuple[str | None, bool]:
    """Return ``(intent, from_paste)``; *from_paste* is set when a pasted title was used."""
    cleaned = clean_prompt(raw)
    text = cleaned.text
    if not text and not cleaned.pastes:
        return None, False
    if _CONT_RE.match(text) or _SLASH_RE.match(text):
        return None, False

    lines = _nonempty_lines(text)
    first = _strip_markup(lines[0]) if lines else ""
    rest = lines[1:]

    lead_in = first.endswith(":") and len(_WORD_RE.findall(first)) <= _PASTE_LEAD_MAX_WORDS
    if lead_in or not is_substantive(first):
        paste_lines: list[str] = []
        if cleaned.pastes:
            paste_lines = _nonempty_lines(cleaned.pastes[0])
        elif len(rest) >= _PASTE_MIN_LINES:
            # A document pasted inline: when its own first line is the heading,
            # that line is the title, not a lead-in to skip.
            paste_lines = lines if _HEAD_RE.match(lines[0]) else rest
        title = _paste_title(paste_lines) if paste_lines else None
        if title:
            combined = f"{first} {title}" if lead_in else title
            return truncate_words(combined), True

    if is_substantive(first):
        return truncate_words(first), False
    joined = collapse_ws(" ".join(_strip_markup(line) for line in lines))
    if is_substantive(joined):
        return truncate_words(joined), False
    return None, False


def _is_lead_in(text: str) -> bool:
    """True when *text* only introduces what follows ("consider this new spec:")."""
    lines = _nonempty_lines(text)
    if len(lines) != 1:
        return False
    line = _strip_markup(lines[0])
    return line.endswith(":") and len(_WORD_RE.findall(line)) <= _PASTE_LEAD_MAX_WORDS


def prompt_with_pastes(cleaned: CleanedPrompt) -> str:
    """The text that stands for a prompt once its pasted blocks are lifted out.

    Typed text is kept as is.  A prompt that is only a paste, or only a
    lead-in to one, gets the pasted document's title so the turn still says
    what it was about; the paste body itself is never carried along.
    """
    text = cleaned.text
    if not cleaned.pastes or (text and not _is_lead_in(text)):
        return text
    title = _paste_title(_nonempty_lines(cleaned.pastes[0]))
    if title:
        title = truncate_words(title)
        return f"{text} {title}" if text else title
    return text or _PASTE_PLACEHOLDER


def prompt_gist(text: str, limit: int = INTENT_MAX_CHARS) -> str:
    """One-line gist of an already-cleaned prompt."""
    return truncate_words(_INLINE_TAG_RE.sub("", text), limit)


# ---------------------------------------------------------------------------
# Human turns
# ---------------------------------------------------------------------------


@dataclass
class HumanTurn:
    """One prompt the user typed, plus everything the agent did in response.

    The parser splits a transcript on every user-role event, including slash
    commands, skill bodies, task notifications and interruption markers.
    Those are folded into the human turn that precedes them, so turn numbers
    count what the user would call a turn.
    """

    number: int  # 1-based
    prompt: str  # cleaned prompt text ("" when the session opens without one)
    raw_prompt: str = ""
    pastes: list[str] = field(default_factory=list)
    parts: list[Turn] = field(default_factory=list)
    timestamp: str | None = None
    interrupted: bool = False
    ends_with_text: bool = False
    last_text: str = ""

    @property
    def actions(self) -> list[Action]:
        return [a for part in self.parts for a in part.actions]

    @property
    def thinking(self) -> list[str]:
        return [t for part in self.parts for t in part.thinking]

    @property
    def texts(self) -> list[str]:
        """Assistant reply text blocks in order (synthetic API-error replies excluded)."""
        return [text for part in self.parts for text in part.text_blocks]

    @property
    def has_reply(self) -> bool:
        return any(part.last_text for part in self.parts)

    def _absorb(self, part: Turn) -> None:
        self.parts.append(part)
        if part.actions or part.last_text or part.has_api_error:
            self.interrupted = False
            self.ends_with_text = part.ends_with_text
        if part.last_text:
            self.last_text = part.last_text
        if part.interrupted:
            self.interrupted = True


def _command_label(prompt: str) -> str:
    name = _COMMAND_NAME_RE.search(prompt)
    if not name:
        return ""
    args = _COMMAND_ARGS_RE.search(prompt)
    return collapse_ws(f"{name.group(1)} {args.group(1) if args else ''}")


def _split_queued(part: Turn) -> list[Turn]:
    """Split a parser turn at each prompt the user queued while it was running.

    The parser keeps such a turn whole; here every queued prompt starts its
    own segment, carrying the actions and replies that came after it.
    """
    if not part.queued_prompts:
        return [part]
    segments: list[Turn] = []
    prompt, kind, start = part.prompt, part.kind, part.timestamp_start
    a0 = t0 = k0 = 0
    cuts: list[tuple[int, int, int, bool, QueuedPrompt | None]] = [
        (q.actions_before, q.text_blocks_before, q.thinking_before, q.ended_with_text, q) for q in part.queued_prompts
    ]
    cuts.append((len(part.actions), len(part.text_blocks), len(part.thinking), part.ends_with_text, None))
    for a1, t1, k1, ended_with_text, queued in cuts:
        texts = part.text_blocks[t0:t1]
        last = queued is None
        segments.append(
            replace(
                part,
                prompt=prompt,
                kind=kind,
                timestamp_start=start,
                actions=part.actions[a0:a1],
                text_blocks=texts,
                thinking=part.thinking[k0:k1],
                last_text=texts[-1] if texts else "",
                ends_with_text=ended_with_text and bool(texts),
                interrupted=part.interrupted and last,
                has_api_error=part.has_api_error and last,
                queued_prompts=[],
            )
        )
        if queued is not None:
            prompt, kind, start = queued.prompt, "human", queued.timestamp
            a0, t0, k0 = a1, t1, k1
    return segments


def fold_turns(session: ForensicSession) -> list[HumanTurn]:
    """Group the parser's turns into human turns (see :class:`HumanTurn`)."""
    turns: list[HumanTurn] = []
    current: HumanTurn | None = None
    label = ""
    for part in (segment for turn in session.turns for segment in _split_queued(turn)):
        cleaned = clean_prompt(part.prompt)
        typed = cleaned.text or cleaned.pastes
        if part.kind == "human" and typed and not _CONT_RE.match(cleaned.text):
            current = HumanTurn(
                number=len(turns) + 1,
                prompt=prompt_with_pastes(cleaned),
                raw_prompt=part.prompt,
                pastes=cleaned.pastes,
                timestamp=part.timestamp_start,
            )
            turns.append(current)
        else:
            if part.kind == "command":
                label = _command_label(part.prompt) or label
            if current is None:
                # Agent activity before any typed prompt (a slash command or a
                # continued session): keep it under an unprompted first turn.
                if not (part.actions or part.last_text):
                    continue
                current = HumanTurn(number=1, prompt=label, timestamp=part.timestamp_start)
                turns.append(current)
        current._absorb(part)
    return turns


# ---------------------------------------------------------------------------
# Intent and project
# ---------------------------------------------------------------------------

_WORKTREE_RE = re.compile(r"^(.*?)/\.claude/worktrees/[^/]+(?:/.*)?$")
_WORKTREE_DIR_RE = re.compile(r"^(.*?/\.claude/worktrees/[^/]+)(?:/.*)?$")
_ENCODED_WORKTREE_RE = re.compile(r"--claude-worktrees-.*$")
_ANAPHORA_RE = re.compile(r"\b(it|this|that|these|those)\b", re.I)
_WEAK_INTENT_MAX_WORDS = 8


def short_id(session_id: str) -> str:
    return session_id[:SHORT_ID_CHARS]


def _repo_root(directory: str) -> str:
    """Return the nearest ancestor of *directory* that holds a ``.git`` entry.

    Only looks when the directory exists on this machine, and never climbs to
    the home directory or above it.  Falls back to *directory* unchanged.
    """
    try:
        start = Path(directory)
        if not start.is_absolute() or not start.is_dir():
            return directory
        home = Path.home()
        for candidate in (start, *start.parents):
            if candidate == home or candidate in home.parents:
                break
            if (candidate / ".git").exists():
                return str(candidate)
    except (OSError, RuntimeError):
        pass
    return directory


def derive_project(session: ForensicSession) -> tuple[str, str | None]:
    """Return ``(display name, project root)`` for a session.

    The root comes from the first working directory recorded in the
    transcript, with an agent worktree path folded back to its repository
    and a subdirectory folded back to the repository that contains it (when
    that directory still exists here).  Without a recorded directory the
    encoded transcript directory name is used and the root is ``None``.
    """
    raw = (session.cwd or "").rstrip("/")
    if raw:
        match = _WORKTREE_RE.match(raw)
        root = match.group(1) if match else _repo_root(raw)
        if root:
            return (root.rsplit("/", 1)[-1] or root), root

    encoded = session.project or ""
    if not encoded and session.source_file:
        encoded = Path(session.source_file).parent.name
    name = _ENCODED_WORKTREE_RE.sub("", encoded)
    home_prefix = re.sub(r"[^A-Za-z0-9]", "-", str(Path.home())) + "-"
    if name.startswith(home_prefix) and len(name) > len(home_prefix):
        name = name[len(home_prefix) :]
    return (name or encoded or "unknown"), None


def display_path(path: str, project_root: str | None, cwd: str | None = None) -> str:
    """Show *path* relative to the session's worktree or project root when inside it."""
    bases: list[str] = []
    if cwd:
        match = _WORKTREE_DIR_RE.match(cwd.rstrip("/"))
        if match:
            bases.append(match.group(1))
    if project_root:
        bases.append(project_root.rstrip("/"))
    for base in bases:
        if base and path.startswith(base + "/"):
            return path[len(base) + 1 :]
    return path


def _succeeded_write(action: Action) -> bool:
    return (
        action.tool_name in WRITE_TOOLS
        and bool(action.files_touched)
        and action.answered
        and not action.denied
        and action.is_error is not True
    )


def changed_files(turns: list[HumanTurn]) -> dict[str, list[int]]:
    """Map each file the session wrote to the turn numbers that wrote it (first-write order)."""
    changed: dict[str, list[int]] = {}
    for turn in turns:
        for action in turn.actions:
            if not _succeeded_write(action):
                continue
            for path in action.files_touched:
                numbers = changed.setdefault(path, [])
                if turn.number not in numbers:
                    numbers.append(turn.number)
    return changed


def read_only_files(turns: list[HumanTurn], changed: dict[str, list[int]]) -> list[str]:
    """Files the session opened with a read tool but never wrote (first-read order)."""
    paths = [
        path
        for turn in turns
        for action in turn.actions
        if action.tool_name == "Read" and action.is_error is not True and not action.denied
        for path in action.files_touched
    ]
    return [p for p in _unique(paths) if p not in changed]


def derive_intent(session: ForensicSession, turns: list[HumanTurn] | None = None) -> str:
    """Return a short (<= 80 chars) description of what the session set out to do.

    Derived from the first substantive human prompt.  Falls back, in order, to
    the agent-recorded session title, the first file written, the session
    slug, and the short session id.
    """
    if turns is None:
        turns = fold_turns(session)
    title = collapse_ws(session.ai_title or "")

    for turn in turns:
        intent, from_paste = _intent_from_prompt(turn.raw_prompt or turn.prompt)
        if not intent:
            continue
        if from_paste:
            return intent
        # A short opener that leans on a bare pronoun ("should we add it to …?")
        # says little on its own; the recorded title is the better label.
        if title and len(_WORD_RE.findall(intent)) <= _WEAK_INTENT_MAX_WORDS and _ANAPHORA_RE.search(intent):
            return truncate_words(title)
        return intent

    if title:
        return truncate_words(title)
    for path in changed_files(turns):
        return truncate_words(f"Edit {path.rsplit('/', 1)[-1]}")
    if session.slug:
        return truncate_words(session.slug)
    return short_id(session.session_id)


# ---------------------------------------------------------------------------
# Open loops
# ---------------------------------------------------------------------------

LOOP_UNANSWERED = "unanswered"
LOOP_INTERRUPTED = "interrupted"
LOOP_PENDING_TOOL = "pending_tool"
LOOP_FAILED_ACTION = "failed_action"
LOOP_TODO = "todo"
LOOP_DEAD_END = "dead_end"

_BARE_EXIT_RE = re.compile(r"^(?:Error:\s*)?Exit code 1\s*$")
# Markers in tests, fixtures and prose documents are quoted or illustrative far
# more often than they are unfinished work.
_TODO_SKIP_DIRS = frozenset({"test", "tests", "__tests__", "testdata", "fixtures", "doc", "docs", "examples"})
_TODO_SKIP_SUFFIXES = (".md", ".mdx", ".rst", ".txt")
_TODO_SKIP_NAME_RE = re.compile(r"^(?:test_.*|.*_test|.*\.(?:test|spec))\.[A-Za-z0-9]+$|^conftest\.py$")


@dataclass
class OpenLoop:
    """Something a session visibly left unfinished, tied to a turn."""

    kind: str
    turn: int  # 1-based human turn number
    text: str

    def __str__(self) -> str:
        return f"Turn {self.turn}: {self.text}"


def _is_failure(action: Action) -> bool:
    """A tool call that genuinely failed (not rejected by the user, not a guess).

    Without an authoritative flag only Bash failures are trusted, because the
    text heuristic fires on any output that merely mentions an error.
    """
    if not action.answered or action.success or action.denied:
        return False
    if action.is_error is not True and action.tool_name != "Bash":
        return False
    # A bare "Exit code 1" with no output is how grep/test say "no": a probe,
    # not a failure.
    if action.tool_name == "Bash" and _BARE_EXIT_RE.match(action.output_preview.strip()):
        return False
    return True


def _todo_exempt(path: str) -> bool:
    """True for files where a TODO marker is not evidence of unfinished work."""
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    if name.lower().endswith(_TODO_SKIP_SUFFIXES) or _TODO_SKIP_NAME_RE.match(name):
        return True
    return any(part.lower() in _TODO_SKIP_DIRS for part in parts[:-1])


def _is_success(action: Action) -> bool:
    return action.answered and action.success and not action.denied


def _target(action: Action) -> str:
    if action.tool_name in WRITE_TOOLS and action.files_touched:
        return action.files_touched[0]
    return action.input_summary


def detect_open_loops(
    session: ForensicSession,
    turns: list[HumanTurn] | None = None,
    project_root: str | None = None,
) -> list[OpenLoop]:
    """Find what the session left unfinished.  Favours precision over recall.

    Signals, in output order:

    1. the last prompt got no tool action and no reply, or the last turn was
       interrupted by the user;
    2. tool calls still unanswered when the transcript ends;
    3. failed tool calls never followed by a success on the same target
       (same file for write tools; any later successful command for Bash);
    4. TODO/FIXME/XXX comment markers the session wrote and did not remove
       (tests, fixtures and prose documents are not scanned);
    5. a final turn whose last tool call failed with nothing succeeding after.
    """
    if turns is None:
        turns = fold_turns(session)
    if not turns:
        return []

    def rel(path: str) -> str:
        return display_path(path, project_root, session.cwd)

    loops: list[OpenLoop] = []
    sequence: list[tuple[int, Action]] = [(turn.number, action) for turn in turns for action in turn.actions]
    turn_of = {id(action): number for number, action in sequence}

    # (1) Unanswered or interrupted last turn
    last = turns[-1]
    last_actions = last.actions
    gist = prompt_gist(last.prompt, 60)
    quoted = f' — "{gist}"' if gist else ""
    if last.interrupted:
        loops.append(OpenLoop(LOOP_INTERRUPTED, last.number, f"interrupted by the user{quoted}"))
    elif not last_actions and not last.has_reply:
        loops.append(OpenLoop(LOOP_UNANSWERED, last.number, f"prompt never answered{quoted}"))
    elif last_actions and last_actions[-1].denied and not last.ends_with_text:
        denied = last_actions[-1]
        loops.append(
            OpenLoop(
                LOOP_INTERRUPTED,
                last.number,
                f"stopped after the user rejected a {denied.tool_name} call — {prompt_gist(denied.input_summary, 60)}",
            )
        )

    # (2) Tool calls that never got a result
    for action in session.pending_actions[:_MAX_PENDING_LOOPS]:
        number = turn_of.get(id(action), last.number)
        summary = prompt_gist(rel(action.input_summary), 60)
        loops.append(OpenLoop(LOOP_PENDING_TOOL, number, f"{action.tool_name} call never got a result — {summary}"))

    # (5) is computed before (3) so a trailing failure is reported once.
    dead_end: OpenLoop | None = None
    dead_action: Action | None = None
    answered = [(number, action) for number, action in sequence if action.answered and not action.denied]
    if answered:
        number, action = answered[-1]
        if _is_failure(action) and number > len(turns) - _FINAL_TURNS:
            dead_action = action
            dead_end = OpenLoop(
                LOOP_DEAD_END,
                number,
                f"ended on a failed {action.tool_name} call — {prompt_gist(rel(_target(action)), 60)}",
            )

    # (3) Failures never followed by a success on the same target
    failures: dict[tuple[str, str], OpenLoop] = {}
    for pos, (number, action) in enumerate(sequence):
        if action is dead_action or not _is_failure(action):
            continue
        later = [a for _, a in sequence[pos + 1 :]]
        if action.tool_name in WRITE_TOOLS:
            if not action.files_touched:
                continue
            path = action.files_touched[0]
            if any(a.tool_name in WRITE_TOOLS and path in a.files_touched and _is_success(a) for a in later):
                continue
            text = f"{action.tool_name} failed on {rel(path)} and was not retried successfully"
        elif action.tool_name == "Bash":
            if any(a.tool_name == "Bash" and _is_success(a) for a in later):
                continue
            text = f"command failed with no later success — {prompt_gist(action.input_summary, 60)}"
        else:
            continue
        key = (action.tool_name, _target(action))
        failures.pop(key, None)  # keep the latest occurrence
        failures[key] = OpenLoop(LOOP_FAILED_ACTION, number, text)
    loops.extend(list(failures.values())[-_MAX_FAILURE_LOOPS:])

    # (4) TODO markers the session wrote and left in place
    markers: dict[str, list[tuple[int, str]]] = {}
    for number, action in sequence:
        if not _succeeded_write(action):
            continue
        path = action.files_touched[0]
        if project_root and not path.startswith(project_root.rstrip("/") + "/"):
            continue
        if _todo_exempt(display_path(path, project_root, session.cwd)):
            continue
        current = markers.get(path, [])
        if action.tool_name == "Write":
            current = []  # a full rewrite replaces whatever was there
        else:
            current = [(n, m) for n, m in current if m not in action.todo_removed]
        known = {m for _, m in current}
        current.extend((number, m) for m in action.todo_markers if m not in known)
        markers[path] = current
    todo_loops = [
        OpenLoop(LOOP_TODO, number, f"marker left in {rel(path)} — {marker}")
        for path, entries in markers.items()
        for number, marker in entries
    ]
    loops.extend(todo_loops[:_MAX_TODO_LOOPS])

    if dead_end is not None:
        loops.append(dead_end)
    return loops


# ---------------------------------------------------------------------------
# Analysis and summary
# ---------------------------------------------------------------------------


@dataclass
class SessionAnalysis:
    """Everything derived from one parsed session; shared by the index and the handoff brief."""

    session: ForensicSession
    turns: list[HumanTurn]
    intent: str
    project: str
    project_root: str | None
    open_loops: list[OpenLoop]
    changed: dict[str, list[int]]
    read_only: list[str]

    @property
    def ended_clean(self) -> bool:
        """The last turn ends on an assistant reply and no tool call is outstanding."""
        return bool(self.turns) and self.turns[-1].ends_with_text and not self.session.pending_actions

    def display_path(self, path: str) -> str:
        return display_path(path, self.project_root, self.session.cwd)


def analyze(session: ForensicSession) -> SessionAnalysis:
    """Derive turns, intent, project, open loops and file sets from a parsed session."""
    turns = fold_turns(session)
    project, project_root = derive_project(session)
    changed = changed_files(turns)
    return SessionAnalysis(
        session=session,
        turns=turns,
        intent=derive_intent(session, turns),
        project=project,
        project_root=project_root,
        open_loops=detect_open_loops(session, turns, project_root),
        changed=changed,
        read_only=read_only_files(turns, changed),
    )


def compute_status(*, mtime: float, now: float, ended_clean: bool, open_loops: int) -> str:
    """Classify a session.  Heuristic: it only sees the transcript.

    - ``live``: transcript modified less than 2 minutes ago;
    - ``done``: the last turn ends on an assistant reply, no tool call is
      pending and no open loop was detected;
    - ``stale``: not done and untouched for more than 24 hours;
    - ``idle``: anything else.
    """
    age = now - mtime
    if age < LIVE_WINDOW_SECONDS:
        return STATUS_LIVE
    if ended_clean and open_loops == 0:
        return STATUS_DONE
    if age > STALE_AFTER_SECONDS:
        return STATUS_STALE
    return STATUS_IDLE


@dataclass
class SessionSummary:
    """Index row for one session: metadata, counts and open-loop strings only."""

    session_id: str
    source_file: str
    mtime_ns: int
    size_bytes: int
    agent: str = "Claude Code"
    slug: str | None = None
    title: str | None = None  # agent-recorded session title
    intent: str = ""
    project: str = ""  # display name
    project_root: str | None = None
    project_dir: str | None = None  # transcript directory name
    started_at: str | None = None
    ended_at: str | None = None
    turns: int = 0
    actions: int = 0
    files_read: int = 0
    files_written: int = 0
    pending_tools: int = 0
    ended_clean: bool = False
    open_loops: list[str] = field(default_factory=list)
    status: str = ""  # filled in by list_sessions / with_status

    @property
    def short_id(self) -> str:
        return short_id(self.session_id)

    @property
    def handle(self) -> str:
        """Short identifier to show and to pass back: the start of the transcript's file name.

        That is the session id for every transcript seen so far; when a
        transcript's events carry a different id, the file name is what stays
        unique and what ``riva forensic`` resolves.
        """
        return short_id(self.stem or self.session_id)

    @property
    def stem(self) -> str:
        return Path(self.source_file).stem if self.source_file else ""

    @property
    def mtime(self) -> float:
        return self.mtime_ns / 1e9

    @property
    def last_activity(self) -> float:
        """Epoch seconds of the last message in the transcript.

        The file's modification time is only the fallback: reopening a
        session touches the file long after anything was said in it.
        """
        parsed = _parse_ts(self.ended_at) if self.ended_at else None
        if parsed is None:
            return self.mtime
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()

    @property
    def open_loop_count(self) -> int:
        return len(self.open_loops)

    @property
    def is_empty(self) -> bool:
        """No human turn and no agent activity (e.g. a session that only ran ``/model``)."""
        return self.turns == 0 and self.actions == 0

    @property
    def project_key(self) -> str:
        return self.project_root or self.project_dir or self.project

    def with_status(self, now: float) -> SessionSummary:
        self.status = compute_status(
            mtime=self.mtime,
            now=now,
            ended_clean=self.ended_clean,
            open_loops=len(self.open_loops),
        )
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "short_id": self.short_id,
            "agent": self.agent,
            "status": self.status,
            "intent": self.intent,
            "project": self.project,
            "project_path": self.project_root,
            "project_root": self.project_root,
            "project_dir": self.project_dir,
            "slug": self.slug,
            "title": self.title,
            "source_file": self.source_file,
            "last_activity": _iso_utc(self.last_activity),
            "modified_at": _iso_utc(self.mtime),
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "turns": self.turns,
            "actions": self.actions,
            "files_read": self.files_read,
            "files_written": self.files_written,
            "pending_tools": self.pending_tools,
            "open_loop_count": self.open_loop_count,
            "open_loops": list(self.open_loops),
        }


def _iso_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(timespec="seconds")


def summarize(session: ForensicSession, *, mtime_ns: int, size_bytes: int) -> SessionSummary:
    """Build the index row for a parsed session."""
    analysis = analyze(session)
    source = session.source_file or ""
    return SessionSummary(
        session_id=session.session_id,
        source_file=source,
        mtime_ns=mtime_ns,
        size_bytes=size_bytes,
        agent=session.agent,
        slug=session.slug,
        title=collapse_ws(session.ai_title)[:INTENT_MAX_CHARS] if session.ai_title else None,
        intent=analysis.intent,
        project=analysis.project,
        project_root=analysis.project_root,
        project_dir=Path(source).parent.name if source else session.project,
        started_at=session.first_message_at or session.timestamp_start,
        ended_at=session.last_message_at or session.timestamp_end,
        turns=len(analysis.turns),
        actions=sum(len(turn.actions) for turn in analysis.turns),
        files_read=len(analysis.read_only),
        files_written=len(analysis.changed),
        pending_tools=len(session.pending_actions),
        ended_clean=analysis.ended_clean,
        open_loops=[str(loop) for loop in analysis.open_loops],
    )


# ---------------------------------------------------------------------------
# Index (SQLite cache)
# ---------------------------------------------------------------------------

_SUMMARY_COLUMNS = (
    "session_id",
    "mtime_ns",
    "size_bytes",
    "agent",
    "slug",
    "title",
    "intent",
    "project",
    "project_root",
    "project_dir",
    "started_at",
    "ended_at",
    "turns",
    "actions",
    "files_read",
    "files_written",
    "pending_tools",
    "ended_clean",
    "open_loops",
)


@dataclass
class IndexStats:
    """What one index refresh did."""

    total: int = 0
    parsed: int = 0
    cached: int = 0
    pruned: int = 0
    failed: int = 0  # transcripts that could not be parsed and were skipped

    def to_dict(self) -> dict[str, int]:
        return {
            "total": self.total,
            "parsed": self.parsed,
            "cached": self.cached,
            "pruned": self.pruned,
            "failed": self.failed,
        }


def discover_transcripts(config_dir: Path | None = None) -> list[Path]:
    """Find main session transcripts under ``<config_dir>/projects`` (default ``~/.claude``).

    This is the one place that knows where an agent keeps its transcripts;
    subagent transcripts are skipped.
    """
    config_dir = config_dir or Path.home() / ".claude"
    projects_dir = config_dir / "projects"
    if not projects_dir.is_dir():
        return []
    try:
        files = [p for p in projects_dir.glob("*/*.jsonl") if "subagents" not in p.parts]
    except OSError:
        return []
    return sorted(files)


def _row_to_summary(row: dict) -> SessionSummary:
    return SessionSummary(source_file=row["file_path"], **{col: row[col] for col in _SUMMARY_COLUMNS})


def _summary_to_row(summary: SessionSummary) -> dict[str, Any]:
    row: dict[str, Any] = {col: getattr(summary, col) for col in _SUMMARY_COLUMNS}
    row["file_path"] = summary.source_file
    return row


def refresh_index(
    storage: RivaStorage,
    config_dir: Path | None = None,
    *,
    force: bool = False,
) -> tuple[list[SessionSummary], IndexStats]:
    """Bring the cached index in line with the transcripts on disk.

    A transcript is re-parsed only when its ``(mtime, size)`` changed (or
    *force* is set).  Rows whose transcript no longer exists are pruned.
    A transcript that cannot be parsed is skipped (and counted in the stats)
    so one bad file never hides the rest.  Returns the summaries for
    *config_dir*, most recent activity first, without a status.
    """
    stats = IndexStats()
    cached = {row["file_path"]: row for row in storage.get_session_index()}
    summaries: list[SessionSummary] = []
    seen: set[str] = set()

    for path in discover_transcripts(config_dir):
        try:
            stat = path.stat()
        except OSError:
            continue
        key = str(path)
        seen.add(key)
        row = cached.get(key)
        if (
            not force
            and row is not None
            and row["mtime_ns"] == stat.st_mtime_ns
            and row["size_bytes"] == stat.st_size
            and row.get("index_version") == INDEX_VERSION
        ):
            summaries.append(_row_to_summary(row))
            stats.cached += 1
            continue
        try:
            summary = summarize(parse_session(path), mtime_ns=stat.st_mtime_ns, size_bytes=stat.st_size)
        except Exception:  # a transcript in a shape the parser does not know
            logger.warning("Skipping unreadable transcript %s", path, exc_info=True)
            stats.failed += 1
            if row is not None:
                storage.delete_session_index([key])
            continue
        summary.source_file = key
        storage.upsert_session_index(index_version=INDEX_VERSION, **_summary_to_row(summary))
        summaries.append(summary)
        stats.parsed += 1

    gone = [fp for fp in cached if fp not in seen and not Path(fp).is_file()]
    stats.pruned = storage.delete_session_index(gone)

    summaries.sort(key=lambda s: (-s.last_activity, -s.mtime_ns, s.session_id))
    stats.total = len(summaries)
    return summaries, stats


def reindex(storage: RivaStorage, config_dir: Path | None = None) -> IndexStats:
    """Drop the cached index and rebuild it from the transcripts."""
    storage.clear_session_index()
    return refresh_index(storage, config_dir, force=True)[1]


# ---------------------------------------------------------------------------
# Listing, filtering, grouping, resolution
# ---------------------------------------------------------------------------

_SINCE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhdw])\s*$", re.I)
_SINCE_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0, "w": 604800.0}


def parse_since(value: str) -> float:
    """Parse a look-back window such as ``2d``, ``12h`` or ``30m`` into seconds.

    Raises :class:`ValueError` on anything else.
    """
    match = _SINCE_RE.match(value)
    if not match:
        raise ValueError(f"invalid duration '{value}' (use e.g. 30m, 12h, 2d, 1w)")
    return float(match.group(1)) * _SINCE_UNITS[match.group(2).lower()]


def matches_project(summary: SessionSummary, project: str) -> bool:
    """Case-insensitive substring match on the project name, root or transcript directory."""
    needle = project.lower()
    return any(
        needle in (value or "").lower() for value in (summary.project, summary.project_root, summary.project_dir)
    )


def select_project(summaries: list[SessionSummary], project: str) -> list[SessionSummary]:
    """Return the sessions of the project called *project*, keeping their order.

    A project whose name or root path equals *project* (case-insensitive)
    wins outright, so ``api`` selects ``api`` and not ``api-gateway`` too.
    Only when nothing matches exactly is it treated as a substring.
    """
    needle = project.strip().lower().rstrip("/")
    exact = [
        s for s in summaries if needle and needle in (s.project.lower(), (s.project_root or "").lower().rstrip("/"))
    ]
    if exact:
        return exact
    return [s for s in summaries if matches_project(s, project)]


def filter_sessions(
    summaries: list[SessionSummary],
    *,
    now: float,
    project: str | None = None,
    since: float | None = None,
    status: str | None = None,
    limit: int | None = None,
    include_empty: bool = False,
) -> list[SessionSummary]:
    """Filter summaries (already carrying a status), keeping their order.

    *project* is matched as in :func:`select_project`.  *since* is a look-back
    window in seconds, measured against the last message of each session;
    *limit* applies after the other filters.
    """
    result: list[SessionSummary] = []
    for summary in select_project(summaries, project) if project else summaries:
        if not include_empty and summary.is_empty:
            continue
        if since is not None and summary.last_activity < now - since:
            continue
        if status and summary.status != status.lower():
            continue
        result.append(summary)
        if limit is not None and limit > 0 and len(result) >= limit:
            break
    return result


def list_sessions(
    storage: RivaStorage,
    config_dir: Path | None = None,
    *,
    now: float | None = None,
    project: str | None = None,
    since: float | None = None,
    status: str | None = None,
    limit: int | None = None,
    include_empty: bool = False,
) -> list[SessionSummary]:
    """Refresh the index and return matching sessions, newest first, with a status.

    Sessions with no human turn and no agent activity are hidden unless
    *include_empty* is set (pass it when resolving an identifier).
    """
    if now is None:
        now = time.time()
    summaries, _ = refresh_index(storage, config_dir)
    for summary in summaries:
        summary.with_status(now)
    return filter_sessions(
        summaries,
        now=now,
        project=project,
        since=since,
        status=status,
        limit=limit,
        include_empty=include_empty,
    )


@dataclass
class ProjectGroup:
    """Sessions of one project, newest first."""

    project: str
    project_root: str | None
    sessions: list[SessionSummary] = field(default_factory=list)


def group_by_project(summaries: list[SessionSummary]) -> list[ProjectGroup]:
    """Group summaries by project, keeping input order within and across groups.

    With newest-first input, groups come out ordered by their newest session.
    """
    groups: dict[str, ProjectGroup] = {}
    for summary in summaries:
        group = groups.get(summary.project_key)
        if group is None:
            group = ProjectGroup(project=summary.project, project_root=summary.project_root)
            groups[summary.project_key] = group
        group.sessions.append(summary)
    return list(groups.values())


def resolve_ident(summaries: list[SessionSummary], ident: str) -> list[SessionSummary]:
    """Return every session matching *ident*; the caller reports 0 or 2+ matches.

    Tried in order, stopping at the first rule that matches anything: the
    word ``latest``, a full session id, a session-id prefix, an exact slug,
    then a case-insensitive substring of the slug, title or intent.  The
    transcript's file name is tried before the id recorded inside it: the two
    are normally equal, and the file name is the one that is always unique.
    """
    needle = ident.strip().lower()
    if not needle:
        return []
    if needle == "latest":
        return [s for s in summaries if not s.is_empty][:1] or summaries[:1]

    for exact in (lambda s: s.stem.lower() == needle, lambda s: s.session_id.lower() == needle):
        found = [s for s in summaries if exact(s)]
        if found:
            return found
    for prefix in (lambda s: s.stem.lower().startswith(needle), lambda s: s.session_id.lower().startswith(needle)):
        found = [s for s in summaries if prefix(s)]
        if found:
            return found
    by_slug = [s for s in summaries if s.slug and s.slug.lower() == needle]
    if by_slug:
        return by_slug
    return [s for s in summaries if any(needle in (value or "").lower() for value in (s.slug, s.title, s.intent))]


def load_session(summary: SessionSummary) -> ForensicSession:
    """Parse the full transcript behind an index row."""
    return parse_session(summary.source_file)
