# Signalbot

Signalbot is a local Python app and Codex plugin for reading your own Signal Desktop conversations from Windows, exporting filtered message context, and rendering human-readable transcripts.

It includes:

- a CLI app for selecting recent Signal conversations and timeframes
- read-only Signal Desktop database access through a copied SQLCipher database
- JSON message export
- human-readable transcript rendering
- a local Codex plugin with MCP tools and a skill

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
| `plugins/signalbot/mcp/` | **all agents** | MCP server + bootstrap (the entry point) |
| `plugins/signalbot/runtime/` | **all agents** | Signal DB access, export, transcript rendering |
| `plugins/signalbot/skills/signalbot/SKILL.md` | **all agents** | How to use the tools. Agent-neutral prose |
| `plugins/signalbot/requirements.txt` | **all agents** | Python dependencies |
| `AGENTS.md` | **all agents** | Repo-level instructions, the cross-agent convention |
| `.agents/plugins/marketplace.json`, `plugins/signalbot/.codex-plugin/`, `plugins/signalbot/.mcp.json` | Codex | Codex plugin format |
| `.claude-plugin/marketplace.json`, `plugins/signalbot/.claude-plugin/` | Claude Code | Claude plugin format |

If you are adding support for another host, add only a manifest. Do not fork the
server, runtime, or skill — every agent should keep sharing those.

## Any MCP Client

Codex and Claude Code have plugin formats, but Signalbot is a plain stdio MCP server,
so any MCP-capable agent (opencode, Antigravity, Cursor, Zed, a custom client) can run
it directly. Point the client at `mcp/bootstrap.py` with an absolute path:

```json
{
  "mcpServers": {
    "signalbot": {
      "command": "python",
      "args": ["C:/path/to/signalbot/plugins/signalbot/mcp/bootstrap.py"]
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
    "signalbot": {
      "command": "C:/path/to/signalbot/plugins/signalbot/.venv/Scripts/python.exe",
      "args": ["C:/path/to/signalbot/plugins/signalbot/mcp/signalbot_mcp_server.py"]
    }
  }
}
```

For hosts with no skill/plugin concept, give the agent
`plugins/signalbot/skills/signalbot/SKILL.md` as context — it is written for any agent,
not one vendor.

## Codex Plugin

The plugin lives at:

```text
plugins/signalbot
```

The repo-local marketplace file lives at:

```text
.agents/plugins/marketplace.json
```

See [plugins/signalbot/README.md](plugins/signalbot/README.md) for Codex plugin usage.

To add the plugin marketplace directly from GitHub in Codex:

```text
Source: Yousuf-Basir/signalbot
Git ref: main
Sparse paths:
.agents/plugins
plugins/signalbot
```

## Claude Code Plugin

The same plugin folder also installs into Claude Code. It carries a second manifest at
`plugins/signalbot/.claude-plugin/plugin.json` and a Claude marketplace file at
`.claude-plugin/marketplace.json`, so Codex and Claude Code each read their own
manifest while sharing one MCP server, runtime, and skill.

Install from GitHub:

```bash
claude plugin marketplace add Yousuf-Basir/signalbot
```

```bash
claude plugin install signalbot@signalbot
```

Or from a local clone, pointing at the repo root:

```bash
claude plugin marketplace add /path/to/signalbot
```

Verify the server is up:

```bash
claude mcp list
```

It should report `plugin:signalbot:signalbot - ✔ Connected`. First run takes longer
because the bootstrap creates the plugin-local `.venv` and installs requirements.

## Privacy

Signalbot is intended for your own local Signal Desktop account. It does not modify Signal's database. Runtime exports such as `messages.json`, `messages_transcript.txt`, and `conversations.json` are ignored by git because they can contain private conversation data.
