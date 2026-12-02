"""Tests for the transcript fields the forensic parser exposes to sessions/handoff."""

from __future__ import annotations

import pytest

from riva.core.forensic import Action, Turn, parse_session
from tests.transcript_fixtures import Transcript


def _parse(transcript: Transcript, tmp_path):
    return parse_session(transcript.write(tmp_path / "session.jsonl"))


class TestDefaults:
    def test_hand_built_objects_keep_old_defaults(self):
        action = Action(tool_name="Bash", input_summary="ls")
        assert action.success is True
        assert action.answered is True
        assert action.is_error is None
        assert action.denied is False
        assert action.todo_markers == []
        turn = Turn(index=0, prompt="hi")
        assert turn.kind == "human"
        assert turn.interrupted is False
        assert turn.has_api_error is False


class TestToolFailure:
    def test_is_error_true_marks_failure_and_dead_end(self, tmp_path):
        t = Transcript().user("run the tests")
        t.tool("Bash", {"command": "pytest"}, "all quiet here", is_error=True)
        sess = _parse(t, tmp_path)
        action = sess.turns[0].actions[0]
        assert action.success is False
        assert action.is_error is True
        assert sess.turns[0].is_dead_end is True

    def test_is_error_false_overrides_scary_output(self, tmp_path):
        t = Transcript().user("run the tests")
        t.tool("Bash", {"command": "pytest"}, "0 failed, 0 error", is_error=False)
        sess = _parse(t, tmp_path)
        action = sess.turns[0].actions[0]
        assert action.success is True
        assert action.is_error is False
        assert sess.turns[0].is_dead_end is False

    def test_structured_result_means_success_when_flag_absent(self, tmp_path):
        t = Transcript().user("look at the handler")
        t.tool("Read", {"file_path": "/work/demo/a.py"}, "raise ValueError('error')", tool_use_result={"type": "text"})
        action = _parse(t, tmp_path).turns[0].actions[0]
        assert action.success is True
        assert action.is_error is False

    def test_string_result_means_failure_when_flag_absent(self, tmp_path):
        t = Transcript().user("look at the handler")
        t.tool("Read", {"file_path": "/work/demo/a.py"}, "nothing here", tool_use_result="Error: file is missing")
        action = _parse(t, tmp_path).turns[0].actions[0]
        assert action.success is False
        assert action.is_error is True

    def test_heuristic_is_the_fallback(self, tmp_path):
        t = Transcript().user("run it")
        t.tool("Bash", {"command": "make"}, "Traceback (most recent call last)")
        t.tool("Bash", {"command": "ls"}, "a.txt b.txt")
        sess = _parse(t, tmp_path)
        failed, fine = sess.turns[0].actions
        assert failed.success is False and failed.is_error is None
        assert fine.success is True and fine.is_error is None
        assert sess.turns[0].is_dead_end is True

    def test_user_rejection_is_denied_not_dead_end(self, tmp_path):
        t = Transcript().user("clean up")
        t.tool(
            "Bash",
            {"command": "rm -rf build"},
            "The user doesn't want to proceed with this tool use.",
            is_error=True,
            tool_use_result="User rejected tool use",
            toolDenialKind="user-rejected",
        )
        sess = _parse(t, tmp_path)
        action = sess.turns[0].actions[0]
        assert action.denied is True
        assert action.success is False
        assert sess.turns[0].is_dead_end is False


class TestPendingActions:
    def test_unanswered_call_is_exposed(self, tmp_path):
        t = Transcript().user("deploy it")
        t.bash("make build")
        t.tool_use("Bash", {"command": "make deploy"})
        sess = _parse(t, tmp_path)
        assert [a.input_summary for a in sess.pending_actions] == ["make deploy"]
        assert sess.pending_actions[0].answered is False
        assert sess.turns[0].actions[0].answered is True

    def test_all_answered_means_none_pending(self, tmp_path):
        t = Transcript().user("deploy it")
        t.bash("make build")
        assert _parse(t, tmp_path).pending_actions == []


class TestTodoMarkers:
    def test_write_content_markers_are_captured(self, tmp_path):
        t = Transcript().user("stub the client")
        t.write_file("/work/demo/client.py", "def send():\n    # TODO: handle retries\n    pass\n")
        action = _parse(t, tmp_path).turns[0].actions[0]
        assert action.todo_markers == ["# TODO: handle retries"]

    def test_markers_already_present_are_not_attributed(self, tmp_path):
        t = Transcript().user("tweak the client")
        t.edit("/work/demo/client.py", old="# FIXME: slow\nx = 1", new="# FIXME: slow\nx = 2")
        action = _parse(t, tmp_path).turns[0].actions[0]
        assert action.todo_markers == []
        assert action.todo_removed == []

    def test_removed_markers_are_recorded(self, tmp_path):
        t = Transcript().user("finish the client")
        t.edit("/work/demo/client.py", old="# TODO: handle retries\npass", new="retry()")
        action = _parse(t, tmp_path).turns[0].actions[0]
        assert action.todo_removed == ["# TODO: handle retries"]

    def test_capture_is_bounded(self, tmp_path):
        body = "\n".join(f"# TODO: item {i} " + "x" * 300 for i in range(10))
        t = Transcript().user("stub everything")
        t.write_file("/work/demo/big.py", body)
        action = _parse(t, tmp_path).turns[0].actions[0]
        assert len(action.todo_markers) == 3
        assert all(len(m) <= 120 for m in action.todo_markers)

    def test_word_containing_marker_is_ignored(self, tmp_path):
        t = Transcript().user("write the list")
        t.write_file("/work/demo/notes.py", "MASTODON = 1\nXXXL = 2\ntodos = []\n")
        assert _parse(t, tmp_path).turns[0].actions[0].todo_markers == []

    def test_multiedit_markers(self, tmp_path):
        t = Transcript().user("patch it")
        t.tool(
            "MultiEdit",
            {"file_path": "/work/demo/a.py", "edits": [{"old_string": "a", "new_string": "b  # XXX: revisit"}]},
            "ok",
            tool_use_result={"filePath": "/work/demo/a.py"},
        )
        turn = _parse(t, tmp_path).turns[0]
        assert turn.actions[0].todo_markers == ["b  # XXX: revisit"]
        assert turn.files_written == ["/work/demo/a.py"]


class TestTurnKinds:
    def test_kinds(self, tmp_path):
        t = Transcript()
        t.user("<local-command-caveat>Caveat: generated</local-command-caveat>", isMeta=True)
        t.user("<command-name>/model</command-name>\n<command-message>model</command-message>")
        t.user("<local-command-stdout>Set model</local-command-stdout>")
        t.user("please add a health endpoint")
        t.user(
            "<task-notification><status>completed</status></task-notification>", origin={"kind": "task-notification"}
        )
        t.user("This session is being continued from a previous conversation that ran out of context.")
        t.user_blocks("# Skill body\n\nDo the thing.", isMeta=True, turnCompanion=True)
        sess = _parse(t, tmp_path)
        assert [turn.kind for turn in sess.turns] == [
            "meta",
            "command",
            "command",
            "human",
            "notification",
            "continuation",
            "meta",
        ]

    def test_interruption_marks_previous_turn(self, tmp_path):
        t = Transcript().user("refactor the parser")
        t.bash("pytest -q")
        t.interrupt()
        sess = _parse(t, tmp_path)
        assert [turn.kind for turn in sess.turns] == ["human", "interrupt"]
        assert sess.turns[0].interrupted is True
        assert sess.turns[1].interrupted is False

    def test_interruption_variant_without_event_key(self, tmp_path):
        t = Transcript().user("refactor the parser")
        t.user_blocks("[Request interrupted by user for tool use]")
        sess = _parse(t, tmp_path)
        assert sess.turns[1].kind == "interrupt"
        assert sess.turns[0].interrupted is True

    def test_queued_prompt_is_noted_without_splitting_the_turn(self, tmp_path):
        t = Transcript().user("build the exporter")
        t.bash("make")
        t.say("Built.")
        t.queued_prompt("also add a csv option")
        t.say("Added both.")
        t.queued_prompt("<task-notification>done</task-notification>", mode="task-notification")
        sess = _parse(t, tmp_path)
        # Turn numbering is what it was before queued prompts were recognised.
        assert [(turn.index, turn.prompt) for turn in sess.turns] == [(0, "build the exporter")]
        turn = sess.turns[0]
        assert turn.response_text == "Built.Added both."
        assert [q.prompt for q in turn.queued_prompts] == ["also add a csv option"]
        queued = turn.queued_prompts[0]
        assert (queued.actions_before, queued.text_blocks_before, queued.ended_with_text) == (1, 1, True)
        assert queued.timestamp is not None


class TestAssistantReply:
    def test_ends_with_text(self, tmp_path):
        t = Transcript().user("fix it")
        t.say("Looking.")
        t.bash("make")
        sess = _parse(t, tmp_path)
        assert sess.turns[0].ends_with_text is False
        assert sess.turns[0].last_text == "Looking."

        t.say("Fixed.")
        sess = _parse(t, tmp_path)
        assert sess.turns[0].ends_with_text is True
        assert sess.turns[0].last_text == "Fixed."
        assert sess.turns[0].text_blocks == ["Looking.", "Fixed."]
        assert sess.turns[0].response_text == "Looking.Fixed."

    def test_api_error_is_not_a_reply(self, tmp_path):
        t = Transcript().user("fix it").api_error()
        turn = _parse(t, tmp_path).turns[0]
        assert turn.has_api_error is True
        assert turn.ends_with_text is False
        assert turn.last_text == ""


class TestSessionMetadata:
    def test_first_cwd_wins(self, tmp_path):
        t = Transcript(cwd="/work/demo").user("start")
        t.cwd = "/work/demo/deep/inside"
        t.say("ok")
        assert _parse(t, tmp_path).cwd == "/work/demo"

    def test_ai_title_and_message_bounds(self, tmp_path):
        t = Transcript().user("start").say("ok")
        t.raw({"type": "ai-title", "aiTitle": "Health endpoint", "sessionId": t.session_id})
        t.raw({"type": "system", "subtype": "away_summary", "timestamp": "2026-03-09T00:00:00Z"})
        sess = _parse(t, tmp_path)
        assert sess.ai_title == "Health endpoint"
        assert sess.first_message_at == "2026-03-01T10:00:01Z"
        assert sess.last_message_at == "2026-03-01T10:00:02Z"
        assert sess.timestamp_end == "2026-03-09T00:00:00Z"

    def test_session_id_alternate_key(self, tmp_path):
        t = Transcript().user("start")
        del t.events[0]["sessionId"]
        t.events[0]["session_id"] = "from-alt-key"
        assert _parse(t, tmp_path).session_id == "from-alt-key"


class TestTodoMarkersAreComments:
    @pytest.mark.parametrize(
        "line",
        [
            "# TODO: handle retries",
            "x = 1  # FIXME(sam): off by one",
            "// TODO handle the empty case",
            "/* XXX: revisit */",
            " * TODO: document the return value",
            "-- TODO: add an index",
            "<!-- TODO: fill this in -->",
        ],
    )
    def test_comment_markers_count(self, tmp_path, line):
        t = Transcript().user("write the module")
        t.write_file("/work/demo/mod.txt", f"first\n{line}\nlast\n")
        assert _parse(t, tmp_path).turns[0].actions[0].todo_markers == [line.strip()]

    @pytest.mark.parametrize(
        "line",
        [
            "4. TODO/FIXME/XXX markers the session wrote and did not remove;",
            "# (4) TODO markers the session wrote and left in place",
            'assert action.todo_markers == ["# TODO: handle retries"]',
            "t.write_file(path, '# TODO: add retries')",
            "The TODO list feature needs a redesign.",
            "TODO: think about this",
            "todo = load('# not a marker')",
        ],
    )
    def test_prose_and_string_literals_do_not(self, tmp_path, line):
        t = Transcript().user("write the module")
        t.write_file("/work/demo/mod.txt", f"first\n{line}\nlast\n")
        assert _parse(t, tmp_path).turns[0].actions[0].todo_markers == []


class TestMalformedEvents:
    """Shapes the parser does not expect must not raise."""

    @pytest.mark.parametrize(
        "event",
        [
            {"type": "user", "sessionId": "cccc", "message": "notadict"},
            {
                "type": "user",
                "sessionId": "cccc",
                "message": {"role": "user", "content": [{"type": "text", "text": None}]},
            },
            {"type": "user", "sessionId": 12345, "message": {"role": "user", "content": "fix the importer please"}},
            {
                "type": "assistant",
                "sessionId": "cccc",
                "message": {"role": "assistant", "content": [{"type": "text", "text": None}]},
            },
            {"type": "assistant", "sessionId": "cccc", "message": None},
        ],
    )
    def test_does_not_raise(self, tmp_path, event):
        t = Transcript().user("build the exporter").raw(event).say("Done.")
        sess = _parse(t, tmp_path)
        assert isinstance(sess.session_id, str)
        assert sess.turns

    def test_skill_call_with_non_dict_input(self, tmp_path):
        t = Transcript().user("run the skill")
        t.tool("Skill", "not-a-dict")  # type: ignore[arg-type]
        assert _parse(t, tmp_path).turns[0].actions[0].tool_name == "Skill"
