from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

import export_conversations as signal_db


DEFAULT_OUTPUT_DIR = Path(os.environ.get("SIGNAL_MCP_OUTPUT_DIR", Path(os.environ["LOCALAPPDATA"]) / "SignalDesktopMCP"))
DEFAULT_MESSAGES_OUTPUT = DEFAULT_OUTPUT_DIR / "messages.json"

# Signal stores several timestamps; the first one present is the message time.
TIME_SQL = "COALESCE(m.timestamp, m.sent_at, m.received_at_ms, m.received_at, 0)"


def milliseconds(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def parse_json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def display_name(conversation: dict[str, Any]) -> str:
    for key in ("name", "profileFullName", "profileName", "e164", "serviceId", "groupId", "id"):
        value = conversation.get(key)
        if value:
            return str(value)
    return "Unknown conversation"


class SignalSession:
    """One decrypted snapshot of Signal's database, shared by a whole request.

    Always use as a context manager. The connection has to be closed before the
    snapshot is removed: Windows will not delete an open file, so skipping the
    close silently leaks a database copy into the temp folder on every request.
    """

    def __init__(self, signal_dir: Path = signal_db.DEFAULT_SIGNAL_DIR) -> None:
        self.signal_dir = signal_dir
        self._db_copy: Path | None = None
        self._conn: Any = None
        self._names: dict[str, str] | None = None

    def __enter__(self) -> "SignalSession":
        self._db_copy = signal_db.copy_database(self.signal_dir)
        try:
            key = signal_db.decrypt_signal_db_key(self.signal_dir)
            self._conn = signal_db.open_signal_database(self._db_copy, key)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        if self._db_copy is not None:
            shutil.rmtree(self._db_copy.parent, ignore_errors=True)
            self._db_copy = None

    def conversations(self) -> list[dict[str, Any]]:
        return signal_db.export_from_conversations(self._conn)

    def names(self) -> dict[str, str]:
        """Display names by service id."""
        if self._names is None:
            rows = self._conn.execute(
                "SELECT name, profileName, profileFullName, e164, serviceId FROM conversations WHERE serviceId IS NOT NULL"
            ).fetchall()
            self._names = {row["serviceId"]: display_name(dict(row)) for row in rows}
        return self._names

    def messages(self, conversation_id: str, start_ms: int = 0, end_ms: int | None = None) -> list[dict[str, Any]]:
        """Incoming and outgoing messages, oldest first, with time in [start_ms, end_ms).

        `json` stays an unparsed string; only messages that get rendered need it.
        """
        sql = f"""
            SELECT m.rowid AS row, m.id, m.type, m.body, m.source, m.sourceServiceId, {TIME_SQL} AS time_ms,
                   m.hasAttachments, m.hasFileAttachments, m.hasVisualMediaAttachments,
                   m.isErased, m.isViewOnce, m.mentionsMe, m.json
            FROM messages m
            WHERE m.conversationId = ? AND m.type IN ('incoming', 'outgoing') AND {TIME_SQL} >= ?
        """
        params: list[Any] = [conversation_id, start_ms]
        if end_ms is not None:
            sql += f" AND {TIME_SQL} < ?"
            params.append(end_ms)
        sql += " ORDER BY time_ms, m.rowid"
        return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def _attachment_rows(self, where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        if "message_attachments" not in signal_db.list_tables(self._conn):
            return []
        # editHistoryIndex -1 is the current version of a message, not an old edit.
        rows = self._conn.execute(
            f"""
            SELECT a.messageId, a.orderInMessage, a.fileName, a.contentType, a.size,
                   a.path, a.localKey, a.plaintextHash, a.version
            FROM message_attachments a JOIN messages m ON m.id = a.messageId
            WHERE a.attachmentType = 'attachment' AND a.editHistoryIndex = -1
              AND COALESCE(m.isViewOnce, 0) = 0 AND COALESCE(m.isErased, 0) = 0 AND {where}
            ORDER BY a.messageId, a.orderInMessage
            """,
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def attachments(self, conversation_id: str) -> dict[str, list[dict[str, Any]]]:
        """Attachment descriptions by message id. Never includes decryption keys."""
        result: dict[str, list[dict[str, Any]]] = {}
        for row in self._attachment_rows("m.conversationId = ?", (conversation_id,)):
            result.setdefault(row["messageId"], []).append(
                {
                    "index": row["orderInMessage"],
                    "file_name": row["fileName"],
                    "content_type": row["contentType"],
                    "size": row["size"],
                    "downloaded": bool(row["path"]),
                }
            )
        return result

    def find_message_id(self, message_id: str) -> str:
        """Resolve a full message id, or the short id shown in transcripts."""
        wanted = message_id.strip().lstrip("#").lower()
        if len(wanted) < 6 or not all(c in "0123456789abcdef-" for c in wanted):
            raise ValueError("message_id must be a message id from a transcript, such as '1a2b3c4d'")
        rows = self._conn.execute("SELECT id FROM messages WHERE id LIKE ? LIMIT 2", ("%" + wanted,)).fetchall()
        if not rows:
            raise ValueError(f"No Signal message matched id: {message_id}")
        if len(rows) > 1:
            raise ValueError(f"Several messages end with {message_id}. Use more of the id.")
        return rows[0]["id"]

    def read_attachments(self, message_id: str, index: int | None = None) -> list[tuple[dict[str, Any], bytes]]:
        rows = self._attachment_rows("a.messageId = ?", (message_id,))
        if index is not None:
            rows = [row for row in rows if row["orderInMessage"] == index]
        if not rows:
            raise ValueError("That message has no readable attachment (view-once and deleted messages are excluded)")
        return [(row, self._decrypt_attachment(row)) for row in rows]

    def _decrypt_attachment(self, row: dict[str, Any]) -> bytes:
        if not row["path"]:
            raise ValueError("Attachment was never downloaded to this computer. Open it in Signal Desktop first.")
        root = (self.signal_dir / "attachments.noindex").resolve()
        path = (root / row["path"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Attachment path is outside Signal's attachment folder")
        if not path.exists():
            raise ValueError("Attachment file is no longer on this computer")

        data = path.read_bytes()
        if (row["version"] or 1) >= 2:
            # Layout: 16-byte IV, AES-256-CBC ciphertext, 32-byte HMAC-SHA256.
            key = base64.b64decode(row["localKey"] or "")
            if len(key) != 64 or len(data) < 64:
                raise ValueError("Attachment has an unexpected encryption format")
            if not hmac.compare_digest(hmac.new(key[32:], data[:-32], hashlib.sha256).digest(), data[-32:]):
                raise ValueError("Attachment failed its integrity check")
            decryptor = Cipher(algorithms.AES(key[:32]), modes.CBC(data[:16])).decryptor()
            data = decryptor.update(data[16:-32]) + decryptor.finalize()
            data = data[: row["size"]]
        if row["plaintextHash"] and hashlib.sha256(data).hexdigest() != row["plaintextHash"]:
            raise ValueError("Attachment failed its checksum")
        return data


def slim_json(value: Any) -> dict[str, Any]:
    """Keep only what rendering needs; the raw payload also holds keys and receipts."""
    payload = parse_json_object(value)
    slim: dict[str, Any] = {}
    if payload.get("bodyRanges"):
        slim["bodyRanges"] = payload["bodyRanges"]
    quote = payload.get("quote")
    if isinstance(quote, dict):
        slim["quote"] = {
            "text": quote.get("text"),
            "bodyRanges": quote.get("bodyRanges"),
            "referencedMessageNotFound": quote.get("referencedMessageNotFound"),
            "attachments": bool(quote.get("attachments")),
        }
    return slim
