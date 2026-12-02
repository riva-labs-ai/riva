"""Tests for riva.core.sessions (intent, open loops, status, index cache)."""

from __future__ import annotations

from pathlib import Path

import pytest

from riva.core import sessions
from riva.core.forensic import parse_session
from riva.core.sessions import (
    INTENT_MAX_CHARS,
    SessionSummary,
    analyze,
    clean_prompt,
    compute_status,
    derive_intent,
    derive_project,
    detect_open_loops,
    display_path,
    filter_sessions,
    fold_turns,
    group_by_project,
    intent_from_prompt,
    list_sessions,
    matches_project,
    parse_since,
    refresh_index,
    reindex,
    resolve_ident,
    summarize,
    truncate_words,
)
from riva.core.storage import RivaStorage
from tests.transcript_fixtures import Transcript, simple_session

NOW = 1_800_000_000.0
HOUR = 3600.0


def _parse(transcript: Transcript, tmp_path: Path):
    return parse_session(transcript.write(tmp_path / f"{transcript.session_id}.jsonl"))


def _loops(transcript: Transcript, tmp_path: Path) -> list[str]:
    return [str(loop) for loop in analyze(_parse(transcript, tmp_path)).open_loops]


def _kinds(transcript: Transcript, tmp_path: Path) -> list[str]:
    return [loop.kind for loop in analyze(_parse(transcript, tmp_path)).open_loops]


@pytest.fixture
def storage(tmp_path):
    s = RivaStorage(db_path=tmp_path / "db" / "test.db")
    yield s
    s.close()


@pytest.fixture
def config_dir(tmp_path):
    return tmp_path / "claude"


# ---------------------------------------------------------------------------
# Cleaning
# ---------------------------------------------------------------------------


class TestCleanPrompt:
    @pytest.mark.parametrize(
        "raw",
        [
            "<system-reminder>Remember the rules.</system-reminder>\nfix the login redirect",
            "fix the login redirect\n<system-reminder>\nmulti\nline\n</system-reminder>",
            "<local-command-stdout>Model set</local-command-stdout>fix the login redirect",
            "<local-command-caveat>Caveat: ignore this</local-command-caveat>\n\nfix the login redirect",
            "<command-name>/x</command-name><command-message>x</command-message>"
            "<command-args>y</command-args>fix the login redirect",
            "<task-notification><task-id>7</task-id><result>big</result></task-notification>fix the login redirect",
            "[Request interrupted by user]fix the login redirect",
            "[Request interrupted by user for tool use]\nfix the login redirect",
            "fix the login redirect [Pasted text #1 +176 lines]",
            "fix the login redirect [Image #2]",
            '<user-prompt-submit-hook data="1">hook says hi</user-prompt-submit-hook>fix the login redirect',
        ],
    )
    def test_boilerplate_is_removed(self, raw):
        assert clean_prompt(raw).text == "fix the login redirect"

    def test_pasted_content_is_lifted_out(self):
        cleaned = clean_prompt('take a look:\n\n<pasted_content id="12">\n# Plan\nbody\n</pasted_content>')
        assert cleaned.text == "take a look:"
        assert cleaned.pastes == ["# Plan\nbody"]

    def test_only_boilerplate_cleans_to_empty(self):
        assert clean_prompt("<local-command-stdout>x</local-command-stdout>").text == ""

    def test_ordinary_angle_brackets_survive(self):
        assert clean_prompt("make <b>this</b> bold when x < y").text == "make <b>this</b> bold when x < y"


class TestTruncate:
    def test_short_text_untouched(self):
        assert truncate_words("  add   a   thing ") == "add a thing"

    def test_cuts_on_word_boundary(self):
        text = "refactor the session index so that listing stays fast even with thousands of transcripts on disk"
        out = truncate_words(text)
        assert len(out) <= INTENT_MAX_CHARS
        assert out.endswith("…")
        assert text.startswith(out[:-1])
        assert text[len(out) - 1] == " "  # the cut landed between words

    def test_unbroken_text_is_hard_cut(self):
        out = truncate_words("x" * 200)
        assert len(out) == INTENT_MAX_CHARS


# ---------------------------------------------------------------------------
# Intent
# ---------------------------------------------------------------------------


class TestIntentFromPrompt:
    def test_first_line_of_plain_prompt(self):
        assert intent_from_prompt("Add a health endpoint\n\nIt should return 200.") == "Add a health endpoint"

    def test_long_prompt_is_truncated(self):
        intent = intent_from_prompt("please " + "rework the exporter pipeline " * 10)
        assert intent is not None and len(intent) <= INTENT_MAX_CHARS and intent.endswith("…")

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "/model",
            "/commit\nPlease create a commit",
            "<command-name>/model</command-name><command-message>model</command-message>",
            "<local-command-stdout>ok</local-command-stdout>",
            "This session is being continued from a previous conversation that ran out of context. Summary: ...",
            "[Request interrupted by user]",
            "ok",
            "yes please",
        ],
    )
    def test_boilerplate_has_no_intent(self, raw):
        assert intent_from_prompt(raw) is None

    def test_paste_led_uses_document_heading(self):
        body = "\n\n# Widget Sync — Design\n\nBody text.\n"
        raw = f'consider this new spec:\n\n<pasted_content id="4">{body}</pasted_content>'
        assert intent_from_prompt(raw) == "consider this new spec: Widget Sync — Design"

    def test_paste_without_heading_uses_first_prose_line(self):
        raw = (
            'here you go:\n<pasted_content id="1">\n{"a": 1}\nThe exporter drops rows silently\nmore\n</pasted_content>'
        )
        assert intent_from_prompt(raw) == "here you go: The exporter drops rows silently"

    def test_inline_paste_without_wrapper(self):
        raw = "see below:\n\n## Rollout plan for search\nstep one\nstep two\nstep three"
        assert intent_from_prompt(raw) == "see below: Rollout plan for search"

    def test_closing_tag_may_repeat_the_id_attribute(self):
        raw = (
            'consider this new spec:\n\n<pasted_content id="7">\n# Billing export design\n\n'
            'Exports run nightly.\n</pasted_content id="7">'
        )
        cleaned = clean_prompt(raw)
        assert cleaned.text == "consider this new spec:"
        assert cleaned.pastes == ["# Billing export design\n\nExports run nightly."]
        assert intent_from_prompt(raw) == "consider this new spec: Billing export design"

    def test_short_paste_after_a_lead_in(self):
        raw = 'take a look:\n<pasted_content id="7">\nshort note about the cache\n</pasted_content id="7">'
        assert intent_from_prompt(raw) == "take a look: short note about the cache"

    def test_inline_document_starting_with_a_short_heading(self):
        raw = (
            "# Auth Spec\n\n## Background\n\nThe login service must rotate keys.\n\n"
            "## Requirements\n\nRotate every thirty days.\n"
        )
        assert intent_from_prompt(raw) == "Auth Spec"

    def test_emphasis_markers_are_dropped(self):
        assert intent_from_prompt("**Urgent**: rewrite the importer today") == "Urgent: rewrite the importer today"

    @pytest.mark.parametrize(
        "prompt",
        [
            "Добавь повторные попытки в клиент загрузки",
            "Füge dem Upload-Client eine Wiederholungslogik hinzu",
            "アップロードクライアントに再試行を追加して",
            "给上传客户端添加重试逻辑",
        ],
    )
    def test_non_latin_prompts_are_substantive(self, prompt):
        assert intent_from_prompt(prompt) == prompt

    @pytest.mark.parametrize("prompt", ["да", "はい", "好的", "ок спасибо"])
    def test_short_non_latin_prompts_are_not(self, prompt):
        assert intent_from_prompt(prompt) is None

    def test_bare_paste_uses_its_title(self):
        raw = '<pasted_content id="1">\n# Migration notes\ntext\n</pasted_content>'
        assert intent_from_prompt(raw) == "Migration notes"

    def test_substantive_first_line_beats_the_paste(self):
        raw = 'Port the billing job to the new queue\n<pasted_content id="1">\n# Old notes\n</pasted_content>'
        assert intent_from_prompt(raw) == "Port the billing job to the new queue"

    def test_markdown_and_inline_tags_are_stripped(self):
        assert intent_from_prompt('## Build the <a href="x">status</a> page') == "Build the status page"

    def test_short_first_line_falls_back_to_all_lines(self):
        assert intent_from_prompt("hey\nfix the flaky login test") == "hey fix the flaky login test"


class TestDeriveIntent:
    def test_skips_boilerplate_turns(self, tmp_path):
        t = Transcript()
        t.user("<local-command-caveat>Caveat</local-command-caveat>", isMeta=True)
        t.user("<command-name>/model</command-name><command-message>model</command-message>")
        t.user("<local-command-stdout>Set</local-command-stdout>")
        t.user("<task-notification><result>noise words here</result></task-notification>", origin={"kind": "x"})
        t.user_blocks("A very long skill body with many words in it", isMeta=True)
        t.user("Add pagination to the orders API").say("Done.")
        assert derive_intent(_parse(t, tmp_path)) == "Add pagination to the orders API"

    def test_anaphoric_opener_prefers_recorded_title(self, tmp_path):
        t = Transcript().user("should we add it to the page?").say("Yes.")
        t.raw({"type": "ai-title", "aiTitle": "Launch badge placement"})
        assert derive_intent(_parse(t, tmp_path)) == "Launch badge placement"

    def test_anaphoric_opener_without_title_is_kept(self, tmp_path):
        t = Transcript().user("should we add it to the page?").say("Yes.")
        assert derive_intent(_parse(t, tmp_path)) == "should we add it to the page?"

    def test_paste_title_is_not_replaced_by_recorded_title(self, tmp_path):
        t = Transcript().user('consider this:\n<pasted_content id="1">\n# Cache design\n</pasted_content>').say("Ok.")
        t.raw({"type": "ai-title", "aiTitle": "Something else"})
        assert derive_intent(_parse(t, tmp_path)) == "consider this: Cache design"

    def test_fallback_to_title(self, tmp_path):
        t = Transcript().user("ok").say("Hi.")
        t.raw({"type": "ai-title", "aiTitle": "Greeting"})
        assert derive_intent(_parse(t, tmp_path)) == "Greeting"

    def test_fallback_to_first_written_file(self, tmp_path):
        t = Transcript().user("go on")
        t.write_file("/work/demo/src/app.py").say("Done.")
        assert derive_intent(_parse(t, tmp_path)) == "Edit app.py"

    def test_fallback_to_slug(self, tmp_path):
        t = Transcript().user("ok").say("Hi.")
        t.events[0]["slug"] = "quiet-amber-fox"
        assert derive_intent(_parse(t, tmp_path)) == "quiet-amber-fox"

    def test_fallback_to_short_id(self, tmp_path):
        t = Transcript(session_id="deadbeef-0000-4000-8000-000000000000")
        t.user("<command-name>/model</command-name>")
        assert derive_intent(_parse(t, tmp_path)) == "deadbeef"


# ---------------------------------------------------------------------------
# Project
# ---------------------------------------------------------------------------


class TestProject:
    def test_root_from_cwd(self, tmp_path):
        sess = _parse(simple_session(cwd="/Users/sam/code/shop-api"), tmp_path)
        assert derive_project(sess) == ("shop-api", "/Users/sam/code/shop-api")

    def test_worktree_folds_back_to_repo(self, tmp_path):
        sess = _parse(simple_session(cwd="/Users/sam/code/shop-api/.claude/worktrees/brave-otter/src"), tmp_path)
        assert derive_project(sess) == ("shop-api", "/Users/sam/code/shop-api")

    def test_subdirectory_folds_back_to_the_repository(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        repo = tmp_path / "work" / "shop-api"
        nested = repo / "frontend" / "src"
        nested.mkdir(parents=True)
        (repo / ".git").mkdir()
        sess = _parse(Transcript(cwd=str(nested)).user("fix the login form"), tmp_path)
        assert derive_project(sess) == ("shop-api", str(repo))

    def test_git_file_marks_a_root_too(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        checkout = tmp_path / "trees" / "feature"
        (checkout / "pkg").mkdir(parents=True)
        (checkout / ".git").write_text("gitdir: elsewhere\n")
        sess = _parse(Transcript(cwd=str(checkout / "pkg")).user("fix the login form"), tmp_path)
        assert derive_project(sess) == ("feature", str(checkout))

    def test_directory_outside_any_repository_is_kept(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        (tmp_path / ".git").mkdir()  # a repository at the home directory itself is not a project
        plain = tmp_path / "notes" / "drafts"
        plain.mkdir(parents=True)
        sess = _parse(Transcript(cwd=str(plain)).user("fix the login form"), tmp_path)
        assert derive_project(sess) == ("drafts", str(plain))

    def test_later_cwd_is_ignored(self, tmp_path):
        t = Transcript(cwd="/work/demo").user("start the migration now")
        t.cwd = "/work/demo/a/b/c"
        t.bash("ls").say("Done.")
        assert derive_project(_parse(t, tmp_path)) == ("demo", "/work/demo")

    def test_fallback_to_encoded_directory(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Path, "home", lambda: Path("/Users/sam.lee"))
        t = simple_session(cwd=None)
        path = t.write(tmp_path / "projects" / "-Users-sam-lee-code-shop-api--claude-worktrees-brave-otter" / "s.jsonl")
        assert derive_project(parse_session(path)) == ("code-shop-api", None)

    def test_display_path(self):
        assert display_path("/work/demo/src/a.py", "/work/demo") == "src/a.py"
        assert display_path("/elsewhere/a.py", "/work/demo") == "/elsewhere/a.py"
        assert display_path("/work/demo-two/a.py", "/work/demo") == "/work/demo-two/a.py"
        worktree = "/work/demo/.claude/worktrees/brave-otter"
        assert display_path(f"{worktree}/src/a.py", "/work/demo", worktree) == "src/a.py"


# ---------------------------------------------------------------------------
# Turn folding
# ---------------------------------------------------------------------------


class TestFoldTurns:
    def test_non_human_turns_fold_into_the_previous_one(self, tmp_path):
        t = Transcript().user("build the report generator")
        t.user_blocks("Skill body text that is very long", isMeta=True)
        t.bash("make report")
        t.user("<task-notification><result>agent finished</result></task-notification>", origin={"kind": "x"})
        t.say("Report generator is built.")
        t.user("now add a csv export option").say("Added.")
        turns = fold_turns(_parse(t, tmp_path))
        assert [(turn.number, turn.prompt) for turn in turns] == [
            (1, "build the report generator"),
            (2, "now add a csv export option"),
        ]
        assert [a.tool_name for a in turns[0].actions] == ["Bash"]
        assert turns[0].last_text == "Report generator is built."
        assert turns[0].ends_with_text is True

    def test_command_only_session_has_no_turns(self, tmp_path):
        t = Transcript()
        t.user("<local-command-caveat>Caveat</local-command-caveat>", isMeta=True)
        t.user("<command-name>/model</command-name>")
        t.user("<local-command-stdout>Set</local-command-stdout>")
        assert fold_turns(_parse(t, tmp_path)) == []

    def test_activity_before_any_prompt_gets_a_turn(self, tmp_path):
        t = Transcript()
        t.user("<command-name>/review</command-name><command-args>42</command-args>")
        t.user_blocks("Review instructions", isMeta=True)
        t.bash("git diff").say("Looks fine.")
        turns = fold_turns(_parse(t, tmp_path))
        assert len(turns) == 1
        assert turns[0].prompt == "/review 42"
        assert len(turns[0].actions) == 1

    def test_queued_prompt_counts_as_a_turn(self, tmp_path):
        t = Transcript().user("build the exporter")
        t.bash("make")
        t.queued_prompt("also add a csv option")
        t.say("Both done.")
        assert [turn.prompt for turn in fold_turns(_parse(t, tmp_path))] == [
            "build the exporter",
            "also add a csv option",
        ]

    def test_queued_prompt_splits_the_work_around_it(self, tmp_path):
        t = Transcript().user("build the exporter")
        t.bash("make")
        t.say("Built.")
        t.queued_prompt("also add a csv option")
        t.edit("/work/demo/export.py")
        t.queued_prompt("and bump the version number")
        parsed = _parse(t, tmp_path)
        assert len(parsed.turns) == 1  # the parser keeps its own numbering
        first, second, third = fold_turns(parsed)
        assert [a.tool_name for a in first.actions] == ["Bash"]
        assert (first.last_text, first.ends_with_text) == ("Built.", True)
        assert [a.tool_name for a in second.actions] == ["Edit"]
        assert (second.last_text, second.ends_with_text) == ("", False)
        assert third.prompt == "and bump the version number"
        assert not third.actions and not third.has_reply
        assert _loops(t, tmp_path) == ['Turn 3: prompt never answered — "and bump the version number"']

    def test_paste_only_prompt_is_a_turn(self, tmp_path):
        paste = '<pasted_content id="7">\n# Billing Redesign\n\nMove invoices to the ledger.\n</pasted_content id="7">'
        t = Transcript().user("add retry logic to the client").say("Done.")
        t.user(paste).say("Read it.")
        t.user("now apply the redesign to invoices").say("Applied.")
        turns = fold_turns(_parse(t, tmp_path))
        assert [turn.number for turn in turns] == [1, 2, 3]
        assert turns[1].prompt == "Billing Redesign"
        assert "Move invoices" not in turns[1].prompt

    def test_unanswered_paste_only_prompt_is_an_open_loop(self, tmp_path):
        t = Transcript().user("add retry logic to the client").say("Done.")
        t.user("<pasted_content>\n# Billing Redesign\n\nMove invoices to the ledger.\n</pasted_content>")
        assert _loops(t, tmp_path) == ['Turn 2: prompt never answered — "Billing Redesign"']

    def test_lead_in_prompt_gets_the_paste_title(self, tmp_path):
        t = Transcript().user(
            'consider this new spec:\n\n<pasted_content id="7">\n# Billing export design\n\n'
            'Exports run nightly.\n</pasted_content id="7">'
        )
        t.say("Read.")
        assert fold_turns(_parse(t, tmp_path))[0].prompt == "consider this new spec: Billing export design"

    def test_paste_without_a_usable_title(self, tmp_path):
        t = Transcript().user("<pasted_content>\n{}\n</pasted_content>")
        assert fold_turns(_parse(t, tmp_path))[0].prompt == "(pasted content)"


# ---------------------------------------------------------------------------
# Open loops
# ---------------------------------------------------------------------------


class TestLoopUnansweredOrInterrupted:
    def test_clean_session_has_no_loops(self, tmp_path):
        t = simple_session()
        t.bash("pytest -q")
        t.say("All green.")
        assert _loops(t, tmp_path) == []

    def test_unanswered_last_prompt(self, tmp_path):
        t = simple_session().user("now wire it into the scheduler")
        assert _loops(t, tmp_path) == ['Turn 2: prompt never answered — "now wire it into the scheduler"']

    def test_api_error_does_not_count_as_an_answer(self, tmp_path):
        t = Transcript().user("ship the release notes").api_error()
        assert _kinds(t, tmp_path) == ["unanswered"]

    def test_answered_with_text_only_is_fine(self, tmp_path):
        assert _loops(simple_session(), tmp_path) == []

    def test_unanswered_earlier_turn_is_not_a_loop(self, tmp_path):
        t = Transcript().user("ship the release notes").api_error()
        t.user("ship the release notes").say("Shipped.")
        assert _loops(t, tmp_path) == []

    def test_interrupted_last_turn(self, tmp_path):
        t = Transcript().user("rewrite the importer")
        t.bash("make").interrupt()
        assert _loops(t, tmp_path) == ['Turn 1: interrupted by the user — "rewrite the importer"']

    def test_interruption_followed_by_new_prompt_is_closed(self, tmp_path):
        t = Transcript().user("rewrite the importer")
        t.bash("make").interrupt()
        t.user("rewrite the importer, but keep the old flags").say("Done.")
        assert _loops(t, tmp_path) == []

    def test_notification_after_last_prompt_does_not_reopen(self, tmp_path):
        t = simple_session()
        t.user("<task-notification><result>background job ended</result></task-notification>", origin={"kind": "x"})
        t.say("The background job finished too.")
        assert _loops(t, tmp_path) == []

    def test_trailing_user_rejection(self, tmp_path):
        t = Transcript().user("clean the build directory")
        t.tool(
            "Bash",
            {"command": "rm -rf build", "description": "Remove build output"},
            "The user doesn't want to proceed with this tool use.",
            is_error=True,
            tool_use_result="User rejected tool use",
            toolDenialKind="user-rejected",
        )
        assert _loops(t, tmp_path) == [
            "Turn 1: stopped after the user rejected a Bash call — Remove build output",
        ]

    def test_rejection_then_reply_is_not_a_loop(self, tmp_path):
        t = Transcript().user("clean the build directory")
        t.tool(
            "Bash",
            {"command": "rm -rf build"},
            "The user doesn't want to proceed with this tool use.",
            is_error=True,
            toolDenialKind="user-rejected",
        )
        t.say("Understood, leaving it alone.")
        assert _loops(t, tmp_path) == []


class TestLoopPendingTool:
    def test_unanswered_tool_call(self, tmp_path):
        t = Transcript().user("deploy the staging stack")
        t.bash("make build")
        t.tool_use("Bash", {"command": "make deploy", "description": "Deploy staging"})
        assert _loops(t, tmp_path) == ["Turn 1: Bash call never got a result — Deploy staging"]

    def test_answered_tool_call(self, tmp_path):
        t = Transcript().user("deploy the staging stack")
        t.bash("make deploy").say("Deployed.")
        assert _loops(t, tmp_path) == []

    def test_cap(self, tmp_path):
        t = Transcript().user("fan out the checks")
        for i in range(6):
            t.tool_use("Bash", {"command": f"check {i}"})
        assert _kinds(t, tmp_path).count("pending_tool") == 3


class TestLoopFailedAction:
    def test_failed_edit_never_retried(self, tmp_path):
        t = Transcript().user("rename the helper everywhere")
        t.edit("/work/demo/src/util.py", failed=True)
        t.read("/work/demo/src/util.py")
        t.say("I could not apply the rename.")
        assert _loops(t, tmp_path) == ["Turn 1: Edit failed on src/util.py and was not retried successfully"]

    def test_failed_edit_then_success_on_same_file(self, tmp_path):
        t = Transcript().user("rename the helper everywhere")
        t.edit("/work/demo/src/util.py", failed=True)
        t.edit("/work/demo/src/util.py")
        t.say("Renamed.")
        assert _loops(t, tmp_path) == []

    def test_success_on_another_file_does_not_close_it(self, tmp_path):
        t = Transcript().user("rename the helper everywhere")
        t.edit("/work/demo/src/util.py", failed=True)
        t.edit("/work/demo/src/other.py")
        t.say("Partly renamed.")
        assert _kinds(t, tmp_path) == ["failed_action"]

    def test_failed_command_with_no_later_successful_command(self, tmp_path):
        t = Transcript().user("get the test suite passing")
        t.bash("pytest -q", failed=True, description="Run tests")
        t.read("/work/demo/tests/test_a.py")
        t.say("The suite still fails; see the notes above.")
        assert _loops(t, tmp_path) == ["Turn 1: command failed with no later success — Run tests"]

    def test_failed_command_followed_by_any_successful_command(self, tmp_path):
        t = Transcript().user("get the test suite passing")
        t.bash("pytest -q", failed=True, description="Run tests")
        t.bash("pytest -q -x", description="Run tests again")
        t.say("Green now.")
        assert _loops(t, tmp_path) == []

    def test_bare_exit_code_one_is_a_probe_not_a_failure(self, tmp_path):
        t = Transcript().user("check whether the flag is still used")
        t.bash("grep -r old_flag src", "Exit code 1", failed=True)
        t.say("It is no longer referenced.")
        assert _loops(t, tmp_path) == []

    def test_rejected_call_is_not_a_failure(self, tmp_path):
        t = Transcript().user("tidy the repo")
        t.tool("Bash", {"command": "rm x"}, "rejected", is_error=True, toolDenialKind="user-rejected")
        t.read("/work/demo/a.py")
        t.say("Left it as is.")
        assert _loops(t, tmp_path) == []

    def test_heuristic_only_failure_of_a_read_is_not_trusted(self, tmp_path):
        t = Transcript().user("explain the error handling")
        t.tool("Read", {"file_path": "/work/demo/errors.py"}, "class Error(Exception): pass")
        t.say("It defines one exception class.")
        assert _loops(t, tmp_path) == []

    def test_dedupe_and_cap(self, tmp_path):
        t = Transcript().user("apply the codemod to every module")
        for name in ("a", "a", "b", "c", "d"):
            t.edit(f"/work/demo/{name}.py", failed=True)
        t.read("/work/demo/a.py")
        t.say("None of the edits applied.")
        loops = _loops(t, tmp_path)
        assert len(loops) == 3
        assert len(set(loops)) == 3
        assert all("was not retried" in loop for loop in loops)


class TestLoopTodo:
    def test_marker_written_by_the_session(self, tmp_path):
        t = Transcript().user("stub out the upload client")
        t.write_file("/work/demo/client.py", "def send():\n    # TODO: add retries\n    pass\n")
        t.say("Stubbed.")
        assert _loops(t, tmp_path) == ["Turn 1: marker left in client.py — # TODO: add retries"]

    def test_marker_later_removed_by_edit(self, tmp_path):
        t = Transcript().user("stub out the upload client")
        t.write_file("/work/demo/client.py", "# TODO: add retries\n")
        t.user("now finish it properly please")
        t.edit("/work/demo/client.py", old="# TODO: add retries", new="retry(3)")
        t.say("Finished.")
        assert _loops(t, tmp_path) == []

    def test_marker_dropped_by_full_rewrite(self, tmp_path):
        t = Transcript().user("stub out the upload client")
        t.write_file("/work/demo/client.py", "# FIXME: placeholder\n")
        t.write_file("/work/demo/client.py", "def send():\n    return retry(3)\n")
        t.say("Done.")
        assert _loops(t, tmp_path) == []

    def test_pre_existing_marker_is_not_reported(self, tmp_path):
        t = Transcript().user("bump the timeout in the client")
        t.edit("/work/demo/client.py", old="# TODO: tune\nT = 1", new="# TODO: tune\nT = 5")
        t.say("Bumped.")
        assert _loops(t, tmp_path) == []

    @pytest.mark.parametrize(
        "path",
        [
            "/work/demo/tests/test_client.py",
            "/work/demo/pkg/client_test.go",
            "/work/demo/web/client.spec.ts",
            "/work/demo/docs/guide.py",
            "/work/demo/NOTES.md",
        ],
    )
    def test_markers_in_tests_and_docs_are_not_loops(self, tmp_path, path):
        t = Transcript().user("add retries to the client")
        t.write_file(path, "# TODO: add retries\n")
        t.say("Stubbed.")
        assert _loops(t, tmp_path) == []

    def test_text_that_only_mentions_a_marker_is_not_a_loop(self, tmp_path):
        t = Transcript().user("add the open-loop detector")
        t.write_file(
            "/work/demo/loops.py",
            '"""Find loops.\n\n4. TODO/FIXME/XXX markers the session wrote.\n"""\n'
            "# (4) TODO markers the session wrote\n"
            'EXAMPLE = "# TODO: handle retries"\n',
        )
        t.say("Detector added.")
        summary = summarize(_parse(t, tmp_path), mtime_ns=int(NOW * 1e9), size_bytes=1).with_status(NOW + 600)
        assert summary.open_loops == []
        assert summary.status == "done"

    def test_marker_outside_the_project_is_ignored(self, tmp_path):
        t = Transcript().user("draft some scratch notes")
        t.write_file("/tmp/scratch/notes.md", "TODO: think about this\n")
        t.say("Drafted.")
        assert _loops(t, tmp_path) == []

    def test_cap(self, tmp_path):
        t = Transcript().user("stub every module in the package")
        for i in range(4):
            t.write_file(f"/work/demo/m{i}.py", f"# TODO: one {i}\n# TODO: two {i}\n")
        t.say("Stubbed.")
        assert _kinds(t, tmp_path).count("todo") == 5


class TestLoopDeadEnd:
    def test_session_ending_on_a_failed_command(self, tmp_path):
        t = Transcript().user("run the database migration")
        t.bash("make build")
        t.bash("alembic upgrade head", failed=True, description="Apply migration")
        t.say("The migration failed.")
        loops = analyze(_parse(t, tmp_path)).open_loops
        assert [(loop.kind, loop.turn) for loop in loops] == [("dead_end", 1)]
        assert str(loops[0]) == "Turn 1: ended on a failed Bash call — Apply migration"

    def test_failure_followed_by_a_success_is_not_a_dead_end(self, tmp_path):
        t = Transcript().user("run the database migration")
        t.bash("alembic upgrade head", failed=True)
        t.bash("alembic upgrade head")
        t.say("Migrated.")
        assert _loops(t, tmp_path) == []

    def test_old_dead_end_outside_the_final_turns_is_not_reported_as_one(self, tmp_path):
        t = Transcript().user("run the database migration")
        t.bash("alembic upgrade head", failed=True)
        t.say("That failed.")
        for i in range(4):
            t.user(f"tell me about option number {i}").say("Here is what it does.")
        kinds = _kinds(t, tmp_path)
        assert "dead_end" not in kinds
        assert kinds == ["failed_action"]  # still surfaced, as an unresolved failure


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


class TestStatus:
    def test_live(self):
        assert compute_status(mtime=NOW - 30, now=NOW, ended_clean=True, open_loops=0) == "live"
        assert compute_status(mtime=NOW - 30, now=NOW, ended_clean=False, open_loops=2) == "live"

    def test_done(self):
        assert compute_status(mtime=NOW - 600, now=NOW, ended_clean=True, open_loops=0) == "done"
        assert compute_status(mtime=NOW - 90 * 24 * HOUR, now=NOW, ended_clean=True, open_loops=0) == "done"

    def test_open_loop_blocks_done(self):
        assert compute_status(mtime=NOW - 600, now=NOW, ended_clean=True, open_loops=1) == "idle"

    def test_idle(self):
        assert compute_status(mtime=NOW - 600, now=NOW, ended_clean=False, open_loops=0) == "idle"
        assert compute_status(mtime=NOW - 23 * HOUR, now=NOW, ended_clean=False, open_loops=0) == "idle"

    def test_stale(self):
        assert compute_status(mtime=NOW - 25 * HOUR, now=NOW, ended_clean=False, open_loops=0) == "stale"
        assert compute_status(mtime=NOW - 25 * HOUR, now=NOW, ended_clean=True, open_loops=3) == "stale"

    def test_boundaries(self):
        assert compute_status(mtime=NOW - 119, now=NOW, ended_clean=False, open_loops=0) == "live"
        assert compute_status(mtime=NOW - 120, now=NOW, ended_clean=False, open_loops=0) == "idle"

    def test_ended_clean_needs_final_reply_and_no_pending_call(self, tmp_path):
        assert analyze(_parse(simple_session(), tmp_path)).ended_clean is True

        working = Transcript().user("build the thing now")
        working.say("On it.")
        working.bash("make")
        assert analyze(_parse(working, tmp_path)).ended_clean is False

        pending = Transcript().user("build the thing now")
        pending.tool_use("Bash", {"command": "make"})
        assert analyze(_parse(pending, tmp_path)).ended_clean is False

        errored = Transcript().user("build the thing now").api_error()
        assert analyze(_parse(errored, tmp_path)).ended_clean is False

    def test_statuses_from_real_index(self, storage, config_dir):
        simple_session(session_id="live0000").write_to_config(config_dir, mtime=NOW - 10)
        simple_session(session_id="done0000").write_to_config(config_dir, mtime=NOW - 5 * HOUR)
        Transcript(session_id="idle0000").user("start the long refactor").write_to_config(
            config_dir, mtime=NOW - 5 * HOUR
        )
        Transcript(session_id="stale000").user("start the long refactor").write_to_config(
            config_dir, mtime=NOW - 50 * HOUR
        )
        result = {s.session_id: s.status for s in list_sessions(storage, config_dir, now=NOW)}
        assert result == {"live0000": "live", "done0000": "done", "idle0000": "idle", "stale000": "stale"}


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


class TestSummary:
    def test_counts_and_dict(self, tmp_path):
        t = Transcript(session_id="abcdef12-0000-4000-8000-000000000000").user("add a csv exporter to reports")
        t.read("/work/demo/reports.py")
        t.read("/work/demo/README.md")
        t.edit("/work/demo/reports.py")
        t.write_file("/work/demo/export.py")
        t.say("Exporter added.")
        summary = summarize(_parse(t, tmp_path), mtime_ns=int(NOW * 1e9), size_bytes=123).with_status(NOW + 600)
        assert summary.short_id == "abcdef12"
        assert summary.turns == 1
        assert summary.actions == 4
        assert summary.files_written == 2
        assert summary.files_read == 1  # reports.py was also written
        assert summary.project == "demo"
        assert summary.ended_clean is True
        data = summary.to_dict()
        assert data["status"] == "done"
        assert data["project_root"] == "/work/demo"
        assert data["intent"] == "add a csv exporter to reports"
        assert data["open_loop_count"] == 0 and data["open_loops"] == []
        assert data["last_activity"] == "2026-03-01T10:00:10+00:00"  # the last message, not the file
        assert data["modified_at"] == "2027-01-15T08:00:00+00:00"
        assert data["ended_at"] == "2026-03-01T10:00:10Z"
        assert data["started_at"] == "2026-03-01T10:00:01Z"

    def test_failed_write_is_not_counted_as_written(self, tmp_path):
        t = Transcript().user("patch the config loader")
        t.edit("/work/demo/config.py", failed=True)
        t.say("Could not patch it.")
        assert summarize(_parse(t, tmp_path), mtime_ns=1, size_bytes=1).files_written == 0


# ---------------------------------------------------------------------------
# Index cache
# ---------------------------------------------------------------------------


class TestIndexCache:
    def _count_parses(self, monkeypatch) -> list[str]:
        calls: list[str] = []
        real = sessions.parse_session

        def counting(path, *args, **kwargs):
            calls.append(Path(path).name)
            return real(path, *args, **kwargs)

        monkeypatch.setattr(sessions, "parse_session", counting)
        return calls

    def test_unchanged_transcript_is_not_reparsed(self, storage, config_dir, monkeypatch):
        simple_session().write_to_config(config_dir, mtime=NOW)
        calls = self._count_parses(monkeypatch)

        first, stats1 = refresh_index(storage, config_dir)
        second, stats2 = refresh_index(storage, config_dir)

        assert len(calls) == 1
        assert (stats1.parsed, stats1.cached) == (1, 0)
        assert (stats2.parsed, stats2.cached) == (0, 1)
        assert first[0].to_dict() == second[0].to_dict()

    def test_changed_mtime_invalidates(self, storage, config_dir, monkeypatch):
        path = simple_session().write_to_config(config_dir, mtime=NOW)
        calls = self._count_parses(monkeypatch)
        refresh_index(storage, config_dir)
        import os

        os.utime(path, (NOW + 5, NOW + 5))
        _, stats = refresh_index(storage, config_dir)
        assert len(calls) == 2 and stats.parsed == 1

    def test_changed_size_invalidates(self, storage, config_dir, monkeypatch):
        t = simple_session()
        t.write_to_config(config_dir, mtime=NOW)
        calls = self._count_parses(monkeypatch)
        before, _ = refresh_index(storage, config_dir)
        assert before[0].turns == 1

        t.user("and now document the retry behaviour").say("Documented.")
        t.write_to_config(config_dir, mtime=NOW)  # same mtime, bigger file
        after, stats = refresh_index(storage, config_dir)
        assert len(calls) == 2 and stats.parsed == 1
        assert after[0].turns == 2

    def test_version_bump_invalidates(self, storage, config_dir, monkeypatch):
        simple_session().write_to_config(config_dir, mtime=NOW)
        refresh_index(storage, config_dir)
        monkeypatch.setattr(sessions, "INDEX_VERSION", sessions.INDEX_VERSION + 1)
        _, stats = refresh_index(storage, config_dir)
        assert stats.parsed == 1

    def test_prunes_rows_for_deleted_transcripts(self, storage, config_dir):
        keep = simple_session(session_id="keep0000").write_to_config(config_dir)
        gone = simple_session(session_id="gone0000").write_to_config(config_dir)
        refresh_index(storage, config_dir)
        assert len(storage.get_session_index()) == 2

        gone.unlink()
        summaries, stats = refresh_index(storage, config_dir)
        assert stats.pruned == 1
        assert [s.session_id for s in summaries] == ["keep0000"]
        assert [row["file_path"] for row in storage.get_session_index()] == [str(keep)]

    def test_reindex_rebuilds_everything(self, storage, config_dir, monkeypatch):
        simple_session(session_id="one00000").write_to_config(config_dir)
        simple_session(session_id="two00000").write_to_config(config_dir)
        refresh_index(storage, config_dir)
        calls = self._count_parses(monkeypatch)
        stats = reindex(storage, config_dir)
        assert len(calls) == 2
        assert (stats.total, stats.parsed, stats.cached) == (2, 2, 0)
        assert len(storage.get_session_index()) == 2

    def test_subagent_transcripts_are_skipped(self, storage, config_dir):
        simple_session(session_id="main0000").write_to_config(config_dir)
        simple_session(session_id="agent000").write(
            config_dir / "projects" / "-work-demo" / "main0000" / "subagents" / "agent000.jsonl"
        )
        summaries, _ = refresh_index(storage, config_dir)
        assert [s.session_id for s in summaries] == ["main0000"]

    @pytest.mark.parametrize(
        "line",
        [
            '{"type":"user","sessionId":"cccc","message":"notadict"}',
            '{"type":"user","sessionId":"cccc","message":{"role":"user","content":[{"type":"text","text":null}]}}',
            '{"type":"user","sessionId":7,"message":{"role":"user","content":"please fix the importer"}}',
        ],
    )
    def test_odd_transcript_beside_a_good_one(self, storage, config_dir, line):
        simple_session(session_id="good1111-x").write_to_config(config_dir, mtime=NOW)
        odd = config_dir / "projects" / "-work-demo" / "odd22222-x.jsonl"
        odd.write_text(line + "\n")
        rows, stats = refresh_index(storage, config_dir)
        assert "good1111-x" in [row.session_id for row in rows]
        assert stats.failed == 0

    def test_unparseable_transcript_is_skipped_not_fatal(self, storage, config_dir, monkeypatch):
        simple_session(session_id="good1111-x").write_to_config(config_dir, mtime=NOW)
        bad = simple_session(session_id="bad22222-x").write_to_config(config_dir, mtime=NOW)
        rows, _ = refresh_index(storage, config_dir)
        assert len(rows) == 2

        real = sessions.parse_session

        def choke(path, *args, **kwargs):
            if Path(path).name == bad.name:
                raise AttributeError("'str' object has no attribute 'get'")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(sessions, "parse_session", choke)
        rows, stats = refresh_index(storage, config_dir, force=True)
        assert [row.session_id for row in rows] == ["good1111-x"]
        assert (stats.total, stats.parsed, stats.failed) == (1, 1, 1)
        # The stale row for the bad file is dropped, and listing keeps working.
        assert [row["session_id"] for row in storage.get_session_index()] == ["good1111-x"]
        assert [s.session_id for s in list_sessions(storage, config_dir, now=NOW + 600)] == ["good1111-x"]
        assert reindex(storage, config_dir).failed == 1

    def test_missing_config_dir(self, storage, tmp_path):
        assert list_sessions(storage, tmp_path / "nope", now=NOW) == []

    def test_transcript_bodies_are_never_stored(self, storage, config_dir, tmp_path):
        t = Transcript().user("Tidy the importer module\n\nSECRETPROMPTBODY should stay in the transcript only.")
        t.think("SECRETTHINKING about the plan")
        t.bash("echo SECRETCOMMAND", "SECRETOUTPUT")
        t.write_file("/work/demo/a.py", "SECRETCONTENT = 1\n")
        t.say("SECRETREPLY: all tidy now.")
        t.write_to_config(config_dir)
        refresh_index(storage, config_dir)
        storage.close()

        blob = b"".join(p.read_bytes() for p in (tmp_path / "db").iterdir())
        assert b"Tidy the importer module" in blob  # the intent is stored
        for secret in (b"SECRETPROMPTBODY", b"SECRETTHINKING", b"SECRETCOMMAND", b"SECRETOUTPUT", b"SECRETCONTENT"):
            assert secret not in blob
        assert b"SECRETREPLY" not in blob

    def test_cached_row_round_trips_open_loops(self, storage, config_dir):
        t = simple_session().user("now wire it into the scheduler")
        t.write_to_config(config_dir, mtime=NOW)
        fresh, _ = refresh_index(storage, config_dir)
        cached, stats = refresh_index(storage, config_dir)
        assert stats.cached == 1
        assert cached[0].open_loops == fresh[0].open_loops
        assert cached[0].open_loops == ['Turn 2: prompt never answered — "now wire it into the scheduler"']
        assert cached[0].ended_clean is False


# ---------------------------------------------------------------------------
# Listing, filtering, grouping, resolution
# ---------------------------------------------------------------------------


def _three_sessions(config_dir: Path) -> None:
    simple_session("Add retry logic to the upload client", session_id="aaa11111-x", cwd="/work/shop-api").ending_at(
        NOW - 1 * HOUR
    ).write_to_config(config_dir, "-work-shop-api", mtime=NOW - 1 * HOUR)
    Transcript(session_id="aaa22222-x", cwd="/work/shop-api").user("Start migrating the billing tables").ending_at(
        NOW - 30 * HOUR
    ).write_to_config(config_dir, "-work-shop-api", mtime=NOW - 30 * HOUR)
    simple_session("Add dark mode to the settings page", session_id="bbb33333-x", cwd="/work/web-ui").ending_at(
        NOW - 3 * HOUR
    ).write_to_config(config_dir, "-work-web-ui", mtime=NOW - 3 * HOUR)


class TestListAndFilter:
    def test_newest_first(self, storage, config_dir):
        _three_sessions(config_dir)
        ids = [s.session_id for s in list_sessions(storage, config_dir, now=NOW)]
        assert ids == ["aaa11111-x", "bbb33333-x", "aaa22222-x"]

    def test_project_filter(self, storage, config_dir):
        _three_sessions(config_dir)
        ids = [s.session_id for s in list_sessions(storage, config_dir, now=NOW, project="SHOP")]
        assert ids == ["aaa11111-x", "aaa22222-x"]

    def test_since_filter(self, storage, config_dir):
        _three_sessions(config_dir)
        ids = [s.session_id for s in list_sessions(storage, config_dir, now=NOW, since=parse_since("2h"))]
        assert ids == ["aaa11111-x"]

    def test_status_filter(self, storage, config_dir):
        _three_sessions(config_dir)
        assert [s.session_id for s in list_sessions(storage, config_dir, now=NOW, status="stale")] == ["aaa22222-x"]
        assert len(list_sessions(storage, config_dir, now=NOW, status="DONE")) == 2

    def test_limit_applies_after_filters(self, storage, config_dir):
        _three_sessions(config_dir)
        ids = [s.session_id for s in list_sessions(storage, config_dir, now=NOW, status="done", limit=1)]
        assert ids == ["aaa11111-x"]

    def test_empty_sessions_are_hidden_by_default(self, storage, config_dir):
        _three_sessions(config_dir)
        Transcript(session_id="ccc44444-x").user("<command-name>/model</command-name>").write_to_config(
            config_dir, mtime=NOW - 60
        )
        assert len(list_sessions(storage, config_dir, now=NOW)) == 3
        everything = list_sessions(storage, config_dir, now=NOW, include_empty=True)
        assert len(everything) == 4
        assert resolve_ident(everything, "ccc4")[0].is_empty

    def test_order_and_since_follow_the_last_message_not_the_file(self, storage, config_dir):
        # Touched an hour ago, but nothing was said in it for 200 days.
        simple_session("Port the scheduler to asyncio", session_id="old00000-x").ending_at(
            NOW - 200 * 24 * HOUR
        ).write_to_config(config_dir, mtime=NOW - 1 * HOUR)
        simple_session("Add a health endpoint", session_id="new00000-x").ending_at(NOW - 5 * HOUR).write_to_config(
            config_dir, mtime=NOW - 5 * HOUR
        )
        rows = list_sessions(storage, config_dir, now=NOW)
        assert [s.session_id for s in rows] == ["new00000-x", "old00000-x"]
        assert rows[1].last_activity == NOW - 200 * 24 * HOUR
        assert rows[1].mtime == NOW - 1 * HOUR
        recent = list_sessions(storage, config_dir, now=NOW, since=parse_since("1w"))
        assert [s.session_id for s in recent] == ["new00000-x"]

    def test_last_activity_falls_back_to_the_file_time(self):
        row = SessionSummary(session_id="a", source_file="/a", mtime_ns=int(NOW * 1e9), size_bytes=1)
        assert row.last_activity == NOW
        row.ended_at = "not a timestamp"
        assert row.last_activity == NOW
        row.ended_at = "2026-03-01T10:00:00"  # no zone: read as UTC, not local time
        assert row.to_dict()["last_activity"] == "2026-03-01T10:00:00+00:00"

    def test_exact_project_name_wins_over_substring(self, storage, config_dir):
        simple_session("Add retry logic to the client", session_id="aaa11111-x", cwd="/work/riva").ending_at(
            NOW - HOUR
        ).write_to_config(config_dir, "-work-riva", mtime=NOW - HOUR)
        simple_session("Add a login page to the site", session_id="bbb22222-x", cwd="/work/riva-web").ending_at(
            NOW - 2 * HOUR
        ).write_to_config(config_dir, "-work-riva-web", mtime=NOW - 2 * HOUR)

        def ids(project: str) -> list[str]:
            return [s.session_id for s in list_sessions(storage, config_dir, now=NOW, project=project)]

        assert ids("riva") == ["aaa11111-x"]
        assert ids("RIVA") == ["aaa11111-x"]
        assert ids("/work/riva") == ["aaa11111-x"]
        assert ids("/work/riva/") == ["aaa11111-x"]
        assert ids("riva-web") == ["bbb22222-x"]
        assert ids("riv") == ["aaa11111-x", "bbb22222-x"]  # no exact match: substring
        assert ids("work") == ["aaa11111-x", "bbb22222-x"]
        assert ids("nothing") == []

    def test_filter_sessions_is_pure(self):
        rows = [
            SessionSummary(
                session_id="a", source_file="/a", mtime_ns=int(NOW * 1e9), size_bytes=1, turns=1, status="done"
            )
        ]
        assert filter_sessions(rows, now=NOW, status="idle") == []
        assert filter_sessions(rows, now=NOW, status="done") == rows

    def test_matches_project(self):
        row = SessionSummary(
            session_id="a",
            source_file="/a",
            mtime_ns=1,
            size_bytes=1,
            project="shop-api",
            project_root="/work/shop-api",
            project_dir="-work-shop-api",
        )
        assert matches_project(row, "Shop")
        assert matches_project(row, "/work/")
        assert not matches_project(row, "web-ui")


class TestParseSince:
    @pytest.mark.parametrize(
        ("value", "seconds"),
        [("2d", 172800.0), ("12h", 43200.0), ("30m", 1800.0), ("45s", 45.0), ("1w", 604800.0), (" 1.5H ", 5400.0)],
    )
    def test_valid(self, value, seconds):
        assert parse_since(value) == seconds

    @pytest.mark.parametrize("value", ["", "2", "d", "2 days ago", "-1h", "2y"])
    def test_invalid(self, value):
        with pytest.raises(ValueError):
            parse_since(value)


class TestGroupByProject:
    def test_groups_keep_newest_first_order(self, storage, config_dir):
        _three_sessions(config_dir)
        groups = group_by_project(list_sessions(storage, config_dir, now=NOW))
        assert [(g.project, [s.session_id for s in g.sessions]) for g in groups] == [
            ("shop-api", ["aaa11111-x", "aaa22222-x"]),
            ("web-ui", ["bbb33333-x"]),
        ]
        assert groups[0].project_root == "/work/shop-api"

    def test_same_basename_different_roots_stay_separate(self):
        rows = [
            SessionSummary(
                session_id="a", source_file="/a", mtime_ns=2, size_bytes=1, project="api", project_root="/x/api"
            ),
            SessionSummary(
                session_id="b", source_file="/b", mtime_ns=1, size_bytes=1, project="api", project_root="/y/api"
            ),
        ]
        assert len(group_by_project(rows)) == 2


class TestResolveIdent:
    @pytest.fixture
    def rows(self, storage, config_dir):
        _three_sessions(config_dir)
        simple_session("ok", session_id="ddd55555-x", cwd="/work/web-ui").raw(
            {"type": "ai-title", "aiTitle": "Quarterly Numbers"}
        ).raw({"type": "user", "slug": "calm-green-heron", "message": {"role": "user", "content": []}}).write_to_config(
            config_dir, "-work-web-ui", mtime=NOW - 9 * HOUR
        )
        return list_sessions(storage, config_dir, now=NOW, include_empty=True)

    def test_id_prefix(self, rows):
        assert [s.session_id for s in resolve_ident(rows, "bbb")] == ["bbb33333-x"]

    def test_id_prefix_is_case_insensitive(self, rows):
        assert [s.session_id for s in resolve_ident(rows, "BBB333")] == ["bbb33333-x"]

    def test_ambiguous_prefix_returns_all_matches(self, rows):
        assert [s.session_id for s in resolve_ident(rows, "aaa")] == ["aaa11111-x", "aaa22222-x"]

    def test_full_id(self, rows):
        assert [s.session_id for s in resolve_ident(rows, "aaa22222-x")] == ["aaa22222-x"]

    def test_slug(self, rows):
        assert [s.session_id for s in resolve_ident(rows, "calm-green-heron")] == ["ddd55555-x"]
        assert [s.session_id for s in resolve_ident(rows, "green-her")] == ["ddd55555-x"]

    def test_intent_substring(self, rows):
        assert [s.session_id for s in resolve_ident(rows, "DARK MODE")] == ["bbb33333-x"]

    def test_title_substring(self, rows):
        assert [s.session_id for s in resolve_ident(rows, "quarterly")] == ["ddd55555-x"]

    def test_ambiguous_intent_returns_all_matches(self, rows):
        assert [s.session_id for s in resolve_ident(rows, "add ")] == ["aaa11111-x", "bbb33333-x"]

    def test_id_prefix_wins_over_intent(self, rows):
        # "add" is in two intents, but nothing else; "aaa1" is an id prefix only.
        assert [s.session_id for s in resolve_ident(rows, "aaa1")] == ["aaa11111-x"]

    def test_latest_skips_empty_sessions(self):
        empty = SessionSummary(session_id="e", source_file="/e.jsonl", mtime_ns=2, size_bytes=1)
        real = SessionSummary(session_id="r", source_file="/r.jsonl", mtime_ns=1, size_bytes=1, turns=1)
        assert resolve_ident([empty, real], "latest") == [real]
        assert resolve_ident([empty], "latest") == [empty]

    def test_two_transcripts_carrying_the_same_session_id(self, storage, config_dir):
        shared = "aaaa1111-0000-4000-8000-000000000001"
        one = simple_session("Add retry logic to the client", session_id=shared)
        one.write(config_dir / "projects" / "-work-demo" / f"{shared}.jsonl", NOW)
        two = simple_session("Add a login page to the site", session_id=shared)
        two.write(config_dir / "projects" / "-work-demo" / "bbbb2222-0000-4000-8000-000000000002.jsonl", NOW)
        rows = list_sessions(storage, config_dir, now=NOW + 600)
        assert sorted(row.handle for row in rows) == ["aaaa1111", "bbbb2222"]
        # Each stays selectable by the handle it is listed under.
        assert [r.intent for r in resolve_ident(rows, "aaaa1111")] == ["Add retry logic to the client"]
        assert [r.intent for r in resolve_ident(rows, shared)] == ["Add retry logic to the client"]
        assert [r.intent for r in resolve_ident(rows, "bbbb2222")] == ["Add a login page to the site"]

    def test_session_id_still_matches_when_the_file_is_named_otherwise(self):
        row = SessionSummary(session_id="cafe1234-x", source_file="/p/renamed.jsonl", mtime_ns=1, size_bytes=1)
        assert resolve_ident([row], "cafe") == [row]
        assert resolve_ident([row], "renamed") == [row]
        assert row.handle == "renamed"

    def test_latest(self, rows):
        assert [s.session_id for s in resolve_ident(rows, "latest")] == ["aaa11111-x"]

    def test_no_match(self, rows):
        assert resolve_ident(rows, "zzz-nothing") == []
        assert resolve_ident(rows, "  ") == []


class TestLoopsAcceptExplicitArguments:
    def test_detect_open_loops_without_precomputed_turns(self, tmp_path):
        sess = _parse(simple_session().user("now wire it into the scheduler"), tmp_path)
        assert [loop.kind for loop in detect_open_loops(sess)] == ["unanswered"]
