from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

from chat_archive import list_conversations, read_messages
from message_transcript import DEFAULT_OUTPUT_DIR

DEFAULT_MESSAGES_OUTPUT = DEFAULT_OUTPUT_DIR / 'messages.json'
ARCHIVE = Path(os.environ.get('SIGNAL_MCP_ARCHIVE') or DEFAULT_OUTPUT_DIR / 'archive.sqlite3').expanduser()


@dataclass(frozen=True)
class TimeFrame:
    label: str
    hours: float


def display_name(conversation):
    keys = ('name', 'profileFullName', 'profileName', 'e164', 'serviceId', 'groupId', 'id')
    return next((str(conversation[k]) for k in keys if conversation.get(k)), 'Unknown conversation')


def get_conversations():
    return list_conversations(ARCHIVE)


def fetch_messages(conversation_id, timeframe):
    cutoff = datetime.now(timezone.utc) - timedelta(hours=timeframe.hours)
    return read_messages(ARCHIVE, conversation_id, int(cutoff.timestamp() * 1000))


def export_messages(conversation, timeframe, messages, _output_path):
    return {'conversation': conversation, 'messages': messages, 'message_count': len(messages),
            'participants': {m['sourceServiceId']: m['archive_sender_name'] for m in messages
                             if m.get('sourceServiceId') and m.get('archive_sender_name')},
            'timeframe': {'label': timeframe.label, 'hours': timeframe.hours}}
