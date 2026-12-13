# Windows-to-Ubuntu Signal chat transfer

The archive belongs to this MCP. It does **not** restore messages into the Signal phone, Desktop or `signal-cli` history. Transfer only chats you are authorized to copy. Bundles and the SQLite database contain plaintext; keep them out of shared folders, Git, chat uploads, and unapproved backups. SSH protects the transfer, not the files at rest.

## 1. Export on the linked Windows laptop

In PowerShell, from the updated repository clone (do not use a stale plugin cache):

```powershell
git pull --ff-only origin main
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r plugins/signal-desktop-mcp/requirements.txt
$bundle = Join-Path $HOME 'selected.signal-chat.json'
.\.venv\Scripts\python.exe plugins/signal-desktop-mcp/runtime/transfer.py export --conversation 'Exact chat name' --days 90 --output $bundle
```

Use the exact conversation ID if names are ambiguous. The exporter reads only what Signal Desktop has synced on the laptop. If recent messages are missing, fully quit Signal Desktop and retry with a fresh output filename. Export to your local NTFS profile, not a shared or synced folder. Existing bundles are never overwritten. This version transfers bodies, basic sender and timestamp information, mention flags and attachment indicators, **not** files/images, app credentials, disappearing or view-once messages, or deleted-message bodies. For a bundle above 64 MiB, use smaller `--days` ranges with different `--before YYYY-MM-DD` dates (exclusive, midnight UTC), writing each chunk to a different filename.

## 2. Transfer privately and import

From PowerShell, substitute the Ubuntu SSH username and host you actually use:

```powershell
ssh USER@HOST 'umask 077; mkdir -p "$HOME/signal-transfer"; chmod 700 "$HOME/signal-transfer"'
scp $bundle USER@HOST:signal-transfer/selected.signal-chat.json
```

On the VPS, from the repository clone, as the **same OS user that will run the MCP server**:

```bash
chmod 600 "$HOME/signal-transfer/selected.signal-chat.json"
python3 plugins/signal-desktop-mcp/runtime/transfer.py import "$HOME/signal-transfer/selected.signal-chat.json"
```

Importing the same bundle again does not add duplicates. The default archive is `~/.local/share/SignalDesktopMCP/archive.sqlite3` on Ubuntu. To use a different location, set `SIGNAL_MCP_ARCHIVE` to the same absolute path for both the importer and MCP process. Start the MCP as local stdio: command `python3`, argument `/absolute/path/to/signal-desktop-mcp/plugins/signal-desktop-mcp/mcp/bootstrap.py`. It does not require a linked Signal account for imported data and does not open a network port. Test a named chat with a timeframe covering the imported dates; then remove transfer copies you no longer need. Plaintext returned to an agent may be retained by its client or model provider.

## Optional: capture new `signal-cli` messages

Do **not** run this in parallel with another receiver for the same linked account. Capture consumes the linked device's queue for **all** chats; only explicitly allowed chats are saved. Receipt behavior is controlled by `signal-cli`; the example leaves read receipts off. Use `direct:<service UUID>` (or `direct:<number>` if no UUID is present) or `group:<exact group ID>` from your own `signal-cli` account. Repeat `--allow` for each chat. Allowlisted capture doesn't merge duplicate messages across Desktop exports and live events, and it doesn't reflect subsequent edits or deletions. Review what you retain before enabling it on real chats.

```bash
set -o pipefail
sudo -H -u signal-cli -- /usr/local/bin/signal-cli --scrub-log -o json receive -t 10 \
  --ignore-attachments --ignore-stories --ignore-avatars --ignore-stickers \
  | python3 plugins/signal-desktop-mcp/runtime/transfer.py capture --allow 'direct:REPLACE_WITH_SERVICE_UUID'
```

The archive tools never start a receiver. No background service is installed by this project.
