"""Export selected Windows Desktop chats, import them, or capture opted-in CLI events."""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timezone
from pathlib import Path
import sys

from archive_backend import ARCHIVE
from chat_archive import capture, export_bundle, import_bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    export = commands.add_parser('export', help='Export one locally synced Windows chat')
    export.add_argument('--conversation', required=True, help='Exact chat name or ID')
    export.add_argument('--days', type=int, default=30)
    export.add_argument('--before', type=date.fromisoformat, metavar='YYYY-MM-DD', help='Exclusive end date at midnight UTC')
    export.add_argument('--output', type=Path, required=True)
    restore = commands.add_parser('import', help='Import a bundle into the private local archive')
    restore.add_argument('bundle', type=Path)
    ingest = commands.add_parser('capture', help='Read signal-cli JSON events from stdin')
    ingest.add_argument('--allow', required=True, action='append', metavar='CHAT_ID')
    args = parser.parse_args()
    try:
        if args.command == 'import':
            print(f'Imported {import_bundle(ARCHIVE, args.bundle)} new messages.')
        elif args.command == 'capture':
            capture(ARCHIVE, sys.stdin, set(args.allow))
        else:
            if sys.platform != 'win32':
                parser.error('Desktop export must run on the linked Windows laptop')
            if not 1 <= args.days <= 36500:
                parser.error('--days must be between 1 and 36500')
            from signal_messages import TimeFrame, display_name, fetch_messages, get_conversations, get_participant_map

            chats = get_conversations()
            matches = [c for c in chats if c['id'] == args.conversation] or [
                c for c in chats if display_name(c).casefold() == args.conversation.casefold()]
            if len(matches) != 1:
                parser.error('Expected one matching chat; use an exact conversation ID if ambiguous')
            chat = matches[0]
            end = datetime.combine(args.before, time.min, timezone.utc) if args.before else None
            rows = fetch_messages(chat['id'], TimeFrame(f'{args.days} days', args.days * 24, end))
            ids = {row['sourceServiceId'] for row in rows if row.get('sourceServiceId')}
            print(f'Exported {export_bundle(args.output, chat, rows, get_participant_map(ids))} messages.')
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Transfer failed: {exc}\n')


if __name__ == '__main__':
    main()
