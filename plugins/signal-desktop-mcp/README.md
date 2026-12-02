# Signal Desktop MCP Plugin

Signal Desktop MCP lets Codex or Claude Code read your local Signal Desktop conversations through a local MCP server, then summarize, filter, or draft replies using the message context.

The folder holds one plugin with two manifests:

| Agent | Manifest | MCP config |
|---|---|---|
| Codex | `.codex-plugin/plugin.json` | `./.mcp.json` (`cwd: "."` + relative arg) |
| Claude Code | `.claude-plugin/plugin.json` | inline, using `${CLAUDE_PLUGIN_ROOT}` |

Both point at `mcp/bootstrap.py` and share `runtime/`, `skills/`, and `requirements.txt`.
Claude Code's manifest declares its MCP server inline, so the Codex `.mcp.json` is not
also loaded and the two never collide.

See the repository README for Claude Code install commands.

The plugin reads Signal Desktop's local encrypted database as your Windows user, copies it to a temp file, opens the copy read-only, and deletes the copy when the request ends.

Results are returned to the agent and not saved. When `preserve_output` is set, or an
attachment is saved, files go to:

```text
%LOCALAPPDATA%\SignalDesktopMCP
```

They hold private messages in plain text. Use `signal_cleanup` to list and remove them. The
folder also holds `signal-mcp.log`, which records calls but no message text or search text.

## What It Provides

MCP tools:

- `signal_list_recent_conversations` — recent conversations with display names and ids.
- `signal_get_messages` — one conversation, by text, sender, mentions, attachments or dates.
- `signal_search_messages` — the same filters across several conversations at once.
- `signal_save_attachment` — decrypt a message's attachments to a local folder.
- `signal_render_current_transcript` — re-render the last result saved with `preserve_output`.
- `signal_cleanup` — list or delete saved message files and leftover database copies.

Codex skill:

- `signal-desktop-mcp`: tells Codex when and how to use these tools for Signal message tasks.

## Example Prompts

```text
Get last 3 days messages from Alma Dev On Fire group and tell me which messages mention me.
```

```text
Get yesterday's messages that Shakil bhai sent in Alma Dev On Fire and summarize them.
```

```text
Using this project folder and the Alma Dev On Fire Signal context, prepare a reply about what Yann wanted to know from me.
```

```text
List my recent Signal conversations.
```

## Tool Behavior

`signal_get_messages` and `signal_search_messages` share these options:

- `query`: text to find in messages and attachment file names
- `match`: `phrase` (default), `all`, `any` or `regex`
- `context`: messages shown around each query match, default 2
- `timeframe`: such as `6h`, `3 days`, `2 weeks`, `today`, `yesterday`, `all`
- `hours`: custom numeric lookback in hours
- `start_date`, `end_date`: a fixed period, instead of `timeframe` or `hours`
- `timezone`: for dates and displayed times
- `has_attachments`: only messages with attachments
- `limit`: maximum matches returned (per conversation in a search); 0 means no limit
- `max_chars`: cap on transcript size, default 40000; 0 means no cap
- `cursor`: the `next_cursor` of an earlier result, to continue with older messages

`signal_get_messages` also accepts `conversation_name_or_id`, `sender_name`,
`only_mentions_to_me` and `preserve_output` (default false).

`signal_search_messages` also accepts:

- `conversation_names_or_ids`: optional list of conversations to scan
- `sender_names`: optional list of participant names, such as `Yann` or `Shakil`
- `include_mentions_to_me`: include messages where Signal marks the user as mentioned
- `recent_group_limit`: when no conversation is supplied, scan matching direct chats plus recent groups

Both return JSON metadata (timeframe, filter counts, sender names, `next_cursor`) followed by
a plain-text transcript.

`signal_save_attachment` takes a `message_id` from a transcript and an optional `index`. It
checks each file against Signal's checksum. View-once messages are excluded.

`signal_cleanup` only lists files unless `dry_run` is false.

## Install From GitHub Marketplace

Public repository:

```text
https://github.com/Yousuf-Basir/signal-desktop-mcp
```

Git clone URL:

```text
https://github.com/Yousuf-Basir/signal-desktop-mcp.git
```

In Codex, open **Add plugin marketplace** and use:

```text
Source:
Yousuf-Basir/signal-desktop-mcp

Git ref:
main

Sparse paths:
.agents/plugins
plugins/signal-desktop-mcp
```

This lets Codex load the marketplace directly from GitHub. Users do not need to clone the repository manually.

The GitHub marketplace entry points to:

```text
plugins/signal-desktop-mcp
```

The plugin is self-contained: its MCP server, runtime code, skill, and Python requirements all live inside the plugin folder.

## Requirements

Signal Desktop MCP currently targets Windows Signal Desktop because it uses the current Windows user session to decrypt Signal Desktop's local database.

Users need:

- Signal Desktop installed and linked
- Python available as `python` on PATH
- internet access the first time the MCP server starts, so the plugin can create its local virtual environment and install dependencies

On first MCP startup, the plugin runs:

```powershell
python ./mcp/bootstrap.py
```

That bootstrap creates a plugin-local `.venv` and installs `plugins/signal-desktop-mcp/requirements.txt`.

The plugin expects Signal Desktop data to exist on the same Windows user account at:

```text
%APPDATA%\Signal
```

## Install / Enable Locally

If you clone the repository manually, this plugin lives at:

```text
<repo-root>\plugins\signal-desktop-mcp
```

The repo-local marketplace file is:

```text
<repo-root>\.agents\plugins\marketplace.json
```

In Codex, add/install the `signal-desktop-mcp` plugin from that local marketplace. After enabling it, ask Codex natural-language Signal questions like the examples above.

If Codex asks for the marketplace file path, use:

```text
<repo-root>\.agents\plugins\marketplace.json
```

If Codex asks for the plugin folder path directly, use:

```text
<repo-root>\plugins\signal-desktop-mcp
```

## Privacy Notes

Signal Desktop MCP runs locally. It does not call Signal servers. It uses the same Windows user context that Signal Desktop uses to decrypt the local SQLCipher database.

Only use it for your own Signal Desktop account and conversations you are allowed to access.
