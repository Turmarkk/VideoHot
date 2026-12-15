"""Tests for starred accounts pinning, wx busy retry, media streaming, clear-error, and 1-click setup."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parent))
import accounts
import env_setup
import media_store
import server


class UxPolishBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / 'library.sqlite3'
        self.enterContext(mock.patch.object(accounts, 'DB', self.db_path))
        self.enterContext(mock.patch.dict(accounts.JOBS, {}, clear=True))
        app = Flask(__name__)
        accounts.register(app, lambda: {}, SimpleNamespace(VAULT=self.root / 'vault', LIBRARY_SUBDIR='视频拆解库'), None, None)
        self.client = app.test_client()

    def test_star_account_pins_to_top_and_clear_error(self):
        a1 = self.client.post('/api/library/accounts', json={'platform': 'channels', 'remote_id': 'u1', 'name': '甲账号'}).get_json()['id']
        a2 = self.client.post('/api/library/accounts', json={'platform': 'channels', 'remote_id': 'u2', 'name': '乙账号'}).get_json()['id']
        # Default order: newest (a2) first
        items = self.client.get('/api/library/accounts').get_json()['items']
        self.assertEqual([x['id'] for x in items], [a2, a1])
        self.assertFalse(items[0]['starred'])

        # Star a1 -> pins to top
        res = self.client.post(f'/api/library/accounts/{a1}/star', json={'starred': True}).get_json()
        self.assertTrue(res['starred'])
        items2 = self.client.get('/api/library/accounts').get_json()['items']
        self.assertEqual([x['id'] for x in items2], [a1, a2])
        self.assertTrue(items2[0]['starred'])

        # Clear stale error
        with accounts.connect() as db:
            db.execute("UPDATE accounts SET error='旧错误' WHERE id=?", (a1,))
        self.assertEqual(self.client.post(f'/api/library/accounts/{a1}/clear-error').status_code, 200)
        items3 = self.client.get('/api/library/accounts').get_json()['items']
        self.assertEqual(items3[0]['error'], '')

    def test_wx_busy_when_client_connected_raises_rate_limit_for_retry(self):
        resp_503 = SimpleNamespace(status_code=503, json=lambda: {'message': 'busy'})
        patcher = mock.patch('wx_mac.is_mac', return_value=False)
        patcher.start(); self.addCleanup(patcher.stop)
        with mock.patch.object(accounts.requests, 'get', return_value=resp_503), \
             mock.patch.object(accounts, '_wx_ready_clients', return_value=1):
            with self.assertRaises(accounts.FeedRateLimit):
                accounts.wx('/api/channels/contact/feed/list', {'username': 'u1'})

    def test_stream_work_media_returns_bytes(self):
        a1 = self.client.post('/api/library/accounts', json={'platform': 'channels', 'remote_id': 'u1', 'name': '甲账号'}).get_json()['id']
        clip = self.root / 'clip.mp4'
        clip.write_bytes(b'ftypmp42demo')
        with accounts.connect() as db:
            db.execute(
                'INSERT INTO works(account_id,id,position,data) VALUES(?,?,?,?)',
                (a1, 'w1', 0, json.dumps({'id': 'w1', 'title': 't1', 'is_video': True})),
            )
        accounts.save_content(a1, 'w1', media_path=str(clip))
        r = self.client.get(f'/api/library/accounts/{a1}/works/w1/media')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, b'ftypmp42demo')
        r.close()

    def test_one_click_setup_vault_endpoint(self):
        target_vault = self.root / 'new_obsidian_vault'
        client = server.app.test_client()
        with mock.patch.object(server.notes, 'VAULT', target_vault):
            res = client.post('/api/setup/run', json={'targets': ['vault']})
            self.assertEqual(res.status_code, 200)
            for _ in range(60):
                st = client.get('/api/setup/status').get_json()
                if not st['running']:
                    break
                time.sleep(0.05)
        self.assertTrue(target_vault.is_dir())
        self.assertTrue(st['results']['vault']['ok'])


if __name__ == '__main__':
    unittest.main()
