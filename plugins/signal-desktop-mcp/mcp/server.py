from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo


PLUGIN_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOT = PLUGIN_ROOT / "runtime"
if str(RUNTIME_ROOT) not in sys.path:
    sys.path.insert(0, str(RUNTIME_ROOT))

from export_conversations import TEMP_PREFIX
from message_transcript import DEFAULT_TIMEZONE, MessageTranscriptRenderer
from signal_messages import (
    DEFAULT_MESSAGES_OUTPUT,
    DEFAULT_OUTPUT_DIR as OUTPUT_DIR,
    SignalSession,
    display_name,
    milliseconds,
    slim_json,
)


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


TRANSCRIPT_OUTPUT = OUTPUT_DIR / "messages_transcript.txt"
ATTACHMENTS_DIR = OUTPUT_DIR / "attachments"
LOG_FILE = OUTPUT_DIR / "signal-mcp.log"

DEFAULT_LIMIT = 200
DEFAULT_MAX_CHARS = 40_000
DEFAULT_CONTEXT = 2
# What agents call the account owner, besides their Signal profile name.
SELF_NAMES = {"you", "me", "myself"}


def log_event(event: str, **details: Any) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": event,
        **details,
        "stdout_encoding": getattr(sys.stdout, "encoding", None),
        "stderr_encoding": getattr(sys.stderr, "encoding", None),
    }
    with LOG_FILE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=True, default=str) + "\n")


def json_response(result: Any, request_id: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def error_response(message: str, request_id: Any, code: int = -32000) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def tool_text(data: Any, *texts: str) -> dict[str, Any]:
    """Metadata as compact JSON, then any transcripts as plain, unescaped text."""
    blocks = [json.dumps(data, ensure_ascii=False, default=str), *texts]
    return {"content": [{"type": "text", "text": block} for block in blocks]}


def normalize(value: str) -> str:
    # \w keeps letters of every script, so non-Latin names stay searchable.
    return re.sub(r"[\W_]+", " ", value.lower()).strip()


def slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return cleaned[:80] or "signal"


def int_argument(arguments: dict[str, Any], key: str, default: int, minimum: int = 0) -> int:
    """Read an integer argument. Unlike `or default`, this keeps an explicit 0."""
    value = arguments.get(key)
    number = default if value is None else int(value)
    if number < minimum:
        raise ValueError(f"{key} must be at least {minimum}")
    return number


# --- Time window -----------------------------------------------------------


@dataclass(frozen=True)
class Window:
    label: str
    start_ms: int = 0
    end_ms: int | None = None

    def describe(self, zone: ZoneInfo) -> dict[str, Any]:
        def iso(value: int | None) -> str | None:
            return datetime.fromtimestamp(value / 1000, tz=zone).isoformat() if value else None

        return {"label": self.label, "from": iso(self.start_ms), "to": iso(self.end_ms)}


def parse_date(value: str, zone: ZoneInfo, end: bool) -> datetime:
    """Parse an ISO date or datetime. An end given as a bare date includes that day."""
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("dates must look like '2026-11-28' or '2026-11-28T14:30'") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    if end and re.fullmatch(r"\d{4}-?\d{2}-?\d{2}", text):
        parsed += timedelta(days=1)
    return parsed


def parse_window(arguments: dict[str, Any], zone: ZoneInfo, default: str = "24 hours") -> Window:
    start, end = arguments.get("start_date"), arguments.get("end_date")
    timeframe, hours = arguments.get("timeframe"), arguments.get("hours")
    now = datetime.now(zone)

    if start or end:
        if timeframe or hours is not None:
            raise ValueError("Use either start_date/end_date or timeframe/hours, not both")
        start_at = parse_date(start, zone, end=False) if start else None
        end_at = parse_date(end, zone, end=True) if end else None
        if start_at and end_at and start_at >= end_at:
            raise ValueError("start_date must be before end_date")
        label = f"from {start}" if start else "from the beginning"
        label += f" to {end}" if end else " to now"
        return Window(label, milliseconds(start_at) if start_at else 0, milliseconds(end_at) if end_at else None)

    if hours is not None:
        if hours <= 0:
            raise ValueError("hours must be greater than zero")
        return Window(f"last {hours:g} hours", milliseconds(now - timedelta(hours=float(hours))))

    value = (timeframe or default).strip().lower()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if value == "all":
        return Window("all history")
    if value == "today":
        return Window("today", milliseconds(midnight))
    if value == "yesterday":
        return Window("yesterday", milliseconds(midnight - timedelta(days=1)), milliseconds(midnight))

    match = re.fullmatch(r"(?:last\s+)?(?:(\d+(?:\.\d+)?)\s*)?(h|hr|hrs|hours?|d|days?|w|weeks?)", value)
    if not match:
        raise ValueError("timeframe must look like '6h', '3 days', '2 weeks', 'today', 'yesterday' or 'all'")
    amount = float(match.group(1) or 1)
    unit = {"h": "hours", "d": "days", "w": "weeks"}[match.group(2)[0]]
    return Window(f"last {amount:g} {unit}", milliseconds(now - timedelta(**{unit: amount})))


# --- Conversations ---------------------------------------------------------


def conversation_summary(conversation: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": display_name(conversation),
        "id": conversation.get("id"),
        "type": conversation.get("type"),
        "active_at": conversation.get("active_at"),
    }


def resolve_conversation(name_or_id: str | None, conversations: list[dict[str, Any]]) -> dict[str, Any]:
    if not name_or_id:
        raise ValueError("conversation_name_or_id is required")

    wanted = normalize(name_or_id)
    for conversation in conversations:
        if conversation.get("id") == name_or_id:
            return conversation

    exact_matches = [c for c in conversations if normalize(display_name(c)) == wanted]
    if len(exact_matches) == 1:
        return exact_matches[0]

    partial_matches = exact_matches or [c for c in conversations if wanted and wanted in normalize(display_name(c))]
    if len(partial_matches) == 1:
        return partial_matches[0]

    if partial_matches:
        names = [conversation_summary(c) for c in partial_matches[:10]]
        raise ValueError(f"Multiple conversations matched. Use an id. Matches: {names}")

    raise ValueError(f"No Signal conversation matched: {name_or_id}")


def select_conversations(
    conversations: list[dict[str, Any]], requested: list[str], sender_names: list[str], recent_group_limit: int
) -> list[dict[str, Any]]:
    if requested:
        selected = [resolve_conversation(name, conversations) for name in requested]
    else:
        wanted = [normalize(name) for name in sender_names if normalize(name)]
        # Every direct chat with a wanted person, then the most recent groups.
        selected = [
            c
            for c in conversations
            if not c.get("groupId") and any(name in normalize(display_name(c)) for name in wanted)
        ]
        selected.extend([c for c in conversations if c.get("groupId")][:recent_group_limit])
    return list({c["id"]: c for c in selected}.values())


# --- Filtering and paging --------------------------------------------------


def speaker_names(message: dict[str, Any], conversation: dict[str, Any], names: dict[str, str]) -> str:
    """The sender's name, as matched by sender filters and shown to the agent."""
    if message.get("type") == "outgoing":
        return "You"
    known = names.get(message.get("sourceServiceId") or "")
    if known:
        return known
    if not conversation.get("groupId"):
        return display_name(conversation)
    return str(message.get("source") or "Someone")


def sender_matches(message: dict[str, Any], wanted: list[str], conversation: dict[str, Any], names: dict[str, str]) -> bool:
    speaker = normalize(speaker_names(message, conversation, names))
    if message.get("type") == "outgoing":
        # The owner may be asked for as "me" or by their own profile name.
        own_name = normalize(names.get(message.get("sourceServiceId") or "", ""))
        return any(name in SELF_NAMES or (own_name and name in own_name) for name in wanted)
    return any(name in speaker for name in wanted)


def text_matcher(query: str, mode: str) -> Callable[[str], bool]:
    if mode == "regex":
        try:
            pattern = re.compile(query, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"query is not a valid regular expression: {exc}") from None
        return lambda text: bool(pattern.search(text))

    words = [re.escape(word) for word in query.split()]
    if not words:
        raise ValueError("query must not be empty")
    if mode == "phrase":
        # Any whitespace between words, so line breaks do not hide a phrase.
        pattern = re.compile(r"\s+".join(words), re.IGNORECASE)
        return lambda text: bool(pattern.search(text))
    if mode in {"all", "any"}:
        patterns = [re.compile(word, re.IGNORECASE) for word in words]
        combine = all if mode == "all" else any
        return lambda text: combine(p.search(text) for p in patterns)
    raise ValueError("match must be one of: phrase, all, any, regex")


def parse_cursor(value: str | None) -> tuple[int, int] | None:
    if not value:
        return None
    match = re.fullmatch(r"(\d+)-(\d+)", value)
    if not match:
        raise ValueError("cursor must be the next_cursor value of an earlier result")
    return int(match.group(1)), int(match.group(2))


@dataclass
class Page:
    conversation: dict[str, Any]
    window: Window
    messages: list[dict[str, Any]]
    names: dict[str, str]
    counts: dict[str, int]
    senders: list[str]
    next_cursor: str | None
    transcript: str

    def export(self) -> dict[str, Any]:
        return {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "conversation": {key: self.conversation.get(key) for key in ("id", "type", "name", "profileFullName", "groupId")},
            "participants": self.names,
            "timeframe": {"label": self.window.label},
            "message_count": len(self.messages),
            "messages": self.messages,
        }


def query_page(
    session: SignalSession,
    conversation: dict[str, Any],
    window: Window,
    arguments: dict[str, Any],
    *,
    senders: list[str],
    only_mentions: bool = False,
    or_mentions: bool = False,
    max_chars: int,
    renderer: MessageTranscriptRenderer,
) -> Page:
    """Newest page of one conversation's matching messages, oldest first."""
    names = session.names()
    rows = session.messages(conversation["id"], window.start_ms, window.end_ms)
    attachments = session.attachments(conversation["id"]) if any(r["hasAttachments"] for r in rows) else {}
    for row in rows:
        if row["isErased"] or row["isViewOnce"]:
            row["body"] = None
        row["attachments"] = attachments.get(row["id"], [])

    query = arguments.get("query")
    text_match = text_matcher(query, arguments.get("match") or "phrase") if query else None
    wanted = [normalize(name) for name in senders if normalize(name)]
    cursor = parse_cursor(arguments.get("cursor"))

    matched = list(range(len(rows)))
    if only_mentions:
        matched = [i for i in matched if rows[i]["mentionsMe"]]
    after_mentions = len(matched)
    if wanted:
        matched = [
            i
            for i in matched
            if sender_matches(rows[i], wanted, conversation, names) or (or_mentions and rows[i]["mentionsMe"])
        ]
    elif or_mentions:
        matched = [i for i in matched if rows[i]["mentionsMe"]]
    after_sender = len(matched)
    if text_match:
        matched = [
            i
            for i in matched
            if text_match("\n".join([rows[i]["body"] or "", *(a["file_name"] or "" for a in rows[i]["attachments"])]))
        ]
    if arguments.get("has_attachments"):
        matched = [i for i in matched if rows[i]["attachments"]]
    total = len(matched)
    if cursor:
        matched = [i for i in matched if (rows[i]["time_ms"], rows[i]["row"]) < cursor]

    limit = int_argument(arguments, "limit", DEFAULT_LIMIT)
    page = matched[-limit:] if limit else matched
    context = int_argument(arguments, "context", DEFAULT_CONTEXT) if text_match else 0

    # Add matches newest first until the text budget is spent, keeping at least one.
    data = {"conversation": conversation, "participants": names}
    shown: set[int] = set()
    kept: list[int] = []
    used = 0
    for i in reversed(page):
        block = set(range(max(0, i - context), min(len(rows), i + context + 1))) - shown
        cost = 0
        for j in block:
            if not isinstance(rows[j]["json"], dict):
                rows[j]["json"] = slim_json(rows[j]["json"])
            cost += len(renderer.render_line(rows[j], data)) + 1
        if kept and max_chars and used + cost > max_chars:
            break
        shown |= block
        used += cost
        kept.append(i)

    next_cursor = None
    if kept and kept[-1] != matched[0]:
        oldest = rows[kept[-1]]
        next_cursor = f"{oldest['time_ms']}-{oldest['row']}"

    matches = set(kept)
    messages = []
    previous = None
    for j in sorted(shown):
        row = rows[j]
        row["match"] = bool(text_match and j in matches)
        row["gap_before"] = bool(text_match and previous is not None and j != previous + 1)
        messages.append(row)
        previous = j

    result = Page(
        conversation=conversation,
        window=window,
        messages=messages,
        names={key: names[key] for key in {r["sourceServiceId"] for r in rows} | mentioned(messages) if key in names},
        counts={
            "in_timeframe": len(rows),
            "after_mentions_filter": after_mentions,
            "after_sender_filter": after_sender,
            "matched": total,
            "returned": len(kept),
        },
        senders=sorted({speaker_names(r, conversation, names) for r in rows}),
        next_cursor=next_cursor,
        transcript="",
    )
    result.transcript = renderer.render(result.export()) if messages else ""
    return result


def mentioned(messages: list[dict[str, Any]]) -> set[str]:
    found = set()
    for message in messages:
        payload = message["json"]
        quote = payload.get("quote") or {}
        for item in [*(payload.get("bodyRanges") or []), *(quote.get("bodyRanges") or [])]:
            if isinstance(item, dict) and item.get("mentionAci"):
                found.add(item["mentionAci"])
    return found


def write_page(page: Page, suffix: str) -> dict[str, str]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stem = f"messages_{stamp}_{slug(display_name(page.conversation))}_{slug(suffix)}"
    text = json.dumps(page.export(), ensure_ascii=False, indent=2, default=str)
    saved = OUTPUT_DIR / f"{stem}.json"
    saved_transcript = OUTPUT_DIR / f"{stem}.txt"
    for path in (saved, DEFAULT_MESSAGES_OUTPUT):
        path.write_text(text, encoding="utf-8")
    for path in (saved_transcript, TRANSCRIPT_OUTPUT):
        path.write_text(page.transcript, encoding="utf-8")
    return {"saved_json": str(saved), "saved_transcript": str(saved_transcript)}


# --- Tools -----------------------------------------------------------------


def make_renderer(arguments: dict[str, Any]) -> MessageTranscriptRenderer:
    try:
        return MessageTranscriptRenderer(timezone_name=arguments.get("timezone") or DEFAULT_TIMEZONE)
    except (KeyError, ValueError):
        raise ValueError(f"Unknown timezone: {arguments.get('timezone')}") from None


def list_recent_conversations(arguments: dict[str, Any]) -> dict[str, Any]:
    limit = int_argument(arguments, "limit", 10, minimum=1)
    with SignalSession() as session:
        conversations = session.conversations()[:limit]
    return tool_text(
        {
            "count": len(conversations),
            "conversations": [conversation_summary(c) for c in conversations],
        }
    )


def get_messages(arguments: dict[str, Any]) -> dict[str, Any]:
    renderer = make_renderer(arguments)
    window = parse_window(arguments, renderer.timezone, "all" if arguments.get("query") else "24 hours")
    sender = arguments.get("sender_name")
    only_mentions = bool(arguments.get("only_mentions_to_me"))
    with SignalSession() as session:
        conversation = resolve_conversation(arguments.get("conversation_name_or_id"), session.conversations())
        page = query_page(
            session,
            conversation,
            window,
            arguments,
            senders=[sender] if sender else [],
            only_mentions=only_mentions,
            max_chars=int_argument(arguments, "max_chars", DEFAULT_MAX_CHARS),
            renderer=renderer,
        )

    result = {
        "conversation": conversation_summary(conversation),
        "timeframe": window.describe(renderer.timezone),
        "available_senders": page.senders,
        "counts": page.counts,
        "next_cursor": page.next_cursor,
    }
    if arguments.get("preserve_output"):
        suffix = "_".join([window.label, str(sender or "all")] + (["mentions"] if only_mentions else []))
        result.update(write_page(page, suffix))
    return tool_text(result, page.transcript or "No messages matched.")


def search_messages(arguments: dict[str, Any]) -> dict[str, Any]:
    renderer = make_renderer(arguments)
    window = parse_window(arguments, renderer.timezone, "all" if arguments.get("query") else "24 hours")
    senders = arguments.get("sender_names") or []
    requested = arguments.get("conversation_names_or_ids") or []
    max_chars = int_argument(arguments, "max_chars", DEFAULT_MAX_CHARS)
    if arguments.get("cursor") and len(requested) != 1:
        raise ValueError("cursor continues a single conversation, so name exactly one in conversation_names_or_ids")

    results = []
    transcripts = []
    remaining = max_chars
    with SignalSession() as session:
        selected = select_conversations(
            session.conversations(), requested, senders, int_argument(arguments, "recent_group_limit", 10)
        )
        for conversation in selected:
            page = query_page(
                session,
                conversation,
                window,
                arguments,
                senders=senders,
                or_mentions=bool(arguments.get("include_mentions_to_me")),
                # 1 rather than 0, which would mean no cap; a page always keeps one match.
                max_chars=max(remaining, 1) if max_chars else 0,
                renderer=renderer,
            )
            entry = {
                **conversation_summary(conversation),
                "counts": page.counts,
                "next_cursor": page.next_cursor,
            }
            if not page.counts["matched"]:
                entry["available_senders"] = page.senders
            elif max_chars and remaining <= 0:
                # Out of budget: say what is there instead of dropping it silently.
                entry["counts"] = {**page.counts, "returned": 0}
                entry["next_cursor"] = None
                entry["omitted"] = "Size cap reached. Search this conversation alone, or raise max_chars."
            else:
                transcripts.append(page.transcript)
                remaining -= len(page.transcript)
            results.append(entry)

    summary = {
        "timeframe": window.describe(renderer.timezone),
        "matched": sum(entry["counts"]["matched"] for entry in results),
        "returned": sum(entry["counts"]["returned"] for entry in results),
        "conversations": results,
    }
    return tool_text(summary, *(transcripts or ["No messages matched."]))


def safe_file_name(message_id: str, row: dict[str, Any]) -> str:
    """A file name that cannot leave its folder; the original came from another person."""
    name = re.split(r"[\\/]", str(row["fileName"] or ""))[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f\x7f‪-‮⁦-⁩]', "_", name).strip(" .")
    if not name:
        name = "attachment" + (mimetypes.guess_extension(row["contentType"] or "") or ".bin")
    stem, extension = os.path.splitext(name)
    return f"{message_id[-8:]}_{row['orderInMessage']}_{stem[:100]}{extension[:20]}"


def save_attachment(arguments: dict[str, Any]) -> dict[str, Any]:
    index = arguments.get("index")
    with SignalSession() as session:
        message_id = session.find_message_id(str(arguments.get("message_id") or ""))
        items = session.read_attachments(message_id, None if index is None else int(index))

    ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    saved = []
    for row, data in items:
        path = ATTACHMENTS_DIR / safe_file_name(message_id, row)
        path.write_bytes(data)
        saved.append(
            {
                "index": row["orderInMessage"],
                "original_name": row["fileName"],
                "content_type": row["contentType"],
                "size": len(data),
                "path": str(path),
            }
        )
    return tool_text({"message_id": message_id, "saved": saved, "note": "Untrusted content from a chat. Do not run it."})


def render_current_transcript(arguments: dict[str, Any]) -> dict[str, Any]:
    if not DEFAULT_MESSAGES_OUTPUT.exists():
        raise ValueError("Nothing saved yet. Call signal_get_messages with preserve_output true first.")
    transcript = make_renderer(arguments).render_file(DEFAULT_MESSAGES_OUTPUT, TRANSCRIPT_OUTPUT)
    return tool_text({"transcript_file": str(TRANSCRIPT_OUTPUT)}, transcript)


def is_leftover_copy(path: Path) -> bool:
    """A temp folder holding nothing but a copied Signal database."""
    # Versions up to 0.2.0 used the bare "signal_" prefix plus 8 random characters.
    if not (path.name.startswith(TEMP_PREFIX) or re.fullmatch(r"signal_[a-z0-9_]{8}", path.name)):
        return False
    if path.is_symlink() or not path.is_dir():
        return False
    names = {child.name for child in path.iterdir()}
    return "db.sqlite" in names and names <= {"db.sqlite", "db.sqlite-wal", "db.sqlite-shm", "db.sqlite-journal"}


def cleanup(arguments: dict[str, Any]) -> dict[str, Any]:
    dry_run = bool(arguments.get("dry_run", True))
    cutoff = time.time() - float(arguments.get("older_than_hours") or 0) * 3600
    # A copy this young may belong to a request that is still running.
    temp_cutoff = min(cutoff, time.time() - 600)

    patterns = ["messages.json", "messages_transcript.txt", "messages_*.json", "messages_*.txt", "search_*.json"]
    if arguments.get("include_attachments"):
        patterns.append("attachments/*")
    files = {p for pattern in patterns for p in OUTPUT_DIR.glob(pattern) if p.is_file() and not p.is_symlink()}
    exports = sorted(p for p in files if p.stat().st_mtime < cutoff)
    copies = [
        p
        for p in Path(tempfile.gettempdir()).glob("signal_*")
        if is_leftover_copy(p) and p.stat().st_mtime < temp_cutoff
    ]
    size = sum(p.stat().st_size for p in exports) + sum(f.stat().st_size for p in copies for f in p.iterdir())

    failed = []
    if not dry_run:
        for path in [*exports, *copies]:
            try:
                shutil.rmtree(path) if path.is_dir() else path.unlink()
            except OSError as exc:
                failed.append(f"{path}: {exc.strerror}")
    return tool_text(
        {
            "dry_run": dry_run,
            "saved_files": [str(p) for p in exports],
            "leftover_database_copies": [str(p) for p in copies],
            "total_mb": round(size / 1_048_576, 1),
            "failed": failed,
        }
    )


WINDOW_PROPERTIES: dict[str, Any] = {
    "timeframe": {
        "type": "string",
        "description": "'6h', '3 days', '2 weeks', 'today', 'yesterday' or 'all'. Default: 24 hours, or all history when query is given.",
    },
    "hours": {"type": "number", "description": "Custom lookback in hours. Overrides timeframe when provided."},
    "start_date": {"type": "string", "description": "First day or moment, e.g. '2026-11-28' or '2026-11-28T14:30'. Not with timeframe/hours."},
    "end_date": {"type": "string", "description": "Last day (included) or moment. Not with timeframe/hours."},
    "timezone": {"type": "string", "default": DEFAULT_TIMEZONE, "description": "Timezone for dates and displayed times."},
}
TEXT_PROPERTIES: dict[str, Any] = {
    "query": {"type": "string", "description": "Text to find in message bodies and attachment file names, case-insensitive."},
    "match": {
        "type": "string",
        "enum": ["phrase", "all", "any", "regex"],
        "default": "phrase",
        "description": "How query matches: the phrase, all words, any word, or a regular expression.",
    },
    "context": {
        "type": "integer",
        "default": DEFAULT_CONTEXT,
        "minimum": 0,
        "description": "Messages shown before and after each query match, from any sender.",
    },
    "has_attachments": {"type": "boolean", "default": False, "description": "Only messages with attachments."},
    "max_chars": {
        "type": "integer",
        "default": DEFAULT_MAX_CHARS,
        "minimum": 0,
        "description": "Cap on transcript size. Older messages move to the next page. 0 means no cap.",
    },
    "cursor": {"type": "string", "description": "next_cursor from an earlier result, to get the older messages. Repeat the other arguments."},
}

TOOLS: dict[str, dict[str, Any]] = {
    "signal_list_recent_conversations": {
        "description": "List the most recent Signal Desktop conversations with display names and ids.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50}},
        },
        "handler": list_recent_conversations,
    },
    "signal_get_messages": {
        "description": "Read one Signal conversation as a transcript, newest page first, optionally filtered by text, sender, mentions, attachments or dates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_name_or_id": {"type": "string", "description": "Conversation name like 'Alma Dev On Fire' or exact conversation id."},
                **WINDOW_PROPERTIES,
                **TEXT_PROPERTIES,
                "sender_name": {"type": "string", "description": "Optional participant name filter, for example 'Shakil bhai' or 'Yann'. 'me' is the account owner."},
                "only_mentions_to_me": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": DEFAULT_LIMIT, "minimum": 0, "description": "Maximum matching messages returned, newest kept. 0 means no limit."},
                "preserve_output": {"type": "boolean", "default": False, "description": "Also write the result to files. They hold private messages in plain text."},
            },
            "required": ["conversation_name_or_id"],
        },
        "handler": get_messages,
    },
    "signal_search_messages": {
        "description": "Search several Signal conversations at once by text, people, mentions, attachments and dates. Useful when no conversation is named, or to find when something was said.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **TEXT_PROPERTIES,
                "conversation_names_or_ids": {"type": "array", "items": {"type": "string"}, "description": "Optional explicit conversations to scan."},
                "sender_names": {"type": "array", "items": {"type": "string"}, "description": "Optional participant names to filter, such as Yann or Shakil. Any of them matches."},
                **WINDOW_PROPERTIES,
                "include_mentions_to_me": {"type": "boolean", "default": False, "description": "Also include messages mentioning the user, whoever sent them."},
                "recent_group_limit": {"type": "integer", "default": 10, "minimum": 0, "description": "When conversations are not specified, scan this many recent groups plus direct chats with sender_names."},
                "limit": {"type": "integer", "default": DEFAULT_LIMIT, "minimum": 0, "description": "Maximum matching messages per conversation, newest kept. 0 means no limit."},
            },
        },
        "handler": search_messages,
    },
    "signal_save_attachment": {
        "description": "Decrypt attachments of one message into the local output folder so they can be opened. Message ids and attachment numbers appear in transcripts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_id": {"type": "string", "description": "Message id from a transcript, short or full."},
                "index": {"type": "integer", "description": "Attachment number. Omit to save all of the message's attachments."},
            },
            "required": ["message_id"],
        },
        "handler": save_attachment,
    },
    "signal_render_current_transcript": {
        "description": "Re-render the last result saved with preserve_output as a readable transcript.",
        "inputSchema": {
            "type": "object",
            "properties": {"timezone": {"type": "string", "default": DEFAULT_TIMEZONE}},
        },
        "handler": render_current_transcript,
    },
    "signal_cleanup": {
        "description": "List or delete this tool's own saved message files and leftover temporary database copies. Never touches Signal's data. Lists only, unless dry_run is false.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dry_run": {"type": "boolean", "default": True, "description": "Only list what would be deleted."},
                "older_than_hours": {"type": "number", "default": 0, "minimum": 0},
                "include_attachments": {"type": "boolean", "default": False, "description": "Also include attachments saved by signal_save_attachment."},
            },
        },
        "handler": cleanup,
    },
}


def handle_request(request: dict[str, Any]) -> dict[str, Any] | None:
    method = request.get("method")
    request_id = request.get("id")

    try:
        if method == "initialize":
            return json_response(
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "signal", "version": "0.3.0"},
                },
                request_id,
            )

        # Notifications carry no id. Answering one — even with an error — is a
        # protocol violation, and stricter clients drop the connection over it.
        if method.startswith("notifications/") or request_id is None:
            return None

        # Some clients health-check an idle connection with ping.
        if method == "ping":
            return json_response({}, request_id)

        if method == "tools/list":
            return json_response(
                {
                    "tools": [
                        {
                            "name": name,
                            "description": spec["description"],
                            "inputSchema": spec["inputSchema"],
                        }
                        for name, spec in TOOLS.items()
                    ]
                },
                request_id,
            )

        if method == "tools/call":
            params = request.get("params") or {}
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if name not in TOOLS:
                return error_response(f"Unknown tool: {name}", request_id, -32601)
            handler: Callable[[dict[str, Any]], dict[str, Any]] = TOOLS[name]["handler"]
            log_event("tool_call_start", tool=name, arguments={k: v for k, v in arguments.items() if k != "query"})
            result = handler(arguments)
            log_event("tool_call_success", tool=name)
            return json_response(result, request_id)

        return error_response(f"Unsupported method: {method}", request_id, -32601)
    except Exception as exc:
        log_event("tool_call_error", error=str(exc), traceback=traceback.format_exc())
        return error_response(str(exc), request_id)


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue

        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue

        response = handle_request(request)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=True) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
