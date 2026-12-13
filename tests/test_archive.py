import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


PLUGIN = Path(__file__).resolve().parents[1] / 'plugins' / 'signal-desktop-mcp'
sys.path.insert(0, str(PLUGIN / 'runtime'))


class ArchiveTest(unittest.TestCase):
    def test_roundtrip_import_is_idempotent_and_mcp_is_read_only(self):
        import chat_archive as archive
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            transfer = root / 'test.signal-chat.json'
            db = root / 'archive.sqlite3'
            now = int(time.time() * 1000)
            conversation = {'id': 'desktop-1', 'name': 'Fixture chat', 'type': 'private', 'serviceId': 'peer-1'}
            messages = [
                {'id': 'old-1', 'timestamp': now, 'type': 'incoming', 'body': 'Test ocean keyword', 'sourceServiceId': 'peer-1', 'mentionsMe': True, 'json': {'privateLocalPath': 'not copied'}},
                {'id': 'old-2', 'timestamp': now, 'type': 'incoming', 'body': 'Skip this secret', 'isViewOnce': True},
                {'id': 'old-3', 'timestamp': now, 'type': 'incoming', 'body': 'Skip timed text', 'expireTimer': 60},
            ]
            self.assertEqual(archive.export_bundle(transfer, conversation, messages, {'peer-1': 'Fixture Sender'}), 1)
            self.assertNotIn('not copied', transfer.read_text(encoding='utf-8'))
            self.assertNotIn('Skip timed text', transfer.read_text(encoding='utf-8'))
            with self.assertRaises(FileExistsError):
                archive.export_bundle(transfer, conversation, messages, {})
            env = {**os.environ, 'SIGNAL_MCP_ARCHIVE': str(db), 'SIGNAL_MCP_OUTPUT_DIR': str(root / 'output')}
            imported = subprocess.run([sys.executable, str(PLUGIN / 'runtime' / 'transfer.py'), 'import', str(transfer)],
                                      env=env, capture_output=True, text=True, check=True, timeout=10)
            self.assertIn('Imported 1 new messages.', imported.stdout)
            self.assertEqual(archive.import_bundle(db, transfer), 0)
            if os.name == 'posix':
                self.assertEqual(db.stat().st_mode & 0o777, 0o600)
            requests = [
                {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'signal_search_messages', 'arguments': {'keyword': 'OCEAN'}}},
                {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'signal_get_messages', 'arguments': {'conversation_name_or_id': 'Fixture chat', 'sender_name': 'Fixture Sender'}}},
            ]
            proc = subprocess.run([sys.executable, str(PLUGIN / 'mcp' / 'bootstrap.py')], env=env,
                                  input=''.join(json.dumps(r) + '\n' for r in requests),
                                  capture_output=True, text=True, check=True, timeout=10)
            responses = [json.loads(line) for line in proc.stdout.splitlines()]
            result = json.loads(responses[1]['result']['content'][0]['text'])
            self.assertEqual(result['result_count'], 1)
            self.assertIn('Test ocean keyword', json.dumps(result))
            self.assertNotIn('Skip this secret', json.dumps(responses))
            self.assertIn('Test ocean keyword', json.dumps(responses[2]))
            self.assertFalse((root / 'output').exists())

    def test_malformed_import_rolls_back(self):
        import chat_archive as archive
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'archive.sqlite3'
            transfer = Path(tmp) / 'test.signal-chat.json'
            archive.export_bundle(transfer, {'id': 'demo', 'name': 'Demo'},
                                  [{'id': 'one', 'type': 'incoming', 'timestamp': 123, 'body': 'hello'}], {})
            bundle = json.loads(transfer.read_text(encoding='utf-8'))
            bundle['messages'].append({'id': 'invalid', 'type': 'incoming', 'timestamp': 'not a number'})
            transfer.write_text(json.dumps(bundle), encoding='utf-8')
            with self.assertRaises(ValueError):
                archive.import_bundle(db, transfer)
            self.assertEqual(archive.list_conversations(db), [])

    def test_capture_filters_and_deduplicates_signal_cli_events(self):
        import chat_archive as archive
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'archive.sqlite3'
            message = {'timestamp': 123, 'message': 'hello'}
            event = {'envelope': {'sourceUuid': 'demo', 'dataMessage': message}}
            expired = {'envelope': {'sourceUuid': 'demo', 'dataMessage': {**message, 'timestamp': 456, 'expiresInSeconds': 30}}}
            rejected = {'envelope': {'sourceUuid': 'outside', 'dataMessage': message}}
            unknown_group = {'envelope': {'sourceUuid': 'demo', 'dataMessage': {**message, 'timestamp': 789, 'groupInfo': {'groupName': 'other'}}}}
            archive.capture(db, map(json.dumps, [event, event, expired, rejected, unknown_group]), {'direct:demo'})
            self.assertEqual([c['id'] for c in archive.list_conversations(db)], ['direct:demo'])
            self.assertEqual([m['body'] for m in archive.read_messages(db, 'direct:demo', 0)], ['hello'])

    @unittest.skipUnless(os.name == 'nt', 'Windows DACL')
    def test_windows_bundle_dacl(self):
        import chat_archive as archive
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'test.signal-chat.json'
            archive.export_bundle(path, {'id': 'demo'}, [{'id': 'one', 'type': 'incoming', 'timestamp': 123, 'body': 'hello'}], {})
            check = """
            $ErrorActionPreference = 'Stop'
            $acl = Get-Acl -LiteralPath $env:SIGNAL_TEST_FILE
            $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
            $rules = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]) |
                ForEach-Object { $_.IdentityReference.Value })
            @{ protected = $acl.AreAccessRulesProtected; sid = $sid; rules = $rules; sddl = $acl.Sddl } | ConvertTo-Json -Compress
            """
            result = subprocess.check_output(['pwsh.exe', '-NoProfile', '-NonInteractive', '-Command', check],
                                             env={**os.environ, 'SIGNAL_TEST_FILE': str(path)}, timeout=20)
            acl = json.loads(result)
            self.assertTrue(acl['protected'], acl)
            self.assertEqual(acl['rules'], [acl['sid']], acl)


if __name__ == '__main__':
    unittest.main()
