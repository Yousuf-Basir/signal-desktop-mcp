"""Tests against the Signal Desktop account on this computer.

They use no made-up messages and store none: each test compares what the tools
return with what Signal's own database says. Skipped where Signal Desktop is not
installed, so CI does not run them.

    plugins\\signal-desktop-mcp\\.venv\\Scripts\\python.exe -m unittest discover tests -v
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

SIGNAL_DB = Path(os.environ.get("APPDATA", "")) / "Signal" / "sql" / "db.sqlite"
if os.name != "nt" or not SIGNAL_DB.exists():
    raise unittest.SkipTest("Signal Desktop is not installed here")

OUTPUT = tempfile.mkdtemp(prefix="mcp_test_output_")
os.environ["SIGNAL_MCP_OUTPUT_DIR"] = OUTPUT
PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "signal-desktop-mcp"
sys.path[:0] = [str(PLUGIN / "mcp"), str(PLUGIN / "runtime")]

import server  # noqa: E402
from signal_messages import SignalSession  # noqa: E402

ZONE = ZoneInfo("Asia/Dhaka")


def tearDownModule() -> None:
    shutil.rmtree(OUTPUT, ignore_errors=True)


def call(tool: str, **arguments: object) -> tuple[dict, str]:
    response = server.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    )
    if "error" in response:
        raise ValueError(response["error"]["message"])
    blocks = [block["text"] for block in response["result"]["content"]]
    return json.loads(blocks[0]), "\n".join(blocks[1:])


def temp_copies() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("signal_*")}


class LiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with SignalSession() as session:
            groups = [c for c in session.conversations() if c.get("groupId")]
            # The busiest group exercises paging and size caps best.
            cls.group = max(groups, key=lambda c: len(session.messages(c["id"])))
            cls.rows = session.messages(cls.group["id"])
            cls.attachments = session.attachments(cls.group["id"])

    def get(self, **arguments: object) -> tuple[dict, str]:
        return call("signal_get_messages", conversation_name_or_id=self.group["id"], **arguments)

    def test_no_database_copies_are_left_behind(self) -> None:
        before = temp_copies()
        self.get(timeframe="3 days")
        call("signal_search_messages", query="the", timeframe="7 days")
        with self.assertRaises(ValueError):
            call("signal_get_messages", conversation_name_or_id="no such conversation exists")
        self.assertEqual(temp_copies() - before, set())

    def test_limit_zero_means_no_limit(self) -> None:
        meta, _ = self.get(timeframe="all", limit=0, max_chars=0)
        self.assertEqual(meta["counts"]["returned"], len(self.rows))
        self.assertIsNone(meta["next_cursor"])

    def test_default_result_respects_the_size_cap(self) -> None:
        _, text = self.get(timeframe="all", limit=0)
        self.assertLess(len(text), server.DEFAULT_MAX_CHARS * 1.1)

    def test_paging_returns_every_message_once(self) -> None:
        seen: list[str] = []
        cursor = None
        while True:
            meta, text = self.get(timeframe="all", limit=700, max_chars=0, **({"cursor": cursor} if cursor else {}))
            seen.extend(line[9:17] for line in text.splitlines() if line[8:9] == "[")
            cursor = meta["next_cursor"]
            if not cursor:
                break
        self.assertEqual(sorted(seen), sorted(r["id"][-8:] for r in self.rows))

    def test_query_finds_exactly_the_matching_messages(self) -> None:
        for query in ("crop", "the", "yann"):
            expected = {
                r["id"][-8:]
                for r in self.rows
                if not r["isErased"]
                and not r["isViewOnce"]
                and query
                in "\n".join(
                    [r["body"] or "", *(a["file_name"] or "" for a in self.attachments.get(r["id"], []))]
                ).lower()
            }
            meta, text = self.get(query=query, limit=0, max_chars=0, context=1)
            found = {line[9:17] for line in text.splitlines() if line.startswith("> ")}
            self.assertEqual(found, expected)
            self.assertEqual(meta["counts"]["matched"], len(expected))

    def test_dates_bound_the_result(self) -> None:
        day = server.datetime.fromtimestamp(self.rows[len(self.rows) // 2]["time_ms"] / 1000, tz=ZONE).date()
        expected = sum(
            server.datetime.fromtimestamp(r["time_ms"] / 1000, tz=ZONE).date() == day for r in self.rows
        )
        meta, _ = self.get(start_date=str(day), end_date=str(day), limit=0, max_chars=0)
        self.assertEqual(meta["counts"]["returned"], expected)

    def test_mentions_show_names(self) -> None:
        _, text = self.get(only_mentions_to_me=True, timeframe="all", limit=50)
        if not any(r["mentionsMe"] for r in self.rows):
            self.skipTest("no mentions in this group")
        for line in text.splitlines():
            if line[8:9] == "[":
                self.assertIn("@", line)

    def test_me_finds_outgoing_messages(self) -> None:
        meta, _ = self.get(sender_name="me", timeframe="all", limit=0, max_chars=0)
        self.assertEqual(meta["counts"]["matched"], sum(r["type"] == "outgoing" for r in self.rows))

    def test_nothing_is_written_unless_asked(self) -> None:
        self.get(timeframe="3 days")
        call("signal_search_messages", timeframe="3 days")
        self.assertEqual({p.name for p in Path(OUTPUT).glob("*")} - {"signal-mcp.log", "attachments"}, set())
        meta, _ = self.get(timeframe="3 days", preserve_output=True)
        saved = Path(meta["saved_json"])
        self.assertNotIn("localKey", saved.read_text(encoding="utf-8"))
        call("signal_render_current_transcript")
        call("signal_cleanup", dry_run=True)
        self.assertTrue(saved.exists())
        for path in Path(OUTPUT).glob("messages*"):
            path.unlink()

    def test_saved_attachment_matches_signals_checksum(self) -> None:
        # read_attachments verifies the checksum and raises when it differs.
        message_id = next(m for m, items in self.attachments.items() if all(i["downloaded"] for i in items))
        meta, _ = call("signal_save_attachment", message_id=message_id[-8:])
        self.assertEqual(len(meta["saved"]), len(self.attachments[message_id]))
        for item in meta["saved"]:
            path = Path(item["path"])
            self.assertEqual(path.parent, server.ATTACHMENTS_DIR)
            self.assertEqual(path.stat().st_size, item["size"])

    def test_search_reports_every_conversation_within_the_cap(self) -> None:
        meta, text = call("signal_search_messages", query="the", limit=0)
        self.assertLess(len(text), server.DEFAULT_MAX_CHARS * 2)
        self.assertEqual(meta["matched"], sum(c["counts"]["matched"] for c in meta["conversations"]))


class InputTests(unittest.TestCase):
    def test_windows(self) -> None:
        for value in ("6h", "12 hours", "3 days", "1day", "last day", "2 weeks", "today", "yesterday", "all"):
            server.parse_window({"timeframe": value}, ZONE)
        for bad in ({"timeframe": "soon"}, {"hours": 0}, {"start_date": "28/11/2026"}, {"start_date": "2026-11-28", "hours": 1}):
            with self.assertRaises(ValueError):
                server.parse_window(bad, ZONE)

    def test_attachment_names_stay_in_their_folder(self) -> None:
        for name in ("..\\..\\x.exe", "/etc/passwd", "C:\\a\\b.txt", "a:stream", "..", "", None):
            result = server.safe_file_name("1a2b3c4d", {"fileName": name, "contentType": "text/plain", "orderInMessage": 0})
            self.assertEqual(Path(result).name, result)
            self.assertNotIn(":", result)


if __name__ == "__main__":
    unittest.main()
