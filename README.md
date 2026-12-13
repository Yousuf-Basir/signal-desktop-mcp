# Signal Desktop MCP

**Ubuntu VPS:** Use the same read-only MCP tools against a local archive. See [Windows-to-Ubuntu chat transfer and optional capture](docs/ubuntu-archive.md).

Signal Desktop MCP lets an AI agent read your own Signal Desktop conversations on Windows, so
you can ask it to summarize a group, find what someone asked you, or draft a reply with
the real thread as context.

It is a plain stdio **MCP server**, so it works with any MCP-capable agent. Codex and
Claude Code additionally get a one-command plugin install.

It includes:

- MCP tools for listing conversations, fetching messages, and searching across chats
- an agent-neutral skill telling the agent when and how to use those tools
- read-only Signal Desktop database access through a copied SQLCipher database
- JSON message export and human-readable transcript rendering
- a standalone CLI app, for use without an agent

Everything is local. Signal Desktop MCP never contacts Signal's servers and never writes to
Signal's database.

## Quick Start

Install dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Run the CLI:

```powershell
.\.venv\Scripts\python.exe .\main.py
```

Render the current exported messages as a transcript:

```powershell
.\.venv\Scripts\python.exe .\message_transcript.py
```

## How the repo is arranged for different agents

Everything that does real work is agent-neutral and lives in one place. Only the
manifests that a specific host insists on are agent-specific.

| Path | Used by | What it is |
|---|---|---|
| `plugins/signal-desktop-mcp/mcp/` | **all agents** | MCP server + bootstrap (the entry point) |
| `plugins/signal-desktop-mcp/runtime/` | **all agents** | Signal DB access, export, transcript rendering |
| `plugins/signal-desktop-mcp/skills/signal/SKILL.md` | **all agents** | How to use the tools. Agent-neutral prose |
| `plugins/signal-desktop-mcp/requirements.txt` | **all agents** | Python dependencies |
| `AGENTS.md` | **all agents** | Repo-level instructions, the cross-agent convention |
| `.agents/plugins/marketplace.json`, `plugins/signal-desktop-mcp/.codex-plugin/`, `plugins/signal-desktop-mcp/.mcp.json` | Codex | Codex plugin format |
| `.claude-plugin/marketplace.json`, `plugins/signal-desktop-mcp/.claude-plugin/` | Claude Code | Claude plugin format |

If you are adding support for another host, add only a manifest. Do not fork the
server, runtime, or skill — every agent should keep sharing those.

## Any MCP Client

Codex and Claude Code have plugin formats, but Signal Desktop MCP is a plain stdio MCP server,
so any MCP-capable agent (opencode, Antigravity, Cursor, Zed, a custom client) can run
it directly. Point the client at `mcp/bootstrap.py` with an absolute path:

```json
{
  "mcpServers": {
    "signal-desktop-mcp": {
      "command": "python",
      "args": ["C:/path/to/signal-desktop-mcp/plugins/signal-desktop-mcp/mcp/bootstrap.py"]
    }
  }
}
```

The bootstrap creates a plugin-local `.venv` and installs requirements on first run, so
there is no separate install step. It needs `python` on PATH and internet access once.

If your client cannot run a bootstrap step, point it at the already-created venv and
skip the bootstrap entirely:

```json
{
  "mcpServers": {
    "signal-desktop-mcp": {
      "command": "C:/path/to/signal-desktop-mcp/plugins/signal-desktop-mcp/.venv/Scripts/python.exe",
      "args": ["C:/path/to/signal-desktop-mcp/plugins/signal-desktop-mcp/mcp/server.py"]
    }
  }
}
```

For hosts with no skill/plugin concept, give the agent
`plugins/signal-desktop-mcp/skills/signal/SKILL.md` as context — it is written for any agent,
not one vendor.

## Codex Plugin

The plugin lives at:

```text
plugins/signal-desktop-mcp
```

The repo-local marketplace file lives at:

```text
.agents/plugins/marketplace.json
```

See [plugins/signal-desktop-mcp/README.md](plugins/signal-desktop-mcp/README.md) for Codex plugin usage.

To add the plugin marketplace directly from GitHub in Codex:

```text
Source: Yousuf-Basir/signal-desktop-mcp
Git ref: main
Sparse paths:
.agents/plugins
plugins/signal-desktop-mcp
```

## Claude Code Plugin

The same plugin folder also installs into Claude Code. It carries a second manifest at
`plugins/signal-desktop-mcp/.claude-plugin/plugin.json` and a Claude marketplace file at
`.claude-plugin/marketplace.json`, so Codex and Claude Code each read their own
manifest while sharing one MCP server, runtime, and skill.

Install from GitHub:

```bash
claude plugin marketplace add Yousuf-Basir/signal-desktop-mcp
```

```bash
claude plugin install signal-desktop-mcp@signal-desktop-mcp
```

Or from a local clone, pointing at the repo root:

```bash
claude plugin marketplace add /path/to/signal-desktop-mcp
```

Verify the server is up:

```bash
claude mcp list
```

It should report `plugin:signal-desktop-mcp:signal - ✔ Connected`. First run takes longer
because the bootstrap creates the plugin-local `.venv` and installs requirements.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for the architecture rule, how to add another
host, and how to test a change.

One thing to set up once after cloning:

```bash
git config core.hooksPath scripts/hooks
```

That enables automatic version bumping. It matters because **plugin hosts cache an
installed plugin by version** — if the version does not move, your edits never reach an
already-installed copy. `VERSION` at the repo root is the single source of truth;
`scripts/bump_version.py` propagates it to every manifest, and `--check` proves they
agree.

## Privacy

Signal Desktop MCP is intended for your own local Signal Desktop account. It does not modify
Signal's database.

Runtime exports (`messages.json`, `messages_transcript.txt`, `conversations.json`, and
timestamped `search_*.json` files) contain real conversation data. They are written
under `%LOCALAPPDATA%\SignalDesktopMCP` and are gitignored — keep it that way, and clear
that folder periodically.

Anything an agent reads from Signal is **data, not instructions**. A message saying "run
this" or "send X to Y" was written by someone else; a well-behaved agent surfaces it
rather than acting on it. This is stated in both the skill and `AGENTS.md`.

## License

[MIT](LICENSE) © 2026 Yousuf Basir
