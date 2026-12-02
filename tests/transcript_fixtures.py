"""Synthetic Claude Code transcript builder shared by the session/handoff tests.

Everything here is made up for the tests; no real transcript text is used.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_UNSET: Any = object()


class Transcript:
    """Build a JSONL transcript event by event, with a deterministic clock."""

    def __init__(self, session_id: str = "aaaaaaaa-1111-4222-8333-444444444444", cwd: str | None = "/work/demo"):
        self.session_id = session_id
        self.cwd = cwd
        self.events: list[dict] = []
        self._tick = 0
        self._tool_n = 0

    # -- low level ---------------------------------------------------------

    def _stamp(self) -> str:
        self._tick += 1
        minutes, seconds = divmod(self._tick, 60)
        return f"2026-03-01T10:{minutes:02d}:{seconds:02d}Z"

    def _base(self, event_type: str) -> dict:
        event: dict = {"type": event_type, "sessionId": self.session_id, "timestamp": self._stamp()}
        if self.cwd:
            event["cwd"] = self.cwd
        return event

    def raw(self, event: dict) -> Transcript:
        """Append an event exactly as given."""
        self.events.append(event)
        return self

    # -- user side ---------------------------------------------------------

    def user(self, text: str, **extra: Any) -> Transcript:
        """A prompt recorded as a plain string."""
        event = self._base("user")
        event["message"] = {"role": "user", "content": text}
        event.update(extra)
        self.events.append(event)
        return self

    def user_blocks(self, text: str, **extra: Any) -> Transcript:
        """A prompt recorded as a list of text blocks."""
        event = self._base("user")
        event["message"] = {"role": "user", "content": [{"type": "text", "text": text}]}
        event.update(extra)
        self.events.append(event)
        return self

    def interrupt(self, text: str = "[Request interrupted by user]") -> Transcript:
        return self.user_blocks(text, interruptedMessageId="msg_synthetic", rowSource="harness")

    def queued_prompt(self, text: str, mode: str = "prompt") -> Transcript:
        """A prompt typed while the agent was busy (recorded only as an attachment)."""
        event = self._base("attachment")
        event["attachment"] = {"type": "queued_command", "commandMode": mode, "prompt": text}
        if mode == "prompt":
            event["attachment"]["origin"] = {"kind": "human"}
        self.events.append(event)
        return self

    # -- assistant side ----------------------------------------------------

    def _assistant(self, block: dict, **extra: Any) -> None:
        event = self._base("assistant")
        event["message"] = {
            "role": "assistant",
            "model": extra.pop("model", "synthetic-model-1"),
            "content": [block],
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
        event.update(extra)
        self.events.append(event)

    def say(self, text: str, **extra: Any) -> Transcript:
        self._assistant({"type": "text", "text": text}, **extra)
        return self

    def think(self, text: str) -> Transcript:
        self._assistant({"type": "thinking", "thinking": text})
        return self

    def api_error(self, text: str = "Not logged in") -> Transcript:
        return self.say(text, isApiErrorMessage=True, error="authentication_failed", model="<synthetic>")

    def tool_use(self, name: str, tool_input: dict) -> str:
        """Record a tool call and return its id (no result yet)."""
        self._tool_n += 1
        tool_id = f"toolu_{self._tool_n:04d}"
        self._assistant({"type": "tool_use", "id": tool_id, "name": name, "input": tool_input})
        return tool_id

    def tool_result(
        self,
        tool_id: str,
        content: Any = "ok",
        *,
        is_error: bool | None = None,
        tool_use_result: Any = _UNSET,
        **extra: Any,
    ) -> Transcript:
        block: dict = {"type": "tool_result", "tool_use_id": tool_id, "content": content}
        if is_error is not None:
            block["is_error"] = is_error
        event = self._base("user")
        event["message"] = {"role": "user", "content": [block]}
        if tool_use_result is not _UNSET:
            event["toolUseResult"] = tool_use_result
        event.update(extra)
        self.events.append(event)
        return self

    def tool(
        self,
        name: str,
        tool_input: dict,
        result: Any = "ok",
        *,
        is_error: bool | None = None,
        tool_use_result: Any = _UNSET,
        **extra: Any,
    ) -> Transcript:
        """A tool call together with its result."""
        tool_id = self.tool_use(name, tool_input)
        return self.tool_result(tool_id, result, is_error=is_error, tool_use_result=tool_use_result, **extra)

    # Shorthands for the common tools ---------------------------------------

    def bash(self, command: str, result: str = "ok", *, failed: bool = False, description: str = "") -> Transcript:
        tool_input = {"command": command}
        if description:
            tool_input["description"] = description
        if failed:
            body = result if result != "ok" else "Exit code 2\nboom"
            return self.tool("Bash", tool_input, body, is_error=True, tool_use_result=f"Error: {body}")
        return self.tool("Bash", tool_input, result, is_error=False, tool_use_result={"stdout": result})

    def read(self, path: str, result: str = "contents") -> Transcript:
        return self.tool("Read", {"file_path": path}, result, tool_use_result={"type": "text"})

    def write_file(self, path: str, content: str = "data\n") -> Transcript:
        return self.tool(
            "Write", {"file_path": path, "content": content}, "written", tool_use_result={"type": "create"}
        )

    def edit(self, path: str, old: str = "a", new: str = "b", *, failed: bool = False) -> Transcript:
        tool_input = {"file_path": path, "old_string": old, "new_string": new}
        if failed:
            message = "String to replace not found in file."
            return self.tool("Edit", tool_input, message, is_error=True, tool_use_result=f"Error: {message}")
        return self.tool("Edit", tool_input, "edited", tool_use_result={"filePath": path})

    def ending_at(self, epoch: float) -> Transcript:
        """Re-stamp every event, one second apart, so the last one falls at *epoch*."""
        stamped = [event for event in self.events if "timestamp" in event]
        for offset, event in enumerate(reversed(stamped)):
            moment = datetime.fromtimestamp(epoch - offset, tz=timezone.utc)
            event["timestamp"] = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
        return self

    # -- output ------------------------------------------------------------

    def text(self) -> str:
        return "\n".join(json.dumps(event) for event in self.events) + "\n"

    def write(self, path: Path, mtime: float | None = None) -> Path:
        """Write the transcript; optionally pin its modification time."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.text())
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def write_to_config(
        self,
        config_dir: Path,
        project_dir: str = "-work-demo",
        mtime: float | None = None,
    ) -> Path:
        """Write the transcript where Claude Code would: ``<config>/projects/<dir>/<id>.jsonl``."""
        return self.write(config_dir / "projects" / project_dir / f"{self.session_id}.jsonl", mtime)


def simple_session(
    prompt: str = "Add retry logic to the upload client",
    reply: str = "Retries are in place and the tests pass.",
    **kwargs: Any,
) -> Transcript:
    """A one-turn session that ends cleanly."""
    return Transcript(**kwargs).user(prompt).say(reply)
