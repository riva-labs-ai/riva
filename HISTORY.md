# Release History

## v0.5.0 (2026-12-02)

Session navigation and handoff for Claude Code. Two new commands answer
"where was I, what's open, and what do I switch to" from the transcripts
Riva already reads. Other agents' transcripts are not covered yet.

### New

- **`riva sessions`.** Lists every Claude Code session grouped by project,
  newest first, with a one-line intent, a status (`live`, `idle`, `done`,
  `stale`), last activity, turn count, files written and open-loop count.
  Filters: `--project`, `--since 2d`, `--status`, `--limit`, `--json`.
  `riva sessions show <ident>` prints the brief for one session; `<ident>`
  matches a session-id prefix, slug or intent substring, and an ambiguous
  match lists the candidates. Intent and status are heuristics derived from
  the transcript; no LLM is involved.
- **`riva handoff`.** Turns a session into a Markdown brief with fixed
  sections: Goal, Decisions, Changed, Read but not changed, Open loops,
  Where it stopped. The brief is deterministic (same transcript, same
  output). `--latest` picks the most recent session that is not done;
  `--out PATH`, `--clipboard` and `--inject` choose where it goes. Every
  brief is also saved under `~/.config/riva/handoffs/`.
- **`riva handoff --inject`.** Writes the brief into the project's
  `CLAUDE.md` inside its own marker block, so the next session starts with
  it. A new handoff replaces the previous one, `riva workspace inject`
  leaves it alone, and `riva workspace eject` removes it along with the
  rules block. The file's line endings and content outside the markers are
  preserved.
- **Session index cache.** A new `sessions_index` table in
  `~/.config/riva/riva.db` stores per-session metadata, counts and open-loop
  lines (never transcript bodies). A session is re-parsed only when its
  transcript changes; `riva sessions reindex` rebuilds from scratch.

### Changed

- **Forensic parser.** `riva.core.forensic` now records unanswered tool
  calls, user interruptions, queued prompts and the `is_error` flag on tool
  results, and tolerates malformed transcript shapes that previously raised.
  Existing fields and turn numbering are kept; a tool result's own
  `is_error` flag now takes precedence over the text heuristic when deciding
  whether a call failed.
- `riva workspace eject` reports and removes the handoff block as well as
  the rules block.

### Known limits

- Decisions are found by cue phrase only, so the section is often empty.
- Files written by subagents or through shell commands are not listed under
  Changed.
- Open-loop detection favours precision; a final failed command keeps a
  session at `idle` rather than `done`.

## v0.4.1 (2026-09-28)

Visual refresh to RIVA brand board v2, plus the uninstallers that landed
after v0.4.0. No CLI, config or API changes.

### New

- **One-line uninstallers.** `curl -fsSL https://rivalabs.ai/uninstall.sh | sh`
  on macOS, Linux and WSL2, and `irm https://rivalabs.ai/uninstall.ps1 | iex`
  on Windows. They undo what the installers did: stop the web dashboard,
  `riva link unlink --all` so the server revokes this machine's API keys,
  `riva hooks uninstall --all`, then remove the package from uv, pipx and
  pip (whichever have it). Local config is kept unless you answer `y` at the
  prompt or set `RIVA_PURGE=1` for unattended runs.

### Changed

- **Web dashboard rebrand.** Board palette (Ledger Navy surfaces, Signal
  Blue actions, Consistency Green for live/healthy) and Space Grotesk
  headings. The sidebar carries the RIVA wordmark (theme-aware, dark and
  light); the favicon and app icon are the i-mark.
- **macOS menu-bar icon.** The i-mark silhouette replaces the shield and
  magnifying glass. It is a template image, so it follows the menu bar's
  light/dark appearance.
- **TUI colours.** Panel borders in Signal Blue, titles in Current Teal.
- **Smaller package.** `logo.png` is now the 512px i-mark app icon (20 KB)
  instead of the 1.5 MB mascot.
- README header uses the wordmark, with a dark-mode variant.
- Every GitHub link (installers' closing `Docs:` line, PyPI project URLs,
  README, CONTRIBUTING, issue-template config) points at
  `riva-labs-ai/riva` after the org rename. The old URLs still redirect.

## v0.4.0 (2026-09-27)

Pairs with Riva Server 0.1.1+ at https://rivalabs.ai (install telemetry,
per-model cost on the Usage page, admin overview).

### New

- **One-line installers.** `curl -fsSL https://rivalabs.ai/install.sh | sh`
  on macOS, Linux and WSL2, and `irm https://rivalabs.ai/install.ps1 | iex`
  on Windows. Both install riva with [uv](https://docs.astral.sh/uv/) into an
  isolated environment, fetching a standalone Python 3.11+ if the machine has
  none; an existing pipx install is upgraded in place instead of duplicated.
  The shell script is POSIX `sh` (dash-safe) and runs everything from `main`
  so a truncated download executes nothing. `INSTALL_FROM_SOURCE=1` keeps the
  editable-install path for contributors; `UV_NO_MODIFY_PATH=1` leaves shell
  rc files alone. `uninstall.sh` knows about uv and pipx installs.
- **Anonymous install count.** After a successful install the scripts ping
  the server once with the OS, install method and riva version — nothing
  else. `RIVA_NO_TELEMETRY=1` skips it. Feeds the public counter on the
  product page and the server's admin overview.
- **Estimated cost in usage rollups.** `riva link sync` and the heartbeat
  daemon now send `cost_usd` per model alongside token counts, computed from
  Anthropic's published list prices (`riva.hub.pricing`), so the server's
  Usage page shows dollars as well as tokens. Unknown or non-Claude models
  cost 0. Cache and batch discounts are not modelled, so treat it as an
  upper bound.

### Changed

- **Readable machine names.** `riva link start` strips the macOS `.local`
  suffix and no longer reports Docker-style hex hostnames (e.g.
  `ac077525cc8f`); those fall back to the first 8 characters of the stable
  client ID. Pairs with the dashboard change that dims raw hex IDs from older
  clients.
- README leads with the one-line installers; `pip install riva` remains
  supported.

## v0.3.20 (2026-09-06)

Pairs with Riva Server 0.1.0 (first hosted release at https://rivalabs.ai).
Focused on making the linked-machine path the default and hardening the link
config.

### New

- **Links to rivalabs.ai by default.** `riva link start` with no URL pairs
  with the hosted service; the web Settings panel is prefilled with it. Set
  `RIVA_DEV=1` to default to a local server (`http://localhost:8600`), or
  `RIVA_SERVER_URL` to point anywhere. The community ping default moved to
  rivalabs.ai as well.
- **Link one machine to several Riva Servers.** `riva link start <url>` adds
  a server rather than replacing the current one — e.g. rivalabs.ai plus a
  company-hosted server. Each link keeps its own API key and sync cursors;
  `riva link sync`, `riva fleet`, the heartbeat daemon and `riva link agents`
  fan out to every linked server, and one server being down never blocks
  the others. `riva link status` lists them all; `riva link unlink <url>`
  removes one and `--all` removes every link. The web Settings panel shows a
  card per server with its own Sync/Unlink and an "Add another server" form.
  `~/.riva/server-link.json` moved to a `{"version": 2, "links": [...]}`
  layout; a pre-0.3.20 single-link file is read as-is and upgraded on the
  next save. `/api/link/status` gains `links`, `default_server_url` and
  `dev_mode`; `/api/link/sync` and `/api/link/unlink` accept `server_url`.

### Changed

- **`riva fleet` uses the linked tenant key.** When the machine is linked
  (`riva link start <url>`) and the target is the linked server (or no
  `--server` is given), pushes authenticate with the pairing-flow API key and
  are filed under the linked tenant. `--org`, `--lat` and `--lon` are ignored
  on that path (a note says so). The legacy client-key registration path is
  used only when an explicit `--server` points at a different, non-linked
  server. Each push reloads the link config so sync cursors persisted by the
  heartbeat daemon are never rolled back.
- **Agent registration carries machine identity.** `riva link start` now
  sends `machine_name` and `machine_id` with each registered agent, so the
  server files it on the same device row the heartbeat writes to — no more
  duplicate "frozen" agent rows next to the live ones.

### Fixed

- A corrupt `~/.riva/server-link.json` (bad JSON, wrong-typed values, bad
  encoding) now reads as *not linked* instead of raising into every caller.
- `riva link start` against a host that isn't a Riva Server (a parked domain,
  an error page) no longer dumps HTML into the terminal, and when the hosted
  default is unreachable it says how to point at your own server. Riva keeps
  working locally without a link.
- `riva link status` reported "Last synced: never" after a successful sync:
  the audit/forensics steps saved a stale copy of the link config over the
  heartbeat's timestamp.
- Removed the `scratch_mock_server.py` development stub.

### Tests

- `tests/test_fleet.py` covers the linked vs legacy `riva fleet` paths.

## v0.3.19 (2026-07-14)

### New: `riva link` — device-authorization pairing with a Riva Server

A browser-based pairing flow that replaces manual tokens: the machine asks the
server to pair, the user signs in and approves a short code, and the tool
finishes linking automatically.

- **`riva link start <server_url>`** — requests pairing, opens the server's
  approve page in the browser, shows the code in the terminal, and polls until
  approved. Credentials (per-tenant API key) are stored in `~/.riva/server-link.json`.
- **`riva link status` / `riva link sync [--watch]` / `riva link unlink`** —
  inspect, force a sync, or disconnect. Unlink **revokes the API key
  server-side** (best-effort) so leaked credential copies stop working.
- Device identity is a stable machine id (the hub `client_id` UUID), not the
  hostname — two machines named "mac" never collide on the server.

### Automatic roll-up sync (every 30s, no manual steps)

Once linked, the client continuously rolls local data up to the server:

- **Agents + lifecycle events** — the server diffs each heartbeat into
  `agent_started` / `agent_stopped` / `agent_detected` events. Agent counts are
  unique types per machine (N processes of one agent count once).
- **Audit log** — the local tamper-evident chain uploads incrementally
  (cursor-tracked, deduped by `event_id`); the server verifies each entry's
  HMAC on arrival.
- **Forensics** — session summaries with real metrics (tokens, actions, files
  read/written, dead ends, efficiency) via on-device deep parse.
- **Usage rollups** — per-agent, per-model token totals.
- **Security findings** — the local `riva audit` scan results (metadata only).
- **Location (opt-in)** — approximate geo-IP coordinates for the server map,
  gated by the same consent flag as the community ping and cached weekly.

### Community ping convergence

- `riva ping` now targets the linked Riva Server when linked (override with
  `endpoint` in hub.toml); payloads carry the client id so a machine that both
  pinged and linked appears once on the public map, as a linked device.

### Web dashboard

- **Server-link bubble** — a pulsing badge on Settings whenever the machine is
  not linked; clicking it opens Settings scrolled to the Riva Server section.
- **All tabs preload** — every tab's data loads on startup and refreshes every
  30s; no more empty tabs on first switch.
- **Usage table** — sorted by total tokens by default, sortable columns with
  correct numeric ordering, and honest `n/a` for clients that don't store
  usage locally (Claude Desktop, Cursor, Copilot, ...) instead of a misleading 0.

### Usage statistics fixes

- New local usage parsers: **Gemini CLI**, **OpenCode**, **Cline**.
- **Claude Code**: support the current `stats-cache.json` schema
  (`modelUsage` / `dailyModelTokens`) — token totals were reading 0.
- **Codex CLI**: current session schema (`payload.info.last_token_usage`,
  `session_meta.id`, `turn_context` model) — sessions/tokens were reading 0.


## v0.3.18 (2026-06-06)

### New: Riva Server connect & report

Riva can now pair a machine with a hosted/self-hosted **Riva Server** and push live metrics to it, so a fleet of devices can be monitored from one place.

- **`riva connect <token>`** — exchanges a one-time registration token (minted on the server's web dashboard) for long-lived device credentials and stores them in `~/.config/riva/hub.toml`. Override the target with `--server <url>` (default: `https://riva-server.sarkar.ai/api/v1`).
- **`riva report`** — pushes a single metrics snapshot (agents + resource stats, mirroring the local `/api/agents` shape) to the connected server. `riva report --watch [--interval N]` keeps pushing on a background daemon thread every *N* seconds (default 30).
- **`riva disconnect`** — forgets the stored server credentials.
- New modules: `riva.hub.connect` (device registration) and `riva.hub.reporter` (snapshot building + push loop); credential storage helpers added to `riva.hub.config` (`get/set/clear_server_credentials`, `is_connected`).

### Web dashboard: embeddable bundle

The static WUI can now be embedded by a parent frame (e.g. Riva Server) and pointed at a remote, authenticated API.

- All `fetch('/api/…')` calls go through a new `window.rivaApiUrl()` helper, so the API base is configurable instead of hard-coded.
- A parent frame can configure the embed via `postMessage({ type: 'riva:configure', apiBase, accessToken })`; an injected access token is automatically attached as a `Bearer` header on `/api` requests.

### Misc

- `.gitignore`: ignore generated `Riva_*.pptx` files.

---

## v0.3.17 (2026-04-22)

### New: Claude Desktop detector

Riva now detects the Claude Desktop app (Electron) alongside the existing Claude Code CLI detector — the two coexist cleanly because matching is case-sensitive (`Claude` vs `claude`).

- **macOS**: recognizes `/Applications/Claude.app` plus the `Claude`, `Claude Helper`, `Claude Helper (Renderer)` / `(GPU)` / `(Plugin)` processes; also matches any Electron child whose `--user-data-dir` points at `~/Library/Application Support/Claude`.
- **Windows / Linux**: matches `Claude.exe` / `Claude` and checks `%APPDATA%\Claude\` / `~/.config/Claude/`.
- **Config surface**: reads `claude_desktop_config.json` (MCP server names + preferences, secrets filtered) and `config.json` (with noisy `dxt:allowlistCache*` keys dropped).
- **Skills surface**: parses `<config_dir>/local-agent-mode-sessions/skills-plugin/*/*/skills/*/SKILL.md` with YAML-frontmatter parsing, deduplicated across orgs/plugins.

### Lazy-load for TUI dashboard

The Skills, Events, and Forensic-summary panes used to re-scan the filesystem and query the database on every 1-second render. Now they're fetched by a daemon thread behind a `_LazyCache`, so re-renders are instant and the first paint shows "Loading…" instead of blocking.

- `src/riva/tui/dashboard.py`: new `_LazyCache` TTL refresher (skills: 15s, events: 5s, forensic: 30s).
- `parse_session()` gained an optional `max_lines` parameter (`src/riva/core/forensic.py`).
- `/api/forensic/trends` now caps per-session parsing at 800 JSONL events so aggregate trends don't load entire multi-MB session files.

### Hardening: `_get_version` resilience (fixes `riva tray` crash)

`importlib.metadata.version("riva")` can silently return `None` on a half-installed dist-info (e.g. files suffixed with macOS's " 2" duplicate-conflict naming). That `None` previously flowed into `subprocess.Popen`, crashing `riva tray` with a confusing `TypeError: expected str, bytes or os.PathLike object, not NoneType`. `_get_version()` now returns `"unknown"` whenever metadata is absent or unreadable.

### Test coverage

- `riva.core.skills`: **71% → 100%** — every branch of `export_skill_to_agent` is now exercised, plus previously-untested exception paths in the load functions.
- Claude Desktop detector: 15 new tests covering process matching, config parsing, skill discovery, and the critical "does not match lowercase `claude` CLI" invariant.
- Test suite: 694 → 710 passing.

### Misc

- `SECURITY.md` email domain: `security@sarkar-ai.com` → `security@sarkar.ai`.

---

## v0.3.16 (2026-04-13)

### Bug fix: Segfault on macOS from multi-threaded SQLite access

- **Fixed segmentation fault** caused by sharing a single `sqlite3.Connection` across the main dashboard thread and the `SessionTailer` background thread introduced in v0.3.15
- `RivaStorage` now uses `threading.local()` for per-thread connections instead of a shared connection with `check_same_thread=False`
- SQLite WAL mode continues to handle concurrent file-level access safely; the fix ensures each thread owns its own connection object, preventing C-level memory corruption in Python's `sqlite3` module

---

## v0.3.15 (2026-04-11)

### Cross-agent Skill Export

Share skills between workspaces and across AI agent frameworks — from the CLI or the web dashboard.

- **New `riva skills send` command** — export a skill to any workspace in any agent's native format:
  ```
  riva skills send frontend-design --to /path/to/project2
  riva skills send frontend-design --to /project2 --agent cursor
  riva skills send commit --from claude-code --to /project2 --agent gemini-cli
  ```
- **`write_skill()` method on 7 agent detectors** — each agent knows how to write skills in its native format:
  - Claude Code → `.claude/commands/<name>.md`
  - Cursor → `.cursor/rules/<name>.mdc`
  - Codex CLI → `AGENTS.md` (append section)
  - Gemini CLI → `GEMINI.md` (append section)
  - Kiro → `.kiro/specs/<name>.md`
  - Cline → `.clinerules` (append section)
  - Windsurf → `.windsurfrules` (append section)
- **Ambiguity handling** — if multiple agents have a skill with the same name, `--from` is required; clear error message lists which agents have it
- **Web dashboard: Export Skill modal** — each skill row has a **Send** button that opens a modal with target workspace path and target agent format dropdown
- **New `POST /api/skills/send` endpoint** — JSON body with `skill_name`, `target_workspace`, optional `source_agent` and `target_agent`

### Bug fix: Skills showing 0 uses

- **Fixed `get_skill_invocations()` workspace mismatch** — global skills (workspace="") now aggregate invocations from all workspaces, so forensic stats correctly appear for skills discovered from `~/.claude/skills/` etc.

---

## v0.3.14 (2026-04-11)

### Event Depth — Real-time Tool-call Visibility

This release adds a new **event stream layer** to Riva, bridging the gap between process-level monitoring (Riva's traditional scope) and tool-call-level observability. Three complementary ingestion paths feed into a single unified `hook_events` store.

#### Phase 1 — Claude Code hook ingestion

- **New `riva hooks` command group** — install, uninstall, and check hook status for Claude Code
  - `riva hooks install` — merges Riva hook entries into `~/.claude/settings.json` without disturbing existing hooks; registers 5 events: `SessionStart`, `PreToolUse`, `PostToolUse`, `SubagentStop`, `Stop`
  - `riva hooks uninstall` — cleanly removes Riva entries only
  - `riva hooks status` — shows which events have Riva hooks installed
- **New `POST /api/events` endpoint** — receives hook payloads from Claude Code (or any agent adapter) and persists them to SQLite; accepts JSON with `agent_name`, `session_id`, `event_type`, `tool_name`, `tool_input`, `tool_output`, `success`, `duration_ms`
- **New `GET /api/events` endpoint** — query hook events with filters: `agent`, `session`, `type_prefix`, `hours`, `limit`
- **New `hook_events` SQLite table** — 11-column schema unified across all three ingestion paths; 7-day retention; 3 indexes (agent+timestamp, session_id, event_type)
- **New Events tab in TUI** — press `3` or `e` in `riva watch` to open the real-time event stream; shows the last 1 hour of tool calls from hooks, JSONL tail, and OTLP in a single scrollable view
- **New hook script** — `src/riva/hooks/claude_code_hook.py` — invoked by Claude Code's hook system; reads stdin, maps to Riva's event schema, POSTs with a 3-second timeout; silent on server-not-found so it never blocks Claude Code

#### Phase 2 — JSONL session file tail-watching

- **New `SessionTailer`** (`src/riva/core/tailer.py`) — background thread that polls active session JSONL files every 5 seconds and streams new entries to storage as they are appended; no external dependencies (pure file position tracking)
- Watches `~/.claude/projects/**/*.jsonl` (Claude Code) and `~/.cursor/projects/**/*.jsonl` (Cursor) out of the box; easily extensible to other agents
- Parses `tool_use` / `tool_result` entries including nested content blocks; extracts tool name, input, output, and ISO timestamp
- Bounded memory: evicts stale file state after 7 days / 5 000 tracked files
- Automatically started and stopped by `ResourceMonitor`; active from both `riva watch` and `riva web start`

#### Phase 4 — OTLP HTTP receiver

- **Three new Flask endpoints** — `POST /otlp/v1/traces`, `/otlp/v1/metrics`, `/otlp/v1/logs`
- Accepts both **protobuf** (`application/x-protobuf`) and **JSON** (`application/json`) OTLP format — any OTel-instrumented agent (LangGraph, CrewAI, AutoGen, custom) can push directly to Riva
- 10 MB payload guard; events stored in the shared `hook_events` table tagged `otlp:trace` / `otlp:metric` / `otlp:log`
- Auth token check extended to cover `/otlp/` prefix (same bearer token as `/api/`)

#### TUI — Events tab

- New tab key `3` / `e` added to the live dashboard alongside Main (`1`) and Skills (`2`)
- `build_hook_events_panel()` component shows: timestamp, agent name, event type, tool name, success, duration
- `riva watch` now initializes `RivaStorage` automatically so the event stream and JSONL tailer are active without running `riva web start`

#### Web Dashboard — Events tab + Forensics linking

- **New Events tab** in the web dashboard sidebar — real-time event stream with filter controls (agent, event type, time range) and 3-second auto-refresh
- **Color-coded event types** — blue for hook events, yellow for JSONL tail, purple for OTLP
- **Session ID deep-link** — clicking a session ID in the Events tab navigates directly to the Forensics tab with full session analysis (summary, patterns, timeline, files, decisions)
- Auto-populates agent filter dropdown from observed events

#### Generic hook adapter system

- **New `AgentHookAdapter` registry** (`src/riva/hooks/adapters.py`) — each agent's hook support described as a config dict; adding a new agent requires no new files or CLI changes
- **Generic hook script** (`src/riva/hooks/hook.py`) — handles all agents via `python -m riva.hooks.hook <agent> <event>`
- **Backward-compatible** — `python -m riva.hooks.claude_code_hook` still works (thin shim)
- **New CLI commands**: `riva hooks list` (show all adapters), positional agent arg (`riva hooks install claude-code`), `--all` flag for batch operations

---

## v0.3.13 (2026-03-24)

### New Agent: Strands

- **New `StrandsDetector`** — detects and monitors [Strands Agents](https://strandsagents.com), AWS's open-source Python agent SDK
- Matches Python processes with `strands` in the command line
- Parses `~/.strands/config.json` when present
- API domain: `bedrock-runtime.amazonaws.com`

## v0.3.12 (2026-03-13)

### Skills — All Agents

- **Skill discovery for all agents** — each agent now implements `parse_skills()` mapping its native concept to riva skills:
  - **Cursor** — Project Rules (`~/.cursor/rules/*.mdc`, `.cursor/rules/*.mdc`), tagged `rule`
  - **Continue.dev** — Slash Commands from `slashCommands[]` in `~/.continue/config.json`, tagged `command`
  - **Windsurf** — Global memories (`~/.codeium/windsurf/memories/*.md`) and project `.windsurfrules`, tagged `memory`/`rule`
  - **Codex CLI** — `~/.codex/instructions.md` and project `AGENTS.md`, tagged `instruction`
  - **Gemini CLI** — `~/.gemini/GEMINI.md` and project `GEMINI.md`, tagged `instruction`
  - **Cline** — `~/.clinerules` and project `.clinerules`, tagged `rule`
- **Claude Code `skills/` directory** — now also scans `.claude/skills/*/SKILL.md` (installed skills with YAML frontmatter) in addition to `.claude/commands/*.md`; reads `name` and `description` from frontmatter
- **Forensic `Skill` tool detection** — `parse_session()` now recognises `Skill` tool_use blocks in assistant turns and sets `skill_id` from `tool_input["skill"]`, so skill invocations appear in `riva skills scan` results

### CLI

- **Renamed `--mcp-help` → `--skill-help`** — more accurate name; same output (structured Markdown for AI agent consumption)
- **Removed group-level auto-ping** — background hub ping now fires only in `riva watch`, `riva scan`, and `riva ping`; not on `stats`, `forensics`, `skills`, `audit`, and other read-only commands

### Bug Fixes

- Fixed tray binary not recompiling after `pip install riva` upgrade — version sidecar file (`~/.cache/riva/tray-mac.version`) now forces recompile on any version change
- Fixed `__init__.py` version not matching `pyproject.toml` (was stuck at old version)

## v0.3.11 (2026-03-13)

### Skills System

- **New `riva skills` command group** — define, track, and share reusable agent workflows (slash commands, tool sequences)
  - `riva skills list` — table of all skills with forensic stats (uses, success rate, backtrack rate, avg tokens)
  - `riva skills scan [--all-sessions]` — parse session JSONL logs and record skill invocations to SQLite
  - `riva skills stats SKILL_ID` — detailed per-skill breakdown
  - `riva skills add NAME` — create a skill in the global registry
  - `riva skills share SKILL_ID [--to AGENT]` — mark a skill as shared across agents
  - `riva skills export FILE / riva skills import FILE` — TOML round-trip

- **TOML-based skill definitions** — `~/.riva/skills.toml` (global) and `.riva/skills.toml` (workspace)
- **Forensic linkage** — slash-command patterns (e.g. `/commit`) in session JSONL are automatically detected and linked to skill invocations; success rate, backtrack rate, and token cost are computed per skill
- **Agent skill discovery** — `parse_skills()` on each detector: Claude Code reads `~/.claude/commands/*.md`; Kiro reads `~/.kiro/hooks/` and `~/.kiro/specs/`

### Kiro Agent Support

- **New `KiroDetector`** — detects and monitors [Kiro](https://kiro.aws), AWS's AI-powered IDE
- Matches Electron-based process via binary name, exe path, and cmdline
- Parses `~/.kiro/settings.json`, `auth.json`, `mcp.json`, hooks count, and steering file count
- Discovers skills from `~/.kiro/hooks/*.md` (tagged `hook`) and `~/.kiro/specs/*.md` (tagged `spec`)

### TUI — Skills Tab

- **Tab switching in `riva watch`** — press `1`/`m` for Main, `2`/`s` for Skills
- **Skills tab** shows full skills table with forensic stats per skill; hint bar with common skill commands
- Non-blocking keypress reader via `termios`/`tty`/`select` in a background daemon thread

### Web Dashboard — Skills Tab

- **New Skills tab** in the web sidebar (star icon)
- Skills table with columns: Skill, Agent, Invocation, Uses, Success%, Backtracks, Avg Tokens, Last Used
- Success% color-coded: green ≥80%, yellow 50–80%, red <50%; shared badge; tag chips
- New `/api/skills` endpoint (30s cache) — returns all skills with forensic stats attached

### Forensics — Non-Interactive Session Fix

- **Fixed missing turns in non-interactive sessions** — `claude -p "…"`, headless scripts, and MCP tool calls store user messages as structured content blocks (`[{"type": "text", "text": "..."}]`) rather than plain strings; the parser now handles both formats so all turns, actions, and token counts appear correctly in forensics

### CLI

- **`riva --skill-help`** — prints structured Markdown describing all riva commands, options, and usage patterns so any AI agent can understand how to use riva as a tool (suitable for MCP tool descriptions or skills.md)
- **`riva --no-ping`** — skip the automatic hub ping for a single invocation
- **Auto-ping on every command** — background hub ping now fires on all `riva` subcommands (not just `scan`/`watch`); uses a daemon thread so it never delays the command; only fires if consent was previously given

## v0.3.10 (2026-03-08)

### Web Dashboard

- **Riva logo in favicon and sidebar** — replaced placeholder gradient "R" with the Riva logo mark in the browser tab and sidebar header
- **Grafana dashboard title** updated to "RIVA — AI Agent Command Center"

### CI Fixes

- Fixed ruff F401 unused `import time` in `tests/test_boundary.py` and `src/riva/tui/dashboard.py`

## v0.3.9 (2026-03-08)

### Riva Hub — Community Telemetry

- **`riva ping`** — new CLI command that auto-detects running agents, resolves city/country/lat/lon via ip-api.com, and POSTs to the Riva Hub (`sarkar.ai/api/v1/ping`); prints confirmation with agent, city, and OS
- **Opt-in consent** — one-time prompt on `riva scan` and `riva watch`; stored in `~/.config/riva/hub.toml`
- **Auto-ping** — fires silently in a background daemon thread on every scan/watch session after consent
- **Agent slug mapping** — all 13 supported agents mapped to canonical hub slugs (claude-code, opencode, openclaw, codex-cli, gemini-cli, cursor, cline, windsurf, continue-dev, github-copilot, langgraph, crewai, autogen)
- **Geo via ip-api.com** — city, country, lat, lon resolved client-side; no PII, no raw IP stored

## v0.3.8 (2026-03-07)

### Bug Fix

- **Fixed invisible tray icon** — the v0.3.7 PNG was rendered with near-zero alpha values (7–185) on solid pixels due to cairosvg anti-aliasing, making the icon invisible in the macOS menu bar. Re-rendered at 2× resolution with alpha threshold (>30 → 255, else → 0) so the shield icon now displays correctly in both light and dark menu bars.

## v0.3.7 (2026-03-07)

### Branding & Tray Icon

- **New logo** — vector SVG logo (shield + curious kid with magnifying glass) with transparent background; exports in SVG, PNG, JPEG, and ICO formats
- **macOS tray icon** — replaced placeholder `"RI"` text with a proper monochrome template icon (shield silhouette with magnifying glass cut-out); auto-inverts for dark/light menu bar via `isTemplate = true`
- **README logo** — project logo now displayed at the top of the README

## v0.3.6 (2026-02-22)

### OTel as Core Dependency

- **Moved OpenTelemetry from optional extra to core dependency** — `pip install riva` now includes `opentelemetry-api`, `opentelemetry-sdk`, and `opentelemetry-exporter-otlp-proto-http` out of the box
- No longer need `pip install riva[otel]` — OTel support works immediately after install
- Removed the `[otel]` optional-dependencies group from `pyproject.toml`

## v0.3.5 (2026-02-22)

### OTel Metrics Fix — Cumulative Temporality for Prometheus

- **Fixed counter metrics not appearing in Prometheus/Grafana** — the OTel Python SDK defaults to delta temporality for counters via OTLP, but Prometheus requires cumulative temporality; configured `OTLPMetricExporter` with explicit `preferred_temporality` for all instrument types
- **Fixed one-shot scan metric export** — `riva scan --otel` now waits for one periodic collection cycle before shutdown, ensuring observable gauge callbacks fire and counter data is flushed
- **All 4 counter metrics now export correctly**: `riva.scan.total`, `riva.agent.detected_total`, `riva.agent.stopped_total`, `riva.audit.finding_total`
- **All 8 observable gauges confirmed working**: CPU %, memory, uptime, connections, child count, tree CPU, tree memory, running count

### Grafana Dashboard

- **Bundled Grafana dashboard** (`grafana-dashboard.json`) — 12-panel monitoring dashboard for the `grafana/otel-lgtm` stack:
  - **Stat panels**: Running Agents, Total Scans, Agents Detected, Child Processes
  - **Time series**: Agent CPU %, Memory, Uptime, Network Connections, Process Tree CPU/Memory
  - **Logs panel**: Agent lifecycle events via Loki (detected/stopped with PIDs and timestamps)
  - **Traces table**: Forensic session traces via Tempo with session names and durations
- Import via Grafana UI or `curl -X POST http://localhost:3000/api/dashboards/db -d @grafana-dashboard.json`

### OTel Documentation

- Comprehensive OTel setup guide in README covering all three signals (metrics, logs, traces)
- Quick-start with `grafana/otel-lgtm` all-in-one container
- Configuration reference for `[otel]` section in `.riva/config.toml`
- Metric name mapping table (OTel → Prometheus naming convention)
- Environment variable overrides (`OTEL_EXPORTER_OTLP_ENDPOINT`, `RIVA_OTEL_ENABLED`, etc.)

## v0.3.4 (2026-02-17)

### Left Sidebar Navigation

- **Replaced horizontal tab nav** with a retractable left sidebar — vertical navigation with SVG icons for all 6 tabs (Overview, Network, Security, Usage, Config, Forensics)
- **Collapsible sidebar** — toggle between expanded (220px) and collapsed (56px icon-only) modes; state persisted to `localStorage`
- **Logo and branding** in sidebar header with gradient icon
- **Settings / profile section** at sidebar bottom — opens a slide-in settings panel

### Theme System

- **Three theme modes**: Dark (default), Light, and System (follows OS `prefers-color-scheme`)
- **Full light theme** — complete CSS variable overrides for all backgrounds, text colors, borders, shadows, and accent colors
- Theme selection via settings panel with visual picker buttons; persisted to `localStorage`
- `data-theme` attribute on `<html>` drives all theming via CSS custom properties

### Mobile Responsive

- Sidebar becomes a fixed overlay on screens below 900px with backdrop dismiss
- Nav item clicks auto-close the mobile sidebar

### Other

- Synced `__version__` in `__init__.py` with `pyproject.toml` (was stuck at 0.1.0)
- No server-side changes — all 42 `test_web.py` tests pass

## v0.3.3 (2026-02-17)

### Continuous Boundary Monitoring

- New **boundary policy engine** (`core/boundary.py`) — define allowed/denied boundaries for file access, network connections, process trees, and privilege
- **Configurable via `[boundary]` section** in `.riva/config.toml`:
  - `allowed_paths` / `denied_paths` — glob patterns for file access boundaries
  - `allowed_domains` / `denied_domains` — network connection boundaries
  - `max_child_processes` — per-agent child process limit
  - `denied_process_names` — block specific child processes (e.g. `nc`, `curl`)
  - `deny_root` — flag agents running as UID 0
  - `deny_unsandboxed` — flag agents running without container/sandbox
- **Evaluated every poll cycle** (default 2s) — violations are detected in near-real-time
- **`BOUNDARY_VIOLATION` hook event** — fire custom scripts on policy violations
- Violations logged to audit log and SQLite storage

### Tamper-Evident Compliance Audit Log

- New **append-only JSONL audit log** (`core/audit_log.py`) at `~/.config/riva/audit.jsonl`
- **HMAC-SHA256 hash chain** — each entry includes the hash of the previous entry, making unauthorized modifications detectable
- **Automatic lifecycle recording** — agent detected/stopped events are logged with timestamps and PIDs
- **Boundary violations** automatically recorded with agent name, violation type, and severity
- **`riva audit log`** — view recent audit log entries with filtering by event type and time range
- **`riva audit verify`** — verify integrity of the HMAC chain (detects tampering or corruption)
- **`riva audit export`** — export audit log for compliance:
  - `--format jsonl` — structured JSONL (default)
  - `--format cef` — Common Event Format for SIEM integration (Splunk, QRadar, ArcSight)
  - `--hours` — time range filter
  - `--output` — custom output path
- Chain resumes correctly across process restarts

### CLI

- **`riva audit` is now a command group** with `run`, `log`, `verify`, `export` subcommands
- `riva audit` (bare) still runs the security audit (backward compatible)
- 22 new boundary tests covering file, network, process, and privilege policies
- 17 new audit log tests covering append, HMAC chain, tamper detection, persistence, JSONL/CEF export

## v0.3.2 (2026-02-16)

### System Tray Daemon

- **`riva tray` is now a command group** with `start`, `stop`, `status`, and `logs` subcommands — same pattern as `riva web`
- **Background daemon mode** — `riva tray start` (default) forks the tray into a background process with PID tracking and log file at `~/.config/riva/tray.log`
- **Foreground mode** — `riva tray start -f` runs the tray in the foreground (previous default behavior)
- **`riva tray stop`** — sends SIGTERM with 5-second graceful shutdown, falls back to SIGKILL
- **`riva tray status`** — shows running state and PID
- **`riva tray logs`** — view tray logs with `--follow` (`-f`) and `--lines` (`-n`) options
- New modules: `src/riva/tray/daemon.py` (PID file management, start/stop/status), `src/riva/tray/run.py` (daemon subprocess entry point)
- 6 new tests covering daemon start, duplicate detection, stop/SIGTERM, status reporting, and edge cases

## v0.3.1 (2026-02-15)

### OpenTelemetry Exporter

- New **`riva otel`** command group for OpenTelemetry integration — push Riva's observability data to any OTel-compatible backend (Datadog, Grafana, Jaeger, etc.)
- **Optional dependency** — `pip install riva[otel]` installs `opentelemetry-api`, `opentelemetry-sdk`, and `opentelemetry-exporter-otlp-proto-http`; Riva works fully without it
- **Three signal types**:
  - **Metrics**: Observable gauges for per-agent CPU/memory/connections/uptime/child processes, counters for lifecycle events and audit findings
  - **Logs**: Audit findings and lifecycle events (agent detected/stopped) as OTel log records with severity mapping
  - **Traces**: Forensic sessions exported as span trees — session root span with turn children and action grandchildren
- **`riva otel status`** — shows SDK availability, current config, and endpoint
- **`riva otel export-sessions`** — one-shot export of forensic sessions as OTel traces
- **`riva scan --otel`** — enables OTel export for a single scan
- **Configuration** via `[otel]` section in `.riva/config.toml`, environment variables (`OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_SERVICE_NAME`, `RIVA_OTEL_ENABLED`), or CLI flags
- **Graceful degradation** — all OTel code is import-guarded; no errors when SDK is not installed
- **Monitor integration** — `ResourceMonitor` pushes metrics on each poll and emits lifecycle events to the OTel exporter
- New subpackage: `src/riva/otel/` with `config.py`, `metrics.py`, `logs.py`, `traces.py`, `exporter.py`
- 29 new tests covering config loading, all three exporters, graceful degradation, and workspace integration
- Workspace `riva init` template now includes a commented-out `[otel]` section

### CI

- Fixed all ruff lint/format and mypy type-check issues across the codebase

## v0.3.0 (2026-02-08)

### Session Forensics

- New **`riva forensic`** command group for deep-dive analysis of AI agent session transcripts (JSONL)
- **Session discovery** — `riva forensic sessions` lists recent sessions across all projects with slug, project, age, and file size
- **Session summary** — `riva forensic summary <slug>` shows model, duration, turns, actions, tokens, files, dead-ends, and efficiency
- **Timeline** — `riva forensic timeline <slug>` renders a chronological event-by-event trace with tool names, durations, and failure markers
- **Pattern detection** — `riva forensic patterns <slug>` identifies dead ends, search thrashing, retry loops, and write-without-read anti-patterns
- **Decision analysis** — `riva forensic decisions <slug>` extracts key decision points from thinking blocks with reasoning previews
- **File report** — `riva forensic files <slug>` lists all files modified vs read-only during a session
- **Cross-session trends** — `riva forensic trends` computes aggregate metrics (efficiency, dead-end rate, top tools) across recent sessions
- All subcommands support `--json` output
- New core module: `riva.core.forensic` — `ForensicSession`, `Turn`, `Action`, `SessionPattern` data models with full parsing pipeline

### Web Dashboard — Forensics Tab

- New **Forensics** tab in the web dashboard (6th tab alongside Overview, Network, Security, Usage, Config)
- **Trends overview** — stat cards showing total sessions, turns, tokens, average efficiency, and dead-end rate with top tools bar chart
- **Sessions table** — sortable list of all discovered sessions with slug, project, last modified time, and file size; clickable rows for drill-in
- **Session detail view** — full drill-in with:
  - Summary card (model, duration, turns, actions, tokens, efficiency bar)
  - Patterns section grouped by type with severity coloring
  - Scrollable timeline with timestamps, tool names, durations, and color-coded failure/dead-end markers
  - Files section (modified vs read-only lists)
  - Decisions accordion with thinking previews and backtrack indicators
- Back button navigation from detail view to session list
- 3 new API endpoints:
  - `GET /api/forensic/sessions` — list sessions (cached 30s)
  - `GET /api/forensic/session/<id>` — full parsed session detail
  - `GET /api/forensic/trends` — cross-session aggregate trends (cached 30s)

### TUI Dashboard — Forensic Summary Panel

- New **Forensic Sessions** panel in the live TUI dashboard (`riva watch`)
- Shows 5 most recent sessions with slug, project, and relative time ago
- Uses lightweight session discovery (file listing only) — no JSONL parsing in the live refresh loop

## v0.2.3 (2026-02-06)

### Sandbox / Container Detection

- New **sandbox detection** module (`riva.core.sandbox`) — detect whether AI agents are running inside a container, sandbox, or directly on the host
- **4-layer detection**: Linux cgroup analysis, parent process chain walking, filesystem markers (`/.dockerenv`, `/run/.containerenv`), and environment variable checks
- Supported container runtimes: **Docker**, **Podman**, **containerd**, **LXC**, **CRI-O**, **runc**
- Supported sandbox tools: **firejail**, **bubblewrap**, **nsjail**, **sandbox-exec**, **flatpak**
- Kubernetes detection via `KUBERNETES_SERVICE_HOST` environment variable
- Container ID extraction from cgroup data (Docker and Podman)

### System Tray (macOS)

- New **`riva tray`** command — launches a native macOS menu bar app ("RI" icon)
- Native Swift binary compiled on first run and cached at `~/.cache/riva/tray-mac`
- Menu actions: **Open TUI Dashboard**, **Open Web Dashboard**, **Start/Stop Web Server**, **Quick Scan**, **Security Audit**, **Quit**
- Live web server status indicator with 5-second polling
- Parent process watchdog — tray auto-exits when the parent Python process dies (no orphaned tray icons)
- IPC via stdout between Swift and Python (same architecture as [deskmate](https://github.com/sarkar-ai-taken/sarkar-local-agent))
- Requires Xcode Command Line Tools (`xcode-select --install`)

### Dashboard

- New **Sandbox** column in the agent overview table — shows "Host" (red) for unsandboxed agents, container runtime name (green) for containerized agents, or sandbox tool name (yellow)
- Agent detail cards now display sandbox status with runtime and container ID

### Tests

- 26 new sandbox detection tests covering all detection paths, cgroup parsing, parent chain detection, environment checks, and edge cases
- 24 new system tray tests covering compilation, action handling, lifecycle, and error paths

## v0.2.2 (2026-02-04)

- Bump version to 0.2.2 and add dashboard screenshots

## v0.2.1 (2026-02-02)

- Fix repository URLs to point to correct GitHub organization (`sarkar-ai-taken/riva`)

## v0.2.0 (2026-02-02)

Major release: hardened security audits, expanded agent support, CPU monitoring fix, child process tracking, and timeline replay.

### New Agent Support

- **OpenCode** — detect and monitor the [OpenCode](https://opencode.ai/) terminal AI agent (`~/.config/opencode/`)
- **Cursor** — Cursor IDE agent monitoring
- **GitHub Copilot** — VS Code extension detection
- **Windsurf** — Codeium Windsurf IDE monitoring
- **Continue.dev** — Continue AI assistant detection
- **Cline** — Claude Dev VS Code extension detection
- Total supported agents: **13** (up from 4 in v0.1.0)

### Hardened Security Audits

- **15+ automated checks** across 6 categories (credentials, permissions, processes, supply chain, network, dashboard)
- **Expanded MCP config scanning** — 7 well-known paths plus dynamic per-agent discovery of `mcp.json`/`mcp_config.json`
- **MCP stdio command safety** — flag shell commands (`bash -c`, `sh -c`), temp-dir references in MCP server configs
- **14 token patterns** — added `sk-ant-` (Anthropic), `AIza` (Google), `AKIA` (AWS), `eyJ` (JWT), `hf_` (HuggingFace), `gsk_` (Groq), `r8_` (Replicate), `aws_secret`
- **Agent-specific config scanning** — `OAI_CONFIG_LIST` (AutoGen), `config.toml` (Codex CLI), `config.ts` (Continue.dev), `langgraph.json` (LangGraph), `opencode.json` (OpenCode)
- **VS Code extension scanning** — audit Cline, GitHub Copilot, and Continue extension directories for tokens and permissions
- **Windsurf App Support** — scan `~/Library/Application Support/Windsurf/User/settings.json`
- **New check: Running as root** — flag agents running with UID 0 (critical severity)
- **New check: Binary permissions** — flag group/world-writable agent binaries
- **New check: Suspicious launcher** — flag unknown launch types and script-interpreter parents
- **New check: Config file permissions** — per-file permission hardening beyond directory-level checks

### Bug Fixes

- **Fix CPU always showing 0.0** — persist `psutil.Process` objects across poll cycles so `cpu_percent(interval=None)` has a prior baseline; affects `ProcessScanner`, `ProcessTreeCollector`, and child process monitoring

### Child Process Tracking

- New `ProcessTreeCollector` for collecting child process trees per agent
- Orphan process detection — flag child processes whose parent agent has died
- Child process persistence to SQLite storage
- Orphan resolution tracking

### Timeline Replay

- `riva replay` command for historical timeline playback
- Snapshot persistence with CPU, memory, connection count, and child process data
- Timeline summary bucketing for the web dashboard
- New `/api/agents/history` endpoint with timeline data

### Web Dashboard

- Timeline visualization in the Security tab
- Audit results display in the web UI
- Improved resource history charts

### Other

- Updated README with full security audit documentation and external evidence links (OWASP, MITRE ATT&CK, GitHub secret scanning, Invariant Labs MCP research)

## v0.1.2 (2026-02-02)

- Fix static files missing from package build

## v0.1.1 (2026-02-02)

- Fix tool name reference

## v0.1.0 (2026-02-02)

Initial release.

- Agent discovery and monitoring for Claude Code, Codex CLI, Gemini CLI, and OpenClaw
- Live TUI dashboard with real-time resource tracking (CPU, memory, uptime)
- One-shot `riva scan` with JSON output
- Token usage and tool execution statistics via `riva stats`
- Agent configuration inspection via `riva config`
- Environment variable scanning for exposed API keys
- Flask web dashboard with REST API and background daemon mode
- Security audit command (`riva audit`) with JSON output
- Web dashboard security headers (CSP, X-Frame-Options, etc.)
- Optional bearer token authentication for web API (`--auth-token`)
- Host binding warnings for non-localhost addresses
- CI pipeline with matrix testing (Python 3.11/3.12/3.13, macOS/Linux)
