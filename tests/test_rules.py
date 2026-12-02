"""Tests for riva.core.rules."""

from __future__ import annotations

from riva.core.rules import (
    HANDOFF_MARKER_BEGIN,
    HANDOFF_MARKER_END,
    MARKER_BEGIN,
    MARKER_END,
    inject_handoff,
    inject_rules,
    inject_rules_claude_code,
    inject_rules_codex,
    inject_rules_cursor,
    load_rules,
    remove_all_injected,
    remove_injected_rules,
)


def _make_rules(tmp_path):
    """Create a .riva/rules/ dir with sample rules."""
    riva_dir = tmp_path / ".riva"
    rules_dir = riva_dir / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "security.md").write_text("# Security\n\nDo not expose secrets.\n")
    (rules_dir / "coding.md").write_text("# Coding\n\nUse type hints.\n")
    return riva_dir


class TestLoadRules:
    def test_loads_md_files(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        assert len(rules.files) == 2
        assert "security.md" in rules.contents
        assert "coding.md" in rules.contents

    def test_missing_dir(self, tmp_path):
        riva_dir = tmp_path / ".riva"
        riva_dir.mkdir()
        rules = load_rules(riva_dir)
        assert rules.is_empty
        assert rules.files == []

    def test_combined_output(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        combined = rules.combined
        assert "Security" in combined
        assert "Coding" in combined
        assert "---" in combined


class TestInjectRulesClaudeCode:
    def test_creates_new_file(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        result = inject_rules_claude_code(rules, tmp_path)
        assert result == tmp_path / "CLAUDE.md"
        content = result.read_text()
        assert MARKER_BEGIN in content
        assert MARKER_END in content
        assert "Do not expose secrets" in content

    def test_preserves_existing_content(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        (tmp_path / "CLAUDE.md").write_text("# My Project\n\nExisting content.\n")
        inject_rules_claude_code(rules, tmp_path)
        content = (tmp_path / "CLAUDE.md").read_text()
        assert "Existing content" in content
        assert MARKER_BEGIN in content

    def test_idempotent(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        inject_rules_claude_code(rules, tmp_path)
        first = (tmp_path / "CLAUDE.md").read_text()
        inject_rules_claude_code(rules, tmp_path)
        second = (tmp_path / "CLAUDE.md").read_text()
        assert first == second


class TestInjectRulesCursor:
    def test_creates_cursorrules(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        result = inject_rules_cursor(rules, tmp_path)
        assert result == tmp_path / ".cursorrules"
        content = result.read_text()
        assert MARKER_BEGIN in content


class TestInjectRulesCodex:
    def test_creates_agents_md(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        result = inject_rules_codex(rules, tmp_path)
        assert result == tmp_path / "AGENTS.md"
        content = result.read_text()
        assert MARKER_BEGIN in content


class TestInjectRulesDispatch:
    def test_known_agent(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        result = inject_rules(rules, tmp_path, "claude-code")
        assert result is not None
        assert result.name == "CLAUDE.md"

    def test_unknown_agent(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        result = inject_rules(rules, tmp_path, "unknown-agent")
        assert result is None


class TestRemoveInjectedRules:
    def test_removes_from_all_targets(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        inject_rules_claude_code(rules, tmp_path)
        inject_rules_cursor(rules, tmp_path)
        inject_rules_codex(rules, tmp_path)

        modified = remove_injected_rules(tmp_path)
        assert len(modified) == 3

        # Files with only riva content should be removed
        assert not (tmp_path / "CLAUDE.md").exists()
        assert not (tmp_path / ".cursorrules").exists()
        assert not (tmp_path / "AGENTS.md").exists()

    def test_preserves_non_riva_content(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        (tmp_path / "CLAUDE.md").write_text("# My Project\n")
        inject_rules_claude_code(rules, tmp_path)
        remove_injected_rules(tmp_path)

        assert (tmp_path / "CLAUDE.md").is_file()
        content = (tmp_path / "CLAUDE.md").read_text()
        assert "My Project" in content
        assert MARKER_BEGIN not in content

    def test_no_files_to_modify(self, tmp_path):
        modified = remove_injected_rules(tmp_path)
        assert modified == []

    def test_files_without_a_block_are_left_alone(self, tmp_path):
        (tmp_path / "CLAUDE.md").write_text("# My Project\n\n\n")
        (tmp_path / "AGENTS.md").write_text("\n")
        assert remove_injected_rules(tmp_path) == []
        assert (tmp_path / "CLAUDE.md").read_text() == "# My Project\n\n\n"
        assert (tmp_path / "AGENTS.md").read_text() == "\n"

    def test_inject_then_eject_restores_user_file(self, tmp_path):
        riva_dir = _make_rules(tmp_path)
        rules = load_rules(riva_dir)
        original = "# My Project\n\nExisting content.\n"
        (tmp_path / "CLAUDE.md").write_text(original)
        inject_rules_claude_code(rules, tmp_path)
        inject_rules_claude_code(rules, tmp_path)
        remove_injected_rules(tmp_path)
        assert (tmp_path / "CLAUDE.md").read_text() == original


class TestLineEndingsAndEncoding:
    USER = b"# My project\r\n\r\nnotes here\r\n"

    def test_crlf_file_keeps_its_line_endings_through_inject_and_eject(self, tmp_path):
        target = tmp_path / "CLAUDE.md"
        target.write_bytes(self.USER)

        inject_handoff("# Handoff\n\nline two\n", tmp_path)
        injected = target.read_bytes()
        assert injected.startswith(self.USER)
        assert b"\n" not in injected.replace(b"\r\n", b"")  # no bare LF anywhere
        assert HANDOFF_MARKER_BEGIN.encode() + b"\r\n# Handoff\r\n\r\nline two\r\n" in injected

        inject_rules_claude_code(load_rules(_make_rules(tmp_path)), tmp_path)
        inject_handoff("# Second handoff\n", tmp_path)
        both = target.read_bytes()
        assert both.startswith(self.USER)
        assert b"\n" not in both.replace(b"\r\n", b"")
        assert both.count(HANDOFF_MARKER_BEGIN.encode()) == 1 and both.count(MARKER_BEGIN.encode()) == 1
        assert b"# Handoff\r\n" not in both

        remove_all_injected(tmp_path)
        assert target.read_bytes() == self.USER

    def test_lf_file_stays_lf(self, tmp_path):
        target = tmp_path / "CLAUDE.md"
        target.write_bytes(b"# My project\n\nnotes here\n")
        inject_handoff("# Handoff\n", tmp_path)
        assert b"\r" not in target.read_bytes()
        remove_all_injected(tmp_path)
        assert target.read_bytes() == b"# My project\n\nnotes here\n"

    def test_written_as_utf8_whatever_the_locale(self, tmp_path, monkeypatch):
        import locale

        monkeypatch.setattr(locale, "getpreferredencoding", lambda *args: "cp1252")
        target = tmp_path / "CLAUDE.md"
        target.write_bytes("# Café notes\n".encode())
        inject_handoff("start → end · done", tmp_path)
        data = target.read_bytes()
        assert "start → end · done".encode() in data
        assert data.startswith("# Café notes\n".encode())
        inject_rules_claude_code(load_rules(_make_rules(tmp_path)), tmp_path)
        remove_all_injected(tmp_path)
        assert target.read_bytes() == "# Café notes\n".encode()

    def test_new_file_is_utf8(self, tmp_path, monkeypatch):
        import locale

        monkeypatch.setattr(locale, "getpreferredencoding", lambda *args: "cp1252")
        inject_handoff("start → end", tmp_path)
        text = (tmp_path / "CLAUDE.md").read_bytes().decode("utf-8")
        assert text == f"{HANDOFF_MARKER_BEGIN}\nstart → end\n{HANDOFF_MARKER_END}\n"

    def test_file_in_a_legacy_encoding_keeps_its_bytes(self, tmp_path, monkeypatch):
        import locale

        monkeypatch.setattr(locale, "getpreferredencoding", lambda *args: "cp1252")
        legacy = "# Café notes\n".encode("cp1252")  # not valid UTF-8
        target = tmp_path / "CLAUDE.md"
        target.write_bytes(legacy)
        inject_handoff("plain ascii brief", tmp_path)
        assert target.read_bytes().startswith(legacy)
        remove_all_injected(tmp_path)
        assert target.read_bytes() == legacy
