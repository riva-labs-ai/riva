"""Tests for the ``riva sessions`` and ``riva handoff`` commands.

Every test runs with an isolated HOME, working directory, SQLite store and
transcripts directory; nothing here touches the real ~/.claude or ~/.config/riva.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from riva.cli import cli
from riva.core.rules import HANDOFF_MARKER_BEGIN, HANDOFF_MARKER_END, MARKER_BEGIN, MARKER_END
from tests.transcript_fixtures import Transcript, simple_session

ID_DONE = "aaaa1111-0000-4000-8000-000000000001"
ID_IDLE = "aaaa2222-0000-4000-8000-000000000002"
ID_STALE = "bbbb3333-0000-4000-8000-000000000003"

MINUTE = 60.0
HOUR = 3600.0


class Env:
    """Paths of one isolated test environment."""

    def __init__(self, home: Path):
        self.home = home
        self.config_dir = home / ".claude"
        self.db_path = home / ".config" / "riva" / "riva.db"
        self.handoffs_dir = home / ".config" / "riva" / "handoffs"
        self.shop = home / "work" / "shop-api"
        self.blog = home / "work" / "blog"
        self.runner = CliRunner()

    def invoke(self, *args: str):
        return self.runner.invoke(cli, list(args))

    def seed(self) -> None:
        """Three sessions in two projects: one done, one idle (interrupted), one stale."""
        now = time.time()
        self.shop.mkdir(parents=True)
        self.blog.mkdir(parents=True)

        done = Transcript(session_id=ID_DONE, cwd=str(self.shop))
        done.user("Add retry logic to the upload client")
        done.read(str(self.shop / "client.py"))
        done.write_file(str(self.shop / "retry.py"), "def retry():\n    return 1\n")
        done.say("Retries are in place and the tests pass.")
        done.ending_at(now - 10 * MINUTE).write_to_config(self.config_dir, "-work-shop-api", mtime=now - 10 * MINUTE)

        idle = Transcript(session_id=ID_IDLE, cwd=str(self.shop))
        idle.user("Add pagination to the orders endpoint")
        idle.edit(str(self.shop / "orders.py"))
        idle.say("Working on the cursor format next.")
        idle.interrupt()
        idle.ending_at(now - 3 * HOUR).write_to_config(self.config_dir, "-work-shop-api", mtime=now - 3 * HOUR)

        stale = Transcript(session_id=ID_STALE, cwd=str(self.blog))
        stale.user("Add an RSS feed to the blog")
        stale.tool_use("Bash", {"command": "make feed"})
        stale.ending_at(now - 72 * HOUR).write_to_config(self.config_dir, "-work-blog", mtime=now - 72 * HOUR)


@pytest.fixture
def env(tmp_path, monkeypatch) -> Env:
    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.chdir(cwd)
    environment = Env(home)
    monkeypatch.setattr("riva.core.storage._DEFAULT_DB_PATH", environment.db_path)
    return environment


@pytest.fixture
def seeded(env) -> Env:
    env.seed()
    return env


class TestSessionsList:
    def test_empty(self, env):
        result = env.invoke("sessions")
        assert result.exit_code == 0
        assert "No sessions found" in result.output

    def test_empty_json(self, env):
        result = env.invoke("sessions", "--json")
        assert result.exit_code == 0
        assert json.loads(result.output) == []

    def test_grouped_by_project_newest_first(self, seeded):
        result = seeded.invoke("sessions")
        assert result.exit_code == 0, result.output
        out = result.output
        assert "shop-api" in out and "(2 sessions)" in out
        assert "blog" in out and "(1 session)" in out
        assert out.index("shop-api") < out.index("blog")
        assert out.index("Add retry logic") < out.index("Add pagination") < out.index("Add an RSS feed")
        assert "✓ done" in out and "○ idle" in out and "◌ stale" in out
        assert "Claude Code" in out
        assert "10m ago" in out and "3h ago" in out and "3d ago" in out
        assert "1 turn" in out and "1 file" in out and "0 open" in out
        assert "riva sessions show" in out

    def test_list_subcommand_matches_default(self, seeded):
        assert seeded.invoke("sessions", "list", "--json").output == seeded.invoke("sessions", "--json").output

    def test_uses_isolated_storage(self, seeded):
        assert not seeded.db_path.exists()
        seeded.invoke("sessions")
        assert seeded.db_path.exists()

    def test_json_shape(self, seeded):
        result = seeded.invoke("sessions", "--json")
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert [d["session_id"] for d in data] == [ID_DONE, ID_IDLE, ID_STALE]
        first = data[0]
        expected_keys = {
            "session_id",
            "short_id",
            "agent",
            "status",
            "intent",
            "project",
            "project_path",
            "last_activity",
            "turns",
            "files_written",
            "open_loops",
            "open_loop_count",
        }
        assert expected_keys <= set(first)
        assert first["agent"] == "Claude Code"
        assert first["project"] == "shop-api"
        assert first["project_path"] == str(seeded.shop)
        assert first["intent"] == "Add retry logic to the upload client"
        assert first["status"] == "done"
        assert first["turns"] == 1
        assert first["files_written"] == 1
        assert first["open_loops"] == [] and first["open_loop_count"] == 0
        assert first["last_activity"].endswith("+00:00")
        assert [d["status"] for d in data] == ["done", "idle", "stale"]
        for entry in data[1:]:
            assert isinstance(entry["open_loops"], list)
            assert entry["open_loop_count"] == len(entry["open_loops"]) >= 1
            assert all(isinstance(loop, str) for loop in entry["open_loops"])

    def test_filter_project(self, seeded):
        data = json.loads(seeded.invoke("sessions", "--project", "BLOG", "--json").output)
        assert [d["session_id"] for d in data] == [ID_STALE]

    def test_filter_since(self, seeded):
        data = json.loads(seeded.invoke("sessions", "--since", "1h", "--json").output)
        assert [d["session_id"] for d in data] == [ID_DONE]
        data = json.loads(seeded.invoke("sessions", "--since", "1d", "--json").output)
        assert [d["session_id"] for d in data] == [ID_DONE, ID_IDLE]

    def test_invalid_since(self, seeded):
        result = seeded.invoke("sessions", "--since", "soon")
        assert result.exit_code == 1
        assert "invalid duration" in result.output

    def test_filter_status(self, seeded):
        data = json.loads(seeded.invoke("sessions", "--status", "idle", "--json").output)
        assert [d["session_id"] for d in data] == [ID_IDLE]

    def test_invalid_status(self, seeded):
        assert seeded.invoke("sessions", "--status", "asleep").exit_code == 2

    def test_limit(self, seeded):
        data = json.loads(seeded.invoke("sessions", "--limit", "2", "--json").output)
        assert [d["session_id"] for d in data] == [ID_DONE, ID_IDLE]
        assert len(json.loads(seeded.invoke("sessions", "--limit", "0", "--json").output)) == 3

    def test_no_match_message(self, seeded):
        result = seeded.invoke("sessions", "--project", "nope")
        assert result.exit_code == 0
        assert "No sessions found matching those filters" in result.output

    def test_live_session(self, seeded):
        simple_session(session_id="cccc4444-0000-4000-8000-000000000004", cwd=str(seeded.blog)).write_to_config(
            seeded.config_dir, "-work-blog"
        )
        data = json.loads(seeded.invoke("sessions", "--status", "live", "--json").output)
        assert [d["short_id"] for d in data] == ["cccc4444"]

    @pytest.mark.parametrize("columns", [80, 100, 120, 140, 200])
    def test_only_the_intent_gives_way_on_a_narrow_terminal(self, env, monkeypatch, columns):
        monkeypatch.setenv("COLUMNS", str(columns))
        now = time.time()
        long_intent = "Implement the rate limiter for the public API and make sure it is covered by tests"
        for n, (sid, prompt) in enumerate([(ID_DONE, long_intent), (ID_IDLE, "Write the changelog entry")]):
            t = Transcript(session_id=sid, cwd="/work/demo").user(prompt)
            t.write_file("/work/demo/a.py").say("All done.")
            t.ending_at(now - (n + 1) * HOUR).write_to_config(env.config_dir, mtime=now - (n + 1) * HOUR)
        result = env.invoke("sessions")
        assert result.exit_code == 0, result.output
        rows = [line for line in result.output.splitlines() if "✓ done" in line]
        assert len(rows) == 2
        for line, sid, age in zip(rows, (ID_DONE, ID_IDLE), ("1h ago", "2h ago")):
            assert len(line) <= columns
            for cell in ("✓ done", age, "1 turn", "1 file", "0 open", sid[:8]):
                assert cell in line, (columns, line)
        assert "Write the changelog entry" in rows[1]
        assert "Implement the rate" in rows[0]
        if columns >= 200:
            assert long_intent[:79] in rows[0] or "covered by" in rows[0]
            assert "Claude Code" in rows[0]
        if columns == 80:
            assert "…" in rows[0]

    def test_very_narrow_terminal_keeps_every_cell(self, seeded, monkeypatch):
        monkeypatch.setenv("COLUMNS", "40")
        out = seeded.invoke("sessions").output
        for cell in ("✓ done", "○ idle", "◌ stale", "aaaa1111", "aaaa2222", "bbbb3333", "0 open"):
            assert cell in out

    def test_last_activity_is_the_last_message_not_the_file_time(self, env):
        now = time.time()
        t = simple_session("Port the scheduler to asyncio", session_id=ID_DONE)
        t.ending_at(now - 40 * 24 * HOUR).write_to_config(env.config_dir, mtime=now - HOUR)
        assert "40d ago" in env.invoke("sessions").output
        data = json.loads(env.invoke("sessions", "--json").output)
        assert data[0]["last_activity"] < data[0]["modified_at"]
        assert json.loads(env.invoke("sessions", "--since", "1w", "--json").output) == []

    def test_exact_project_name_is_preferred(self, seeded):
        now = time.time()
        other = simple_session("Draft the blog-engine roadmap", session_id="cccc4444-0000-4000-8000-000000000004")
        other.cwd = None
        t = Transcript(session_id="cccc4444-0000-4000-8000-000000000004", cwd=str(seeded.home / "work" / "blog-engine"))
        t.user("Draft the blog-engine roadmap").say("Drafted.")
        t.ending_at(now - MINUTE * 30).write_to_config(seeded.config_dir, "-work-blog-engine", mtime=now - MINUTE * 30)
        data = json.loads(seeded.invoke("sessions", "--project", "blog", "--json").output)
        assert [d["project"] for d in data] == ["blog"]
        data = json.loads(seeded.invoke("sessions", "--project", "blo", "--json").output)
        assert sorted(d["project"] for d in data) == ["blog", "blog-engine"]

    def test_unreadable_transcript_does_not_break_the_command(self, seeded, monkeypatch):
        from riva.core import sessions as sessions_module

        real = sessions_module.parse_session

        def choke(path, *args, **kwargs):
            if Path(path).stem == ID_STALE:
                raise TypeError("'int' object is not subscriptable")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(sessions_module, "parse_session", choke)
        data = json.loads(seeded.invoke("sessions", "--json").output)
        assert [d["session_id"] for d in data] == [ID_DONE, ID_IDLE]
        assert seeded.invoke("handoff", "aaaa1111").exit_code == 0
        result = seeded.invoke("sessions", "show", "bbbb3333")
        assert result.exit_code == 1 and "no session matches" in result.output
        assert "1 unreadable and skipped" in seeded.invoke("sessions", "reindex").output

    def test_help_says_status_is_heuristic(self, env):
        result = env.invoke("sessions", "--help")
        assert result.exit_code == 0
        assert "heuristic" in result.output


class TestSessionsShow:
    def test_by_id_prefix(self, seeded):
        result = seeded.invoke("sessions", "show", "aaaa1111")
        assert result.exit_code == 0, result.output
        assert result.output.startswith('# Handoff — shop-api — "Add retry logic to the upload client"')
        assert "## Open loops" in result.output
        assert "riva forensic timeline aaaa1111" in result.output

    def test_by_intent_substring(self, seeded):
        result = seeded.invoke("sessions", "show", "rss FEED")
        assert result.exit_code == 0
        assert result.output.startswith("# Handoff — blog")

    def test_hint_and_ident_use_the_transcript_file_name(self, env):
        shared = ID_DONE
        directory = env.config_dir / "projects" / "-work-demo"
        simple_session("Add retry logic to the client", session_id=shared).write(directory / f"{shared}.jsonl")
        simple_session("Add a login page to the site", session_id=shared).write(directory / f"{ID_IDLE}.jsonl")
        listing = env.invoke("sessions").output
        assert "aaaa1111" in listing and "aaaa2222" in listing
        result = env.invoke("sessions", "show", "aaaa2222")
        assert result.exit_code == 0, result.output
        assert "Add a login page to the site" in result.output
        assert "riva forensic timeline aaaa2222" in result.output
        assert env.invoke("sessions", "show", shared).exit_code == 0
        assert env.invoke("forensic", "timeline", "aaaa2222").exit_code == 0

    def test_show_does_not_save_a_brief(self, seeded):
        seeded.invoke("sessions", "show", "aaaa1111")
        assert not seeded.handoffs_dir.exists()

    def test_not_found(self, seeded):
        result = seeded.invoke("sessions", "show", "zzzz")
        assert result.exit_code == 1
        assert "no session matches 'zzzz'" in result.output

    def test_ambiguous_lists_candidates(self, seeded):
        result = seeded.invoke("sessions", "show", "aaaa")
        assert result.exit_code == 1
        assert "ambiguous" in result.output
        assert "aaaa1111  shop-api  Add retry logic to the upload client" in result.output
        assert "aaaa2222  shop-api  Add pagination to the orders endpoint" in result.output
        assert "bbbb3333" not in result.output

    def test_ambiguous_intent(self, seeded):
        result = seeded.invoke("sessions", "show", "add")
        assert result.exit_code == 1
        assert "3 sessions match" in result.output

    def test_no_sessions(self, env):
        result = env.invoke("sessions", "show", "latest")
        assert result.exit_code == 1
        assert "no Claude Code sessions found" in result.output


class TestSessionsReindex:
    def test_reindex(self, seeded):
        seeded.invoke("sessions")
        result = seeded.invoke("sessions", "reindex", "--json")
        assert result.exit_code == 0
        assert json.loads(result.output) == {"total": 3, "parsed": 3, "cached": 0, "pruned": 0, "failed": 0}

    def test_reindex_text(self, seeded):
        result = seeded.invoke("sessions", "reindex")
        assert result.exit_code == 0
        assert "Reindexed" in result.output and "3 sessions" in result.output

    def test_deleted_transcript_disappears(self, seeded):
        seeded.invoke("sessions")
        (seeded.config_dir / "projects" / "-work-blog" / f"{ID_STALE}.jsonl").unlink()
        data = json.loads(seeded.invoke("sessions", "--json").output)
        assert [d["session_id"] for d in data] == [ID_DONE, ID_IDLE]


class TestHandoff:
    def test_stdout_is_the_brief_and_is_deterministic(self, seeded):
        first = seeded.invoke("handoff", "aaaa1111")
        second = seeded.invoke("handoff", "aaaa1111")
        assert first.exit_code == 0, first.output
        assert first.output == second.output
        out = first.output
        assert out.startswith('# Handoff — shop-api — "Add retry logic to the upload client"\n')
        sections = ["## Goal", "## Decisions", "## Changed", "## Read but not changed", "## Open loops", "## Where"]
        positions = [out.index(section) for section in sections]
        assert positions == sorted(positions)
        assert "retry.py" in out
        assert "None detected." in out  # open loops
        assert "None detected (only sentences with an explicit decision cue" in out

    def test_brief_is_saved(self, seeded):
        result = seeded.invoke("handoff", "aaaa1111")
        saved = seeded.handoffs_dir / f"{ID_DONE}.md"
        assert saved.read_text() == result.output

    def test_default_picks_latest_unfinished(self, seeded):
        result = seeded.invoke("handoff")
        assert result.exit_code == 0
        assert result.output.startswith('# Handoff — shop-api — "Add pagination to the orders endpoint"')
        assert result.output == seeded.invoke("handoff", "--latest").output

    def test_latest_with_project(self, seeded):
        result = seeded.invoke("handoff", "--latest", "--project", "blog")
        assert result.exit_code == 0
        assert result.output.startswith('# Handoff — blog — "Add an RSS feed to the blog"')
        assert (seeded.handoffs_dir / f"{ID_STALE}.md").is_file()

    def test_latest_when_everything_is_done(self, env):
        simple_session(session_id=ID_DONE).write_to_config(env.config_dir, mtime=time.time() - HOUR)
        result = env.invoke("handoff", "--latest")
        assert result.exit_code == 1
        assert "no unfinished session" in result.output

    def test_latest_and_ident_conflict(self, seeded):
        result = seeded.invoke("handoff", "aaaa1111", "--latest")
        assert result.exit_code == 1
        assert "not both" in result.output

    def test_no_sessions(self, env):
        result = env.invoke("handoff")
        assert result.exit_code == 1
        assert "no Claude Code sessions found" in result.output
        assert not env.handoffs_dir.exists()

    def test_no_match(self, seeded):
        result = seeded.invoke("handoff", "zzzz")
        assert result.exit_code == 1
        assert "no session matches 'zzzz'" in result.output

    def test_ambiguous(self, seeded):
        result = seeded.invoke("handoff", "aaaa")
        assert result.exit_code == 1
        assert "ambiguous" in result.output
        assert "aaaa1111  shop-api" in result.output and "aaaa2222  shop-api" in result.output
        assert not seeded.handoffs_dir.exists()

    def test_project_narrows_an_ambiguous_ident(self, seeded):
        result = seeded.invoke("handoff", "add", "--project", "blog")
        assert result.exit_code == 0
        assert result.output.startswith("# Handoff — blog")

    def test_out(self, seeded, tmp_path):
        target = tmp_path / "briefs" / "brief.md"
        result = seeded.invoke("handoff", "aaaa1111", "--out", str(target))
        assert result.exit_code == 0, result.output
        body = target.read_text()
        assert body.startswith("# Handoff — shop-api")
        lines = len(body.splitlines())
        assert (
            result.output.strip() == f"Brief for aaaa1111 (Claude Code, shop-api) written to {target} — {lines} lines."
        )
        assert (seeded.handoffs_dir / f"{ID_DONE}.md").read_text() == body

    def test_clipboard(self, seeded, monkeypatch):
        copied: list[str] = []
        monkeypatch.setattr("riva.core.handoff.copy_to_clipboard", lambda text: copied.append(text) or "pbcopy")
        result = seeded.invoke("handoff", "aaaa1111", "--clipboard")
        assert result.exit_code == 0, result.output
        assert result.output.startswith("Brief for aaaa1111 (Claude Code, shop-api) copied — ")
        assert len(copied) == 1 and copied[0].startswith("# Handoff — shop-api")

    def test_clipboard_unavailable(self, seeded, monkeypatch):
        monkeypatch.setattr("riva.core.handoff.clipboard_command", lambda: None)
        result = seeded.invoke("handoff", "aaaa1111", "--clipboard")
        assert result.exit_code == 1
        assert "no clipboard tool found" in result.output


class TestHandoffInject:
    def test_inject_creates_block(self, seeded):
        result = seeded.invoke("handoff", "aaaa1111", "--inject")
        assert result.exit_code == 0, result.output
        claude_md = seeded.shop / "CLAUDE.md"
        assert f"injected into {claude_md}" in result.output
        text = claude_md.read_text()
        assert text.count(HANDOFF_MARKER_BEGIN) == 1 and text.count(HANDOFF_MARKER_END) == 1
        assert "Add retry logic to the upload client" in text

    def test_inject_replaces_previous_handoff(self, seeded):
        seeded.invoke("handoff", "aaaa1111", "--inject")
        seeded.invoke("handoff", "aaaa2222", "--inject")
        text = (seeded.shop / "CLAUDE.md").read_text()
        assert text.count(HANDOFF_MARKER_BEGIN) == 1
        assert "Add pagination to the orders endpoint" in text
        assert "Add retry logic to the upload client" not in text

    def test_inject_keeps_crlf_user_content_byte_for_byte(self, seeded, monkeypatch):
        user = b"# My project\r\n\r\nnotes here\r\n"
        target = seeded.shop / "CLAUDE.md"
        target.write_bytes(user)
        assert seeded.invoke("handoff", "aaaa1111", "--inject").exit_code == 0
        injected = target.read_bytes()
        assert injected.startswith(user) and "→".encode() in injected
        assert b"\n" not in injected.replace(b"\r\n", b"")
        monkeypatch.chdir(seeded.shop)
        assert seeded.invoke("workspace", "eject").exit_code == 0
        assert target.read_bytes() == user

    def test_inject_encoding_failure_is_a_clean_error(self, seeded, monkeypatch):
        import locale

        monkeypatch.setattr(locale, "getpreferredencoding", lambda *args: "cp1252")
        (seeded.shop / "CLAUDE.md").write_bytes("# Café\n".encode("cp1252"))  # legacy encoding; brief has an arrow
        result = seeded.invoke("handoff", "aaaa1111", "--inject")
        assert result.exit_code == 1
        assert "Error: --inject:" in result.output
        assert (seeded.shop / "CLAUDE.md").read_bytes() == "# Café\n".encode("cp1252")

    def test_inject_missing_project_root(self, seeded):
        gone = Transcript(session_id="dddd5555-0000-4000-8000-000000000005", cwd=str(seeded.home / "work" / "gone"))
        gone.user("Tidy the release notes").say("Done.")
        gone.write_to_config(seeded.config_dir, "-work-gone", mtime=time.time() - HOUR)
        result = seeded.invoke("handoff", "dddd5555", "--inject")
        assert result.exit_code == 1
        assert "project directory not found" in result.output

    def test_inject_unknown_project_root(self, seeded):
        unknown = Transcript(session_id="eeee6666-0000-4000-8000-000000000006", cwd=None)
        unknown.user("Tidy the release notes").say("Done.")
        unknown.write_to_config(seeded.config_dir, "-nowhere", mtime=time.time() - HOUR)
        result = seeded.invoke("handoff", "eeee6666", "--inject")
        assert result.exit_code == 1
        assert "does not record a project directory" in result.output

    def test_round_trip_with_rules_and_eject(self, seeded, monkeypatch):
        project = seeded.shop
        user_text = "# Shop API\n\nHouse rules live here.\n"
        (project / "CLAUDE.md").write_text(user_text)
        rules_dir = project / ".riva" / "rules"
        rules_dir.mkdir(parents=True)
        (rules_dir / "style.md").write_text("Prefer small functions.\n")
        monkeypatch.chdir(project)

        assert seeded.invoke("handoff", "aaaa1111", "--inject").exit_code == 0
        assert seeded.invoke("workspace", "inject", "--agent", "claude-code").exit_code == 0
        text = (project / "CLAUDE.md").read_text()
        assert text.startswith(user_text.rstrip())
        assert text.count(HANDOFF_MARKER_BEGIN) == 1 and text.count(MARKER_BEGIN) == 1
        assert "Prefer small functions." in text and "Add retry logic" in text

        # A new handoff replaces the old one and leaves the rules block alone ...
        assert seeded.invoke("handoff", "aaaa2222", "--inject").exit_code == 0
        # ... and re-injecting rules leaves the handoff block alone.
        assert seeded.invoke("workspace", "inject", "--agent", "claude-code").exit_code == 0
        text = (project / "CLAUDE.md").read_text()
        assert text.count(HANDOFF_MARKER_BEGIN) == 1 and text.count(HANDOFF_MARKER_END) == 1
        assert text.count(MARKER_BEGIN) == 1 and text.count(MARKER_END) == 1
        assert "Add pagination" in text and "Add retry logic" not in text
        assert "Prefer small functions." in text

        result = seeded.invoke("workspace", "eject")
        assert result.exit_code == 0
        assert "Cleaned" in result.output and "handoff brief" in result.output and "rules" in result.output
        assert (project / "CLAUDE.md").read_text() == user_text

    def test_eject_without_workspace_removes_handoff(self, seeded, monkeypatch):
        project = seeded.shop
        (project / "CLAUDE.md").write_text("# Shop API\n")
        assert seeded.invoke("handoff", "aaaa1111", "--inject").exit_code == 0
        monkeypatch.chdir(project)
        result = seeded.invoke("workspace", "eject")
        assert result.exit_code == 0
        assert "handoff brief" in result.output
        assert (project / "CLAUDE.md").read_text() == "# Shop API\n"

    def test_eject_with_nothing_to_remove(self, env):
        result = env.invoke("workspace", "eject")
        assert result.exit_code == 0
        assert "No .riva/ workspace found" in result.output
