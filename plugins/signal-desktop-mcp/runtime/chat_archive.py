"""Private, text-only archive for explicitly imported or captured Signal chats."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

FORMAT = 'signal-desktop-mcp/chat-v1'
MAX_BUNDLE_BYTES = 64 * 1024 * 1024


def private_file(path: Path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb')


def protect_windows_export(path):
    system32 = Path(os.environ['SystemRoot']) / 'System32'
    try:
        identity = subprocess.check_output([str(system32 / 'whoami.exe'), '/user', '/fo', 'csv', '/nh'])
        sid = re.search(rb'"(S-1-(?:[0-9]+-)*[0-9]+)"', identity)
        if not sid:
            raise OSError('Could not identify the exporting Windows user')
        # The file is still empty. Do not put chat data in it until its DACL is private.
        command = [str(system32 / 'icacls.exe'), str(path.absolute())]
        # Some Windows hosts add these two as explicit default ACEs.
        for args in (['/grant:r', '*' + sid[1].decode('ascii') + ':F'], ['/inheritance:r'],
                     ['/remove:g', '*S-1-5-18', '*S-1-5-32-544']):
            subprocess.run(command + args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.SubprocessError as exc:
        raise OSError('Could not restrict Windows permissions; export stopped') from exc


def text(value, label, limit=1024, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError(f'Invalid {label}')
    return value


def conversation_record(c):
    if not isinstance(c, dict):
        raise ValueError('Invalid conversation')
    result = {key: text(c.get(key), key, required=key == 'id')
              for key in ('id', 'name', 'type', 'profileName', 'profileFullName', 'e164', 'serviceId', 'groupId')}
    if result['groupId']:
        result['id'] = 'group:' + result['groupId']
    elif result['serviceId']:
        result['id'] = 'direct:' + result['serviceId'].lower()
    elif result['e164']:
        result['id'] = 'direct:' + result['e164']
    return result


def message_record(m):
    if not isinstance(m, dict):
        raise ValueError('Invalid message')
    payload = m.get('json') if isinstance(m.get('json'), dict) else {}
    if any(m.get(k) or payload.get(k) for k in ('isViewOnce', 'viewOnce', 'isErased', 'deletedForEveryone',
                                               'expires_at', 'expireTimer', 'expiresInSeconds', 'expirationStartTimestamp')):
        return None
    if m.get('type') not in ('incoming', 'outgoing'):
        return None
    ts = m.get('timestamp') or m.get('sent_at') or m.get('received_at_ms')
    if type(ts) is not int or not 0 < ts <= 253402214400000:
        raise ValueError('Invalid message timestamp')
    result = {key: text(m.get(key), key, limit=1024 * 1024 if key == 'body' else 1024, required=key == 'id')
              for key in ('id', 'body', 'source', 'sourceServiceId')}
    result.update(type=m['type'], timestamp=ts)
    result.update({key: bool(m.get(key)) for key in ('mentionsMe', 'hasAttachments', 'hasFileAttachments', 'hasVisualMediaAttachments')})
    return result


def export_bundle(path, conversation, messages, participants):
    rows = [row for item in messages if (row := message_record(item)) is not None]
    senders = {row['sourceServiceId'] for row in rows if row['sourceServiceId']}
    bundle = {'format': FORMAT, 'conversation': conversation_record(conversation), 'messages': rows,
              'participants': {s: text(participants[s], 'participant') for s in senders if participants.get(s)}}
    data = json.dumps(bundle, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if len(data) > MAX_BUNDLE_BYTES:
        raise ValueError('Export too large; select a shorter timeframe')
    file = private_file(path)
    try:
        with file:
            if os.name == 'nt':
                protect_windows_export(path)
            file.write(data)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return len(rows)


def writer(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        private_file(path).close()
    except FileExistsError:
        pass
    if path.is_symlink() or not path.is_file() or (os.name == 'posix' and path.stat().st_mode & 0o077):
        raise ValueError('Archive must be a private regular file (chmod 600 on Linux)')
    db = sqlite3.connect(path)
    try:
        db.executescript('''
            CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS messages (
                chat TEXT NOT NULL, origin TEXT NOT NULL, id TEXT NOT NULL, ts INTEGER NOT NULL,
                sender_name TEXT, payload TEXT NOT NULL, PRIMARY KEY (chat, origin, id)
            );
            CREATE INDEX IF NOT EXISTS messages_chat_time ON messages(chat, ts);
        ''')
    except BaseException:
        db.close()
        raise
    return db


def store(db, conversation, message, name, origin):
    chat_id = conversation['id']
    db.execute('INSERT OR IGNORE INTO chats VALUES (?, ?)', (chat_id, json.dumps(conversation)))
    return db.execute('INSERT OR IGNORE INTO messages VALUES (?, ?, ?, ?, ?, ?)',
                      (chat_id, origin, message['id'], message['timestamp'], name, json.dumps(message))).rowcount


def import_bundle(path, bundle_path):
    with bundle_path.open('rb') as file:
        data = file.read(MAX_BUNDLE_BYTES + 1)
    if len(data) > MAX_BUNDLE_BYTES:
        raise ValueError('Transfer bundle exceeds 64 MiB')
    bundle = json.loads(data)
    if not isinstance(bundle, dict) or bundle.get('format') != FORMAT:
        raise ValueError('Unsupported chat bundle format')
    if not isinstance(bundle.get('messages'), list) or not isinstance(bundle.get('participants'), dict):
        raise ValueError('Invalid chat bundle')
    chat = conversation_record(bundle.get('conversation'))
    with closing(writer(path)) as db, db:
        count = 0
        for item in bundle['messages']:
            row = message_record(item)
            if row is not None:
                name = text(bundle['participants'].get(row['sourceServiceId']), 'participant')
                count += store(db, chat, row, name, 'desktop')
    return count


def reader(path):
    return sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True)


def list_conversations(path):
    if not path.exists():
        return []
    with closing(reader(path)) as db:
        rows = db.execute('''SELECT chats.payload, MAX(messages.ts) AS active
                             FROM chats JOIN messages ON chats.id = messages.chat
                             GROUP BY chats.id ORDER BY active DESC, chats.id''').fetchall()
    return [dict(json.loads(payload), active_at=active) for payload, active in rows]


def read_messages(path, chat_id, since):
    with closing(reader(path)) as db:
        rows = db.execute('SELECT payload, sender_name FROM messages WHERE chat = ? AND ts >= ? ORDER BY ts, origin, id',
                          (chat_id, since)).fetchall()
    return [dict(json.loads(payload), archive_sender_name=name) for payload, name in rows]


def normalize_event(event, allowed):
    params = event.get('params') or event
    event = params.get('result') or params
    envelope = event.get('envelope') or {}
    sent = (envelope.get('syncMessage') or {}).get('sentMessage')
    data = sent or envelope.get('dataMessage')
    if not data or data.get('remoteDelete') or data.get('editMessage'):
        return None
    group = data.get('groupInfo') or {}
    source_id = envelope.get('sourceUuid') or envelope.get('sourceNumber') or envelope.get('source')
    peer_uuid = data.get('destinationUuid') if sent else envelope.get('sourceUuid')
    peer_number = (data.get('destinationNumber') or data.get('destination')) if sent else (envelope.get('sourceNumber') or envelope.get('source'))
    group_id = group.get('groupId')
    if group and not group_id:
        return None
    peer = group_id or peer_uuid or peer_number
    if not peer:
        return None
    chat_id = ('group:' if group_id else 'direct:') + (peer if group_id else peer.lower())
    if chat_id not in allowed:
        return None
    body = data.get('message')
    if not body and not data.get('attachments'):
        return None
    ts = data.get('timestamp') or envelope.get('timestamp')
    key = hashlib.sha256(json.dumps([source_id, ts, bool(sent)]).encode()).hexdigest()
    chat = conversation_record({'id': chat_id, 'type': 'group' if group_id else 'private', 'serviceId': None if group_id else peer_uuid,
                                'e164': None if group_id else peer_number, 'groupId': group_id,
                                'name': group.get('groupName') if group_id else (None if sent else envelope.get('sourceName'))})
    account = event.get('account')
    mentions_me = bool(account and any(account in (mention.get('uuid'), mention.get('number'))
                                      for mention in data.get('mentions', []) if isinstance(mention, dict)))
    message = message_record({'id': key, 'type': 'outgoing' if sent else 'incoming', 'timestamp': ts, 'body': body,
                              'sourceServiceId': source_id, 'source': envelope.get('sourceName') or source_id,
                              'mentionsMe': mentions_me, 'hasAttachments': bool(data.get('attachments')), 'json': data})
    return (chat, message, text(envelope.get('sourceName'), 'sender')) if message is not None else None


def capture(path, lines, allowed):
    if not allowed:
        raise ValueError('At least one explicit conversation ID is required')
    with closing(writer(path)) as db:
        for line in lines:
            record = normalize_event(json.loads(line), allowed)
            if record is not None:
                with db:
                    store(db, *record, 'signal-cli')
