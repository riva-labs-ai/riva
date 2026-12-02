"""Tests for riva.core.handoff and the handoff marker block in riva.core.rules."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from riva.core import handoff
from riva.core.forensic import parse_session
from riva.core.handoff import (
    NO_DECISIONS,
    HandoffError,
    build_handoff,
    copy_to_clipboard,
    detect_decisions,
    inject_brief,
    pick_latest,
    render_brief,
    save_brief,
    write_brief,
)
from riva.core.rules import (
    HANDOFF_MARKER_BEGIN,
    HANDOFF_MARKER_END,
    MARKER_BEGIN,
    MARKER_END,
    RuleSet,
    inject_handoff,
    inject_rules_claude_code,
    remove_all_injected,
    remove_injected_handoff,
    remove_injected_rules,
)
from riva.core.sessions import SessionSummary, fold_turns
from tests.transcript_fixtures import Transcript, simple_session

SECTIONS = ["## Goal", "## Decisions", "## Changed", "## Read but not changed", "## Open loops", "## Where it stopped"]


def _parse(transcript: Transcript, tmp_path: Path):
    return parse_session(transcript.write(tmp_path / f"{transcript.session_id}.jsonl"))


def _section(brief: str, heading: str) -> str:
    body = brief.split(f"{heading}\n", 1)[1]
    return body.split("\n## ", 1)[0].strip()


def _rich_session() -> Transcript:
    t = Transcript(session_id="a1b2c3d4-0000-4000-8000-000000000000", cwd="/work/shop-api")
    t.user("Add retry logic to the upload client\n\nUse exponential backoff and cap it at five attempts.")
    t.think("The client has no retry hook. I'll use a small wrapper rather than patching every call site.")
    t.read("/work/shop-api/src/client.py")
    t.read("/work/shop-api/README.md")
    t.edit("/work/shop-api/src/client.py")
    t.say("I decided to keep the retry policy in one helper. Going with exponential backoff capped at five tries.")
    t.user("Also cover it with a unit test that simulates two failures")
    t.write_file("/work/shop-api/tests/test_client.py", "def test_retry():\n    assert True\n")
    t.edit("/work/shop-api/src/client.py")
    t.bash("pytest -q", "2 passed")
    t.say("Added the test and it passes. The helper lives in src/client.py.")
    return t


def _decisions(tmp_path: Path, *replies: str, thinking: str | None = None) -> list[str]:
    t = Transcript().user("do the work on the importer")
    if thinking:
        t.think(thinking)
    for reply in replies:
        t.say(reply)
    return [d.text for d in detect_decisions(fold_turns(_parse(t, tmp_path)))]


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


class TestDecisions:
    @pytest.mark.parametrize(
        "sentence",
        [
            "I decided to store the cursor in the database.",
            "Going with a single worker process for now.",
            "We'll use SQLite for the local cache.",
            "I'll use the existing retry helper here.",
            "I’ll use the existing retry helper here.",
            "I kept the old flag instead of renaming it.",
            "Rather than adding a dependency, I am using the standard library.",
            "We have decided against a background thread.",
            "I'm going with the simpler schema for now.",
            "Yes, but rather than copying the file, move the state to a shared bucket.",
            "The index page is now the dashboard instead of the login screen.",
            "Injection now replaces the block in place rather than appending a new one.",
        ],
    )
    def test_cue_phrases(self, tmp_path, sentence):
        assert _decisions(tmp_path, f"Some context first. {sentence} More detail follows here.") == [sentence]

    @pytest.mark.parametrize("tag", ["DECISION", "CONVENTION", "CONSTRAINT"])
    def test_explicit_tags(self, tmp_path, tag):
        assert _decisions(tmp_path, f"Notes:\n\n- **{tag}:** timestamps are stored in UTC") == [
            f"{tag}: timestamps are stored in UTC"
        ]

    @pytest.mark.parametrize(
        "text",
        [
            "The function returns None instead of raising.",
            "The help text explains how each status is decided.",
            "Once everything is done the command errors instead of choosing one.",
            "A finished session is picked as not done, so it exits rather than falling back.",
            "Instead of returning null, the function throws an error.",
            "Errors are readable instead of tracebacks.",
            "Everything is going with the flow of the existing module layout.",
            "Should I use a queue instead of a thread pool here?",
            "Have you decided which database we should target?",
            "The tests pass and the build is green.",
            "```\n# I decided to keep this line of code\nx = going_with(1)\n```",
            "| I decided to use a table | going with pipes |",
            "> I decided this in the quoted text above",
            "decided.",
        ],
    )
    def test_non_decisions(self, tmp_path, text):
        assert _decisions(tmp_path, text) == []

    def test_one_sentence_each_and_deduped(self, tmp_path):
        found = _decisions(
            tmp_path,
            "I decided to cache the index. It is fast. I decided to cache the index!",
            "Going with mtime plus size as the cache key.",
            "i decided to cache the index.",
        )
        assert found == ["I decided to cache the index.", "Going with mtime plus size as the cache key."]

    def test_thinking_is_a_source(self, tmp_path):
        t = Transcript().user("do the work on the importer")
        t.think("I'll use a generator here so memory stays flat.")
        t.say("Done.")
        decisions = detect_decisions(fold_turns(_parse(t, tmp_path)))
        assert [(d.turn, d.source) for d in decisions] == [(1, "thinking")]

    def test_cites_the_turn(self, tmp_path):
        t = Transcript().user("first look at the importer code").say("Looked.")
        t.user("now choose a storage layout for it").say("Going with one table per tenant.")
        decisions = detect_decisions(fold_turns(_parse(t, tmp_path)))
        assert [(d.turn, d.text) for d in decisions] == [(2, "Going with one table per tenant.")]

    def test_cap_prefers_tags_then_replies_then_thinking(self, tmp_path):
        t = Transcript().user("plan the whole migration end to end")
        t.think(" ".join(f"I'll use thinking option number {i}." for i in range(6)))
        t.say(" ".join(f"Going with reply option number {i}." for i in range(8)))
        t.say("DECISION: the tagged one always survives")
        decisions = detect_decisions(fold_turns(_parse(t, tmp_path)))
        assert len(decisions) == 10
        sources = [d.source for d in decisions]
        assert sources.count("tag") == 1 and sources.count("text") == 8 and sources.count("thinking") == 1
        # Output keeps source order: the turn's replies, then its thinking.
        assert decisions[-2].text == "DECISION: the tagged one always survives"
        assert decisions[-1].source == "thinking"

    def test_long_sentence_is_bounded(self, tmp_path):
        found = _decisions(tmp_path, "I decided to " + "really " * 80 + "do it.")
        assert len(found) == 1 and len(found[0]) <= 220 and found[0].endswith("…")

    def test_api_error_text_is_ignored(self, tmp_path):
        t = Transcript().user("do the work on the importer").api_error("I decided nothing because you are logged out.")
        assert detect_decisions(fold_turns(_parse(t, tmp_path))) == []


# ---------------------------------------------------------------------------
# Brief
# ---------------------------------------------------------------------------


class TestBrief:
    def test_header_and_section_order(self, tmp_path):
        brief = render_brief(_parse(_rich_session(), tmp_path))
        lines = brief.splitlines()
        assert lines[0] == '# Handoff — shop-api — "Add retry logic to the upload client"'
        assert lines[2] == "`a1b2c3d4` · Claude Code · 2026-03-01 10:00 UTC → 2026-03-01 10:00 UTC · 2 turns"
        assert [line for line in lines if line.startswith("## ")] == SECTIONS
        assert brief.endswith("\n") and not brief.endswith("\n\n")

    def test_deterministic(self, tmp_path):
        path = _rich_session().write(tmp_path / "s.jsonl")
        first = render_brief(parse_session(path))
        second = render_brief(parse_session(path))
        assert first == second
        assert first.encode() == build_handoff(parse_session(path)).text.encode()

    def test_independent_of_clock_mtime_and_timezone(self, tmp_path, monkeypatch):
        path = _rich_session().write(tmp_path / "s.jsonl", mtime=1_000_000_000)
        first = render_brief(parse_session(path))

        os.utime(path, (1_900_000_000, 1_900_000_000))
        monkeypatch.setattr(time, "time", lambda: 4_000_000_000.0)
        monkeypatch.setenv("TZ", "Asia/Kolkata")
        if hasattr(time, "tzset"):
            time.tzset()
        try:
            assert render_brief(parse_session(path)) == first
        finally:
            monkeypatch.undo()
            if hasattr(time, "tzset"):
                time.tzset()

    def test_goal(self, tmp_path):
        goal = _section(render_brief(_parse(_rich_session(), tmp_path)), "## Goal")
        assert goal.splitlines() == [
            "- Add retry logic to the upload client Use exponential backoff and cap it at five attempts. (turn 1)",
            "- Also cover it with a unit test that simulates two failures (turn 2)",
        ]

    def test_goal_single_turn_is_a_paragraph(self, tmp_path):
        goal = _section(render_brief(_parse(simple_session(), tmp_path)), "## Goal")
        assert goal == "Add retry logic to the upload client"

    def test_goal_skips_boilerplate_duplicates_and_small_talk(self, tmp_path):
        t = Transcript()
        t.user("<local-command-caveat>Caveat</local-command-caveat>", isMeta=True)
        t.user("<system-reminder>be nice</system-reminder>Port the billing job to the new queue").api_error()
        t.user("<command-name>/login</command-name>")
        t.user("Port the billing job to the new queue").say("Ported.")
        t.user("how do I test this?").say("Run the suite.")
        t.user("thanks").say("Welcome.")
        goal = _section(render_brief(_parse(t, tmp_path)), "## Goal")
        assert goal == "Port the billing job to the new queue"

    def test_goal_keeps_one_copy_of_a_prompt_retyped_with_additions(self, tmp_path):
        t = Transcript()
        t.user("Build the importer for the vendor price lists").say("Starting.")
        t.user("Also make the importer skip rows that have no price").interrupt()
        t.user("Also make the importer skip rows that have no price, and log them").say("Done.")
        goal = _section(render_brief(_parse(t, tmp_path)), "## Goal")
        assert goal.count("skip rows") == 1
        assert "and log them (turn 3)" in goal

    def test_goal_is_bounded(self, tmp_path):
        t = Transcript().user("Rework the exporter. " + "It needs many changes. " * 100).say("Ok.")
        goal = _section(render_brief(_parse(t, tmp_path)), "## Goal")
        assert len(goal) <= 400 and goal.endswith("…")

    def test_decisions_section(self, tmp_path):
        decisions = _section(render_brief(_parse(_rich_session(), tmp_path)), "## Decisions")
        assert decisions.splitlines() == [
            "- I decided to keep the retry policy in one helper. (turn 1)",
            "- Going with exponential backoff capped at five tries. (turn 1)",
            "- I'll use a small wrapper rather than patching every call site. (turn 1)",
        ]

    def test_changed_is_relative_with_turn_numbers(self, tmp_path):
        changed = _section(render_brief(_parse(_rich_session(), tmp_path)), "## Changed")
        assert changed.splitlines() == ["- `src/client.py` (turns 1, 2)", "- `tests/test_client.py` (turn 2)"]

    def test_changed_outside_root_stays_absolute(self, tmp_path):
        t = Transcript().user("write the scratch notes file")
        t.write_file("/var/notes/todo.md").say("Written.")
        assert _section(render_brief(_parse(t, tmp_path)), "## Changed") == "- `/var/notes/todo.md` (turn 1)"

    def test_read_but_not_changed(self, tmp_path):
        read = _section(render_brief(_parse(_rich_session(), tmp_path)), "## Read but not changed")
        assert read.splitlines() == ["1 file:", "", "- `README.md`"]

    def test_read_list_is_collapsed(self, tmp_path):
        t = Transcript().user("survey the whole package for me")
        for i in range(14):
            t.read(f"/work/demo/mod{i:02d}.py")
        t.say("Surveyed.")
        read = _section(render_brief(_parse(t, tmp_path)), "## Read but not changed").splitlines()
        assert read[0] == "14 files, first 10 shown:"
        assert len([line for line in read if line.startswith("- ")]) == 10
        assert read[-1] == "- `mod09.py`"

    def test_empty_sections(self, tmp_path):
        brief = render_brief(_parse(simple_session(), tmp_path))
        assert _section(brief, "## Decisions") == NO_DECISIONS
        assert _section(brief, "## Changed") == "No files changed."
        assert _section(brief, "## Read but not changed") == "None."
        assert _section(brief, "## Open loops") == "None detected."

    def test_open_loops_section(self, tmp_path):
        t = simple_session()
        t.user("now wire it into the scheduler")
        t.tool_use("Bash", {"command": "make wire", "description": "Wire scheduler"})
        loops = _section(render_brief(_parse(t, tmp_path)), "## Open loops")
        assert loops == "- Turn 2: Bash call never got a result — Wire scheduler"

    def test_where_it_stopped(self, tmp_path):
        t = _rich_session()
        t.user("third thing: bump the version number").interrupt()
        stopped = _section(render_brief(_parse(t, tmp_path)), "## Where it stopped")
        assert stopped.splitlines() == [
            "**Turn 2**",
            "",
            '- User: "Also cover it with a unit test that simulates two failures"',
            "- Actions: 3 (Bash 1, Edit 1, Write 1)",
            '- Assistant: "Added the test and it passes. The helper lives in src/client.py."',
            "",
            "**Turn 3**",
            "",
            '- User: "third thing: bump the version number"',
            "- Actions: none",
            "- Assistant: (no reply)",
            "- Interrupted by the user.",
        ]

    def test_where_it_stopped_shows_reply_tail_not_folded_boilerplate(self, tmp_path):
        t = Transcript().user("summarise the audit findings for me")
        t.say("Start of reply. " + "filler words " * 60 + "The final sentence is here.")
        t.user_blocks("SKILLBODY " * 500, isMeta=True)
        t.user(
            "<task-notification><result>NOTIFY " + "x" * 5000 + "</result></task-notification>", origin={"kind": "x"}
        )
        stopped = _section(render_brief(_parse(t, tmp_path)), "## Where it stopped")
        assert "SKILLBODY" not in stopped and "NOTIFY" not in stopped
        assert '- User: "summarise the audit findings for me"' in stopped
        reply = [line for line in stopped.splitlines() if line.startswith("- Assistant:")][0]
        assert reply.startswith('- Assistant: "…') and reply.endswith('The final sentence is here."')
        assert len(reply) < 330

    def test_session_without_turns(self, tmp_path):
        t = Transcript(session_id="feedc0de-0000-4000-8000-000000000000").user("<command-name>/model</command-name>")
        brief = render_brief(_parse(t, tmp_path))
        assert brief.splitlines()[0] == '# Handoff — demo — "feedc0de"'
        assert "· 0 turns" in brief
        assert _section(brief, "## Where it stopped") == "No turns recorded."


class TestHandoffObject:
    def test_fields_and_confirmation(self, tmp_path):
        h = build_handoff(_parse(_rich_session(), tmp_path))
        assert (h.short_id, h.agent, h.project, h.project_root) == (
            "a1b2c3d4",
            "Claude Code",
            "shop-api",
            "/work/shop-api",
        )
        assert h.line_count == len(h.text.splitlines())
        assert h.confirmation("copied") == f"Brief for a1b2c3d4 (Claude Code, shop-api) copied — {h.line_count} lines."


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------


class TestSaveAndWrite:
    def test_save_to_injected_directory(self, tmp_path):
        h = build_handoff(_parse(_rich_session(), tmp_path))
        path = save_brief(h, tmp_path / "handoffs")
        assert path == tmp_path / "handoffs" / "a1b2c3d4-0000-4000-8000-000000000000.md"
        assert path.read_text(encoding="utf-8") == h.text

    def test_save_overwrites_previous_brief(self, tmp_path):
        h = build_handoff(_parse(_rich_session(), tmp_path))
        save_brief(h, tmp_path / "handoffs")
        save_brief(h, tmp_path / "handoffs")
        assert len(list((tmp_path / "handoffs").iterdir())) == 1

    def test_default_directory_follows_home(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        h = build_handoff(_parse(simple_session(), tmp_path))
        assert save_brief(h).parent == tmp_path / ".config" / "riva" / "handoffs"

    def test_unsafe_session_id_cannot_escape_the_directory(self, tmp_path):
        h = build_handoff(_parse(simple_session(session_id="../../evil"), tmp_path / "t"))
        path = save_brief(h, tmp_path / "handoffs")
        assert path.parent == tmp_path / "handoffs"

    def test_write_brief_creates_parents(self, tmp_path):
        h = build_handoff(_parse(simple_session(), tmp_path))
        path = write_brief(h, tmp_path / "out" / "deep" / "brief.md")
        assert path.read_text(encoding="utf-8") == h.text


class TestClipboard:
    def test_no_tool_is_a_clean_error(self, monkeypatch):
        monkeypatch.setattr(handoff.shutil, "which", lambda name: None)
        with pytest.raises(HandoffError, match="no clipboard tool"):
            copy_to_clipboard("text")

    def test_copies_through_the_platform_tool(self, monkeypatch):
        seen: dict = {}

        def fake_run(command, **kwargs):
            seen["command"] = command
            seen["input"] = kwargs["input"]

        monkeypatch.setattr(handoff.sys, "platform", "darwin")
        monkeypatch.setattr(handoff.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(handoff.subprocess, "run", fake_run)
        assert copy_to_clipboard("héllo") == "pbcopy"
        assert seen == {"command": ["pbcopy"], "input": "héllo".encode()}

    @pytest.mark.parametrize(
        ("platform", "wayland", "available", "expected"),
        [
            ("win32", False, {"clip"}, "clip"),
            ("linux", False, {"xclip", "wl-copy"}, "xclip"),
            ("linux", True, {"xclip", "wl-copy"}, "wl-copy"),
            ("linux", False, {"wl-copy"}, "wl-copy"),
            ("linux", False, {"xsel"}, "xsel"),
        ],
    )
    def test_platform_selection(self, monkeypatch, platform, wayland, available, expected):
        monkeypatch.setattr(handoff.sys, "platform", platform)
        monkeypatch.setattr(handoff.shutil, "which", lambda name: name if name in available else None)
        if wayland:
            monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        else:
            monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        command = handoff.clipboard_command()
        assert command is not None and command[0] == expected

    def test_tool_failure_is_a_clean_error(self, monkeypatch):
        def boom(command, **kwargs):
            raise OSError("broken pipe")

        monkeypatch.setattr(handoff.shutil, "which", lambda name: name)
        monkeypatch.setattr(handoff.subprocess, "run", boom)
        with pytest.raises(HandoffError, match="failed"):
            copy_to_clipboard("text")


class TestPickLatest:
    def _row(self, sid: str, status: str, project: str = "shop-api", turns: int = 1) -> SessionSummary:
        return SessionSummary(
            session_id=sid,
            source_file=f"/{sid}",
            mtime_ns=1,
            size_bytes=1,
            project=project,
            turns=turns,
            status=status,
        )

    def test_skips_done_sessions(self):
        rows = [self._row("a", "done"), self._row("b", "idle"), self._row("c", "stale")]
        picked = pick_latest(rows)
        assert picked is not None and picked.session_id == "b"

    def test_live_counts_as_not_done(self):
        picked = pick_latest([self._row("a", "live"), self._row("b", "idle")])
        assert picked is not None and picked.session_id == "a"

    def test_exact_project_name_wins_over_substring(self):
        rows = [self._row("a", "idle", "riva-web"), self._row("b", "idle", "riva")]
        picked = pick_latest(rows, project="riva")
        assert picked is not None and picked.session_id == "b"
        picked = pick_latest(rows, project="riv")
        assert picked is not None and picked.session_id == "a"

    def test_project_filter(self):
        rows = [self._row("a", "idle", "web-ui"), self._row("b", "done"), self._row("c", "stale")]
        picked = pick_latest(rows, project="SHOP")
        assert picked is not None and picked.session_id == "c"

    def test_empty_sessions_are_skipped(self):
        picked = pick_latest([self._row("a", "idle", turns=0), self._row("b", "idle")])
        assert picked is not None and picked.session_id == "b"

    def test_none_when_everything_is_done(self):
        assert pick_latest([self._row("a", "done")]) is None
        assert pick_latest([]) is None


# ---------------------------------------------------------------------------
# CLAUDE.md marker block
# ---------------------------------------------------------------------------


def _rules(text: str = "Use type hints.") -> RuleSet:
    path = Path("coding.md")
    return RuleSet(files=[path], contents={"coding.md": text})


USER_TEXT = "# My Project\n\nNotes the user wrote.\n\n- keep me\n"


class TestMarkers:
    def test_markers_are_distinct(self):
        assert HANDOFF_MARKER_BEGIN != MARKER_BEGIN and HANDOFF_MARKER_END != MARKER_END
        for rules_marker in (MARKER_BEGIN, MARKER_END):
            assert rules_marker not in HANDOFF_MARKER_BEGIN
            assert rules_marker not in HANDOFF_MARKER_END

    def test_creates_file(self, tmp_path):
        target = inject_handoff("# Handoff\n\nbody\n", tmp_path)
        assert target == tmp_path / "CLAUDE.md"
        assert target.read_text() == f"{HANDOFF_MARKER_BEGIN}\n# Handoff\n\nbody\n{HANDOFF_MARKER_END}\n"

    def test_appends_after_user_content(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_handoff("brief one", tmp_path)
        text = (tmp_path / "CLAUDE.md").read_text()
        assert text == f"{USER_TEXT}\n{HANDOFF_MARKER_BEGIN}\nbrief one\n{HANDOFF_MARKER_END}\n"

    def test_new_handoff_replaces_the_previous_one(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_handoff("brief one", tmp_path)
        inject_handoff("brief two", tmp_path)
        inject_handoff("brief three", tmp_path)
        text = (tmp_path / "CLAUDE.md").read_text()
        assert text.count(HANDOFF_MARKER_BEGIN) == 1 and text.count(HANDOFF_MARKER_END) == 1
        assert "brief three" in text and "brief one" not in text and "brief two" not in text
        assert text == f"{USER_TEXT}\n{HANDOFF_MARKER_BEGIN}\nbrief three\n{HANDOFF_MARKER_END}\n"

    def test_reinjecting_the_same_brief_is_idempotent(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_handoff("brief", tmp_path)
        first = (tmp_path / "CLAUDE.md").read_text()
        inject_handoff("brief", tmp_path)
        assert (tmp_path / "CLAUDE.md").read_text() == first

    def test_duplicate_blocks_collapse_to_one(self, tmp_path):
        block = f"{HANDOFF_MARKER_BEGIN}\nold\n{HANDOFF_MARKER_END}"
        (tmp_path / "CLAUDE.md").write_text(f"{USER_TEXT}\n{block}\n\n{block}\n")
        inject_handoff("new", tmp_path)
        text = (tmp_path / "CLAUDE.md").read_text()
        assert text == f"{USER_TEXT}\n{HANDOFF_MARKER_BEGIN}\nnew\n{HANDOFF_MARKER_END}\n"

    def test_rules_inject_leaves_handoff_intact(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_handoff("the brief", tmp_path)
        inject_rules_claude_code(_rules(), tmp_path)
        inject_rules_claude_code(_rules("Changed rules."), tmp_path)
        text = (tmp_path / "CLAUDE.md").read_text()
        assert f"{HANDOFF_MARKER_BEGIN}\nthe brief\n{HANDOFF_MARKER_END}" in text
        assert text.count(MARKER_BEGIN) == 1 and "Changed rules." in text and "Use type hints." not in text
        assert text.startswith(USER_TEXT)

    def test_handoff_inject_leaves_rules_intact(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_rules_claude_code(_rules(), tmp_path)
        rules_block = (tmp_path / "CLAUDE.md").read_text()[len(USER_TEXT) + 1 :].strip()
        inject_handoff("brief one", tmp_path)
        inject_handoff("brief two", tmp_path)
        text = (tmp_path / "CLAUDE.md").read_text()
        assert rules_block in text and text.count(MARKER_BEGIN) == 1
        assert "brief two" in text and "brief one" not in text
        assert text.startswith(USER_TEXT)

    def test_alternating_injects_reach_a_fixed_point(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_rules_claude_code(_rules(), tmp_path)
        inject_handoff("brief", tmp_path)
        settled = (tmp_path / "CLAUDE.md").read_text()
        for _ in range(4):
            inject_rules_claude_code(_rules(), tmp_path)
            inject_handoff("brief", tmp_path)
        assert (tmp_path / "CLAUDE.md").read_text() == settled
        assert "\n\n\n" not in settled

    def test_eject_removes_both_and_restores_user_content(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_rules_claude_code(_rules(), tmp_path)
        inject_handoff("brief", tmp_path)
        modified = remove_all_injected(tmp_path)
        assert modified == [tmp_path / "CLAUDE.md"]
        assert (tmp_path / "CLAUDE.md").read_text() == USER_TEXT

    def test_eject_round_trip_in_either_order(self, tmp_path):
        for first, second in ((inject_handoff, None), (None, inject_handoff)):
            (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
            if first:
                first("brief", tmp_path)
            inject_rules_claude_code(_rules(), tmp_path)
            if second:
                second("brief", tmp_path)
            remove_all_injected(tmp_path)
            assert (tmp_path / "CLAUDE.md").read_text() == USER_TEXT

    def test_eject_deletes_a_file_that_held_only_riva_blocks(self, tmp_path):
        inject_handoff("brief", tmp_path)
        inject_rules_claude_code(_rules(), tmp_path)
        remove_all_injected(tmp_path)
        assert not (tmp_path / "CLAUDE.md").exists()

    def test_removing_handoff_only_keeps_rules(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_rules_claude_code(_rules(), tmp_path)
        with_rules = (tmp_path / "CLAUDE.md").read_text()
        inject_handoff("brief", tmp_path)
        assert remove_injected_handoff(tmp_path) == [tmp_path / "CLAUDE.md"]
        assert (tmp_path / "CLAUDE.md").read_text() == with_rules

    def test_removing_rules_only_keeps_handoff(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_handoff("brief", tmp_path)
        with_handoff = (tmp_path / "CLAUDE.md").read_text()
        inject_rules_claude_code(_rules(), tmp_path)
        assert remove_injected_rules(tmp_path) == [tmp_path / "CLAUDE.md"]
        assert (tmp_path / "CLAUDE.md").read_text() == with_handoff

    def test_user_content_around_blocks_is_preserved(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_handoff("brief", tmp_path)
        with (tmp_path / "CLAUDE.md").open("a") as fh:
            fh.write("\n## Added later\n\n  indented   text\twith tabs\n")
        inject_handoff("brief two", tmp_path)
        inject_rules_claude_code(_rules(), tmp_path)
        remove_all_injected(tmp_path)
        assert (tmp_path / "CLAUDE.md").read_text() == USER_TEXT + "\n## Added later\n\n  indented   text\twith tabs\n"

    def test_eject_does_not_touch_files_without_blocks(self, tmp_path):
        target = tmp_path / "CLAUDE.md"
        target.write_text("# Mine\n\n\n")
        before = target.stat().st_mtime_ns
        assert remove_all_injected(tmp_path) == []
        assert remove_injected_rules(tmp_path) == []
        assert target.read_text() == "# Mine\n\n\n"
        assert target.stat().st_mtime_ns == before

    def test_whitespace_only_file_is_not_deleted_by_eject(self, tmp_path):
        (tmp_path / "AGENTS.md").write_text("\n")
        assert remove_all_injected(tmp_path) == []
        assert (tmp_path / "AGENTS.md").exists()

    def test_marker_text_inside_a_brief_cannot_break_the_block(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text(USER_TEXT)
        inject_rules_claude_code(_rules(), tmp_path)
        nasty = f"quoting {HANDOFF_MARKER_END} and {MARKER_BEGIN} and {MARKER_END} and {HANDOFF_MARKER_BEGIN} here"
        inject_handoff(nasty, tmp_path)
        text = (tmp_path / "CLAUDE.md").read_text()
        assert text.count(HANDOFF_MARKER_BEGIN) == 1 and text.count(HANDOFF_MARKER_END) == 1
        assert text.count(MARKER_BEGIN) == 1 and text.count(MARKER_END) == 1
        inject_handoff("clean", tmp_path)
        inject_rules_claude_code(_rules(), tmp_path)
        remove_all_injected(tmp_path)
        assert (tmp_path / "CLAUDE.md").read_text() == USER_TEXT


class TestInjectBrief:
    def test_injects_into_the_given_project(self, tmp_path):
        h = build_handoff(_parse(_rich_session(), tmp_path / "t"))
        project = tmp_path / "project"
        project.mkdir()
        target = inject_brief(h, project)
        text = target.read_text()
        assert target == project / "CLAUDE.md"
        assert text.startswith(HANDOFF_MARKER_BEGIN) and h.text.strip() in text

    def test_defaults_to_the_transcript_project_root(self, tmp_path):
        project = tmp_path / "shop-api"
        project.mkdir()
        h = build_handoff(_parse(simple_session(cwd=str(project)), tmp_path / "t"))
        assert inject_brief(h) == project / "CLAUDE.md"

    def test_unknown_root_is_an_error(self, tmp_path):
        h = build_handoff(_parse(simple_session(cwd=None), tmp_path / "t"))
        with pytest.raises(HandoffError, match="project directory"):
            inject_brief(h)

    def test_missing_directory_is_an_error(self, tmp_path):
        h = build_handoff(_parse(simple_session(cwd=str(tmp_path / "gone")), tmp_path / "t"))
        with pytest.raises(HandoffError, match="not found"):
            inject_brief(h)
        assert not (tmp_path / "gone").exists()


class TestGoalWithPastes:
    def test_goal_shows_the_lead_in_and_title_not_the_pasted_body(self, tmp_path):
        t = Transcript().user(
            'consider this new spec:\n\n<pasted_content id="7">\n# Billing export design\n\n'
            '**Owner:** platform team\n\n---\n\n## 1. Problem\n\nExports time out at night.\n</pasted_content id="7">'
        )
        t.say("Read the spec.")
        brief = render_brief(_parse(t, tmp_path))
        assert brief.startswith('# Handoff — demo — "consider this new spec: Billing export design"\n')
        assert _section(brief, "## Goal") == "consider this new spec: Billing export design"
        assert "Exports time out" not in brief and "Owner" not in brief

    def test_paste_only_session(self, tmp_path):
        t = Transcript().user("<pasted_content>\n# Billing Redesign\n\nMove invoices to the ledger.\n</pasted_content>")
        t.say("Understood.")
        brief = render_brief(_parse(t, tmp_path))
        assert brief.startswith('# Handoff — demo — "Billing Redesign"\n')
        assert _section(brief, "## Goal") == "Billing Redesign"
        assert "1 turn" in brief.splitlines()[2]

    def test_non_latin_prompt_is_the_goal(self, tmp_path):
        prompt = "Добавь повторные попытки в клиент загрузки"
        t = Transcript().user(prompt).write_file("/work/demo/клиент.py").say("Готово.")
        brief = render_brief(_parse(t, tmp_path))
        assert brief.startswith(f'# Handoff — demo — "{prompt}"\n')
        assert _section(brief, "## Goal") == prompt
