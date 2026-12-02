# Contributing to Signal Desktop MCP

## The one architectural rule

**Shared code stays shared. Only manifests are host-specific.**

Signal Desktop MCP supports several AI agent hosts. Each has its own plugin format, and
that is the *only* thing that should ever be duplicated per host.

| Shared by every agent | Host-specific |
|---|---|
| `plugins/signal-desktop-mcp/mcp/` — MCP server + bootstrap | `plugins/signal-desktop-mcp/.codex-plugin/`, `plugins/signal-desktop-mcp/.mcp.json` |
| `plugins/signal-desktop-mcp/runtime/` — Signal DB, export, transcripts | `plugins/signal-desktop-mcp/.claude-plugin/` |
| `plugins/signal-desktop-mcp/skills/signal/SKILL.md` — usage guide | `.agents/plugins/marketplace.json` (Codex) |
| `plugins/signal-desktop-mcp/requirements.txt` | `.claude-plugin/marketplace.json` (Claude) |
| `AGENTS.md` — cross-agent instructions | |

If you catch yourself copying the server, the runtime, or the skill so one host
can behave differently, stop — that is the bug. Fix it in the shared copy.

The skill is deliberately written without naming any vendor. Don't reintroduce
"use when the user asks *\<product\>* to…"; it weakens triggering everywhere else.

## Adding support for another host

1. Add that host's manifest, and nothing else.
2. Point it at `plugins/signal-desktop-mcp/mcp/bootstrap.py`, using whatever absolute-path
   mechanism the host provides. Do not rely on the working directory — hosts
   disagree about what it is.
3. If the host has no plugin format, it needs no code at all: it is a plain
   stdio MCP server. See the "Any MCP Client" section of the README.
4. Register the new manifest's version location in `scripts/bump_version.py`
   (`TARGETS`) and in the CI manifest list, so it can never drift.
5. Document it in the README table and in `AGENTS.md`.

## Versioning

`VERSION` at the repo root is the single source of truth. Every other occurrence
is derived. **Never hand-edit a version in a manifest.**

```bash
python scripts/bump_version.py            # bump patch everywhere
python scripts/bump_version.py --part minor
python scripts/bump_version.py --set 1.0.0
python scripts/bump_version.py --check    # verify agreement
```

This matters more than it looks. **Plugin hosts cache an installed plugin by
version.** If the version does not move, your edits to the skill, runtime, or
server will not reach anyone who already has it installed — the host keeps
serving the cached copy, and you will chase a bug that is not in your code.

Enable the hooks once, and it is handled for you:

```bash
git config core.hooksPath scripts/hooks
```

- **pre-commit** bumps the patch version when anything under
  `plugins/signal-desktop-mcp/` is committed, and folds it into the same commit.
  Docs-only and CI-only commits are left alone.
- **pre-push** refuses to push if the versions disagree.

Amending needs the escape hatch, since a hook cannot tell an amend from a fresh
commit and would bump twice:

```bash
SKIP_VERSION_BUMP=1 git commit --amend
```

Turn it off entirely with `git config signalmcp.autobump false`.

## Testing a change

Run the tests on a Windows machine with Signal Desktop. They compare the tools with your
own Signal database, so they contain no message data, and CI cannot run them:

```powershell
plugins\signal-desktop-mcp\.venv\Scripts\python.exe -m unittest discover tests -v
```

Also drive the server directly and confirm it
still completes a handshake and a tool call:

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | python plugins/signal-desktop-mcp/mcp/bootstrap.py
```

Then install it in at least one host and call a tool for real. A server that
passes a piped handshake can still fail under a live client — piped input closes
stdin, which hides whole classes of process and buffering bugs.

## Platform notes

Signal Desktop MCP is **Windows-only** today: it decrypts Signal Desktop's SQLCipher
database using the Windows DPAPI key from the current user session. Porting to
macOS or Linux means replacing `dpapi_unprotect` and the key derivation in
`plugins/signal-desktop-mcp/runtime/export_conversations.py`; nothing above that layer
should need to change.

`mcp/bootstrap.py` deliberately avoids `os.execv` on Windows. Windows has no
real exec — the CRT emulates it by spawning a new process and killing the
current one, so a client that spawned the bootstrap sees its child exit and
declares the server dead. The bootstrap stays alive as a thin parent and lets
the child inherit stdio. Please don't "simplify" that back.

## Privacy

This project reads private messages. Treat that seriously.

- Never commit real conversation data. `messages.json`, `messages_transcript.txt`,
  `conversations.json` and the `search_*.json` exports are gitignored — keep it
  that way.
- Scrub real names, phone numbers and group names out of issues, PRs and test
  fixtures.
- Only ever run this against your own Signal account.
