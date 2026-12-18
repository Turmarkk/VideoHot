"""WeChat 4.2+ native Channels (handleFinder) detection, one-click switch, and connection hints."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wechat_finder

NATIVE = ('{\n  "version": 15,\n  "featureSwitch": {\n    "handleFinder": true,\n'
          '    "handleFinderLive": false\n  },\n  "extra": {"keep": [1, 2]}\n}\n')


def write_config(root: Path, user: str, text: str, *, bom=False) -> Path:
    path = (root / user / 'xworker' / 'liteapp' / 'local' / 'packages' / 'ilinkres_x'
            / 'engineConfig' / '15' / 'dist' / 'engineConfig.json')
    path.parent.mkdir(parents=True)
    path.write_bytes((b'\xef\xbb\xbf' if bom else b'') + text.encode('utf-8'))
    return path


class WeChatFinderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        wechat_finder._cache['value'] = None

    def tearDown(self):
        wechat_finder._cache['value'] = None
        self.tmp.cleanup()

    def test_status_reports_native_web_and_unknown(self):
        self.assertEqual(wechat_finder.finder_status(self.root, use_cache=False)['mode'], 'unknown')
        write_config(self.root, 'b', NATIVE.replace('"handleFinder": true', '"handleFinder": false'))
        self.assertEqual(wechat_finder.finder_status(self.root, use_cache=False)['mode'], 'web')
        native = write_config(self.root, 'a', NATIVE)
        status = wechat_finder.finder_status(self.root, use_cache=False)
        self.assertEqual(status['mode'], 'native')
        self.assertEqual(status['configs'], 2)
        self.assertEqual(status['native_configs'], [str(native)])

    def test_switch_backs_up_and_only_flips_the_switch(self):
        path = write_config(self.root, 'a', NATIVE, bom=True)
        original = path.read_bytes()
        result = wechat_finder.switch_to_web(self.root, wechat_running=False)
        self.assertEqual(result['changed'], [str(path)])
        self.assertEqual(result['mode'], 'web')
        patched = path.read_bytes()
        self.assertTrue(patched.startswith(b'\xef\xbb\xbf'))
        self.assertEqual(patched, original.replace(b'"handleFinder": true', b'"handleFinder": false'))
        backup = path.with_name(path.name + wechat_finder.BACKUP_SUFFIX)
        self.assertEqual(backup.read_bytes(), original)

        path.write_bytes(original)
        wechat_finder.switch_to_web(self.root, wechat_running=False)
        self.assertEqual(backup.read_bytes(), original, 'the first backup must never be overwritten')

    def test_switch_refuses_while_wechat_runs(self):
        path = write_config(self.root, 'a', NATIVE)
        with self.assertRaises(wechat_finder.WeChatRunning):
            wechat_finder.switch_to_web(self.root, wechat_running=True)
        for detected in (True, None):
            with mock.patch.object(wechat_finder, 'personal_wechat_running', return_value=detected), \
                 self.assertRaises(wechat_finder.WeChatRunning):
                wechat_finder.switch_to_web(self.root)
        self.assertEqual(path.read_text(encoding='utf-8'), NATIVE)

    def test_switch_skips_ambiguous_config(self):
        text = NATIVE.replace('"extra": {"keep": [1, 2]}', '"extra": {"handleFinder": true}')
        path = write_config(self.root, 'a', text)
        result = wechat_finder.switch_to_web(self.root, wechat_running=False)
        self.assertEqual(result['changed'], [])
        self.assertEqual(len(result['failed']), 1)
        self.assertEqual(path.read_text(encoding='utf-8'), text)
        self.assertFalse(path.with_name(path.name + wechat_finder.BACKUP_SUFFIX).exists())

    def test_macos_config_root_uses_wechat_container(self):
        with mock.patch.object(wechat_finder.sys, 'platform', 'darwin'):
            root = wechat_finder.config_root()
        self.assertEqual(root, Path.home() / wechat_finder._MAC_CONFIG_ROOT)
        self.assertEqual(root.parts[-3:], ('app_data', 'radium', 'users'))

    def test_macos_personal_wechat_running_uses_pgrep(self):
        with mock.patch.object(wechat_finder.sys, 'platform', 'darwin'):
            running = mock.Mock(returncode=0)
            stopped = mock.Mock(returncode=1)
            with mock.patch('wechat_finder.subprocess.run', side_effect=[stopped, running]) as run:
                self.assertTrue(wechat_finder.personal_wechat_running())
            self.assertEqual([c.args[0] for c in run.call_args_list],
                             [['/usr/bin/pgrep', '-x', 'WeChat'], ['/usr/bin/pgrep', '-x', 'WeChatAppEx']])
            with mock.patch('wechat_finder.subprocess.run', side_effect=[stopped, stopped]):
                self.assertFalse(wechat_finder.personal_wechat_running())
            with mock.patch('wechat_finder.subprocess.run', side_effect=OSError):
                self.assertIsNone(wechat_finder.personal_wechat_running())


class FinderConnectionHintTests(unittest.TestCase):
    def probe(self, client_list, finder):
        from providers import channels
        resp = mock.Mock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {'data': {'client_list': client_list, 'search_ready_clients': 0,
                                           'runtime': {'injection': {'started': True}}}}
        with mock.patch.object(channels, '_is_local_port_open', return_value=True), \
             mock.patch.object(channels, 'is_wechat_running', return_value=True), \
             mock.patch.object(channels.requests, 'get', return_value=resp), \
             mock.patch.object(channels, 'native_finder_status', return_value=finder):
            return channels.probe_channels_status({'wx_api': 'http://127.0.0.1:2026'}, timeout=0.5)

    def test_never_connected_native_finder_explains_and_offers_fix(self):
        res = self.probe([], {'mode': 'native', 'configs': 1, 'native_configs': ['x'], 'wechat_running': True})
        self.assertEqual(res['health_item']['action'], 'fix-finder')
        self.assertIn('退出微信', res['message'])
        self.assertEqual(res['health_item']['connection_message'], res['message'])
        self.assertTrue(res['finder'])

    def test_stale_page_or_web_mode_keeps_previous_hints(self):
        finder = {'mode': 'native', 'configs': 1, 'native_configs': ['x'], 'wechat_running': True}
        stale = self.probe([{'id': 'c1', 'fresh': False}], finder)
        self.assertIn('关闭或休眠', stale['health_item']['summary'])
        self.assertIsNone(stale['finder'])
        waiting = self.probe([], None)
        self.assertNotIn('action', waiting['health_item'])
        self.assertIn('等待电脑微信打开视频号窗口', waiting['health_item']['summary'])

    def test_finder_fix_api(self):
        import server
        client = server.app.test_client()
        with mock.patch.object(wechat_finder, 'switch_to_web',
                               side_effect=wechat_finder.WeChatRunning(wechat_finder.WECHAT_RUNNING_MESSAGE)):
            res = client.post('/api/library/channels/finder-fix', json={})
            self.assertEqual(res.status_code, 409)
            self.assertFalse(res.get_json()['ok'])
            self.assertIn('退出微信', res.get_json()['error'])
        done = {'mode': 'web', 'configs': 1, 'native_configs': [], 'changed': ['x'], 'failed': []}
        with mock.patch.object(wechat_finder, 'switch_to_web', return_value=done):
            body = client.post('/api/library/channels/finder-fix', json={}).get_json()
            self.assertTrue(body['ok'])
            self.assertIn('已切换 1 份', body['message'])

    def test_runtime_config_enables_web_finder_mode(self):
        import accounts
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(accounts.app_paths, 'is_frozen', return_value=True), \
             mock.patch.object(accounts.app_paths, 'data_dir', return_value=Path(tmp)), \
             mock.patch.object(accounts.app_paths, 'wx_downloads_dir', return_value=Path(tmp) / 'dl'):
            text = accounts._ensure_wx_runtime_config(Path(tmp) / 'wx_channel.exe').read_text(encoding='utf-8')
        self.assertIn('finder_mode: web\n', text)


if __name__ == '__main__':
    unittest.main()
