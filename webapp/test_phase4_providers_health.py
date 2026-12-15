"""Phase 4 tests: PlatformProvider registry, /api/health wizard, and /ui/js/ ES module security."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import providers
import server
from providers.base import PlatformProvider


class _MockCustomProvider(PlatformProvider):
    platform = 'demo_xhs'
    label = '小红书（插件示例）'

    def check_health(self, cfg: dict) -> dict:
        return {'key': 'demo_xhs', 'label': self.label, 'status': 'ok', 'summary': '插件就绪', 'hint': ''}

    def fetch_works(self, account, cfg, mode, known_ids, max_pages, on_page):
        on_page([{'id': 'x1', 'desc': 'demo'}])
        return {'exhausted': True, 'pages': 1}

    def extract_media_candidates(self, item, cfg):
        return {'captions': [], 'audio': [], 'video': ['https://example.com/v.mp4'], 'low_spec': None}


class PhaseFourTests(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()

    def test_builtin_providers_registered(self):
        names = [p.platform for p in providers.list_providers()]
        self.assertIn('douyin', names)
        self.assertIn('channels', names)

        dy = providers.get_provider('douyin')
        ch = providers.get_provider('channels')
        self.assertEqual(dy.label, '抖音')
        self.assertEqual(ch.label, '微信视频号')

        dy_media = dy.extract_media_candidates({
            'raw': {'video': {'bit_rate': [
                {'bit_rate': 900000, 'data_size': 4000000, 'play_addr': {'url_list': ['https://v.douyinvod.com/a.mp4']}},
                {'bit_rate': 300000, 'data_size': 1200000, 'play_addr': {'url_list': ['https://v.douyinvod.com/low.mp4']}},
            ]}}
        }, {})
        self.assertEqual(dy_media['video'][0], 'https://v.douyinvod.com/low.mp4')

        ch_media = ch.extract_media_candidates({
            'raw': {'objectDesc': {'media': [{'spec': [
                {'fileFormat': 'xWT111', 'bitRate': 1800000},
                {'fileFormat': 'xWT158', 'bitRate': 400000},
            ]}]}}
        }, {})
        self.assertEqual(ch_media['low_spec']['fileFormat'], 'xWT158')

    def test_custom_provider_plugin_registration(self):
        plugin = _MockCustomProvider()
        with mock.patch.dict(providers._REGISTRY, dict(providers._REGISTRY), clear=True):
            providers.register_provider(plugin)
            got = providers.get_provider('demo_xhs')
            self.assertIs(got, plugin)
            self.assertEqual(got.check_health({})['status'], 'ok')
            seen = []
            res = got.fetch_works({'id': 'a'}, {}, 'incremental', set(), 1, lambda b: seen.extend(b) or False)
            self.assertTrue(res['exhausted'])
            self.assertEqual(len(seen), 1)

    def test_api_health_returns_all_six_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(server.notes, 'VAULT', Path(tmp)), \
             mock.patch.object(providers.get_provider('channels'), 'check_health', return_value={
                 'key': 'channels', 'label': '微信视频号助手', 'status': 'warn', 'summary': '未连接', 'hint': ''
             }):
            res = self.client.get('/api/health')
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data['ok'])
            keys = [it['key'] for it in data['items']]
            for required in ('ffmpeg', 'asr', 'douyin', 'channels', 'llm', 'vault'):
                self.assertIn(required, keys)
            self.assertEqual(data['total_count'], len(data['items']))
            self.assertIn('providers', data)
            self.assertGreaterEqual(len(data['providers']), 2)

    def test_ui_js_module_whitelist_and_traversal_blocked(self):
        html = self.client.get('/').text
        self.assertIn('<script type="module" src="/ui/js/app.js"></script>', html)
        for mod in ('app.js', 'api.js', 'health.js', 'jobs.js', 'accounts_crud.js', 'reader.js'):
            r = self.client.get('/ui/js/' + mod)
            self.assertEqual(r.status_code, 200, f'Expected 200 for /ui/js/{mod}')
            self.assertIn('javascript', r.content_type)
        for blocked in ('../config.json', '..%2fconfig.json', 'accounts.sqlite3', 'unknown.js', 'server.py'):
            r = self.client.get('/ui/js/' + blocked)
            self.assertEqual(r.status_code, 404, f'Expected 404 for /ui/js/{blocked}')

    def test_probe_channels_status_fast_and_consistent(self):
        import time
        from providers.channels import probe_channels_status
        # This test pins the Windows wx_channel contract.
        patcher = mock.patch('wx_mac.is_mac', return_value=False)
        patcher.start(); self.addCleanup(patcher.stop)

        # 1) Closed port + WeChat not running: fast non-blocking return
        with mock.patch('providers.channels._is_local_port_open', return_value=False), \
             mock.patch('providers.channels.is_wechat_running', return_value=False):
            t0 = time.monotonic()
            res = probe_channels_status({'wx_api': 'http://127.0.0.1:2026'}, timeout=0.5)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.5)
            self.assertFalse(res['listening'])
            self.assertEqual(res['search_ready_clients'], 0)
            self.assertEqual(res['health_item']['status'], 'warn')
            self.assertIn('未检测到电脑微信运行', res['health_item']['summary'])
            self.assertEqual(res['health_item']['connection_message'], res['message'])

        # 2) Live WeChat Channels page: top health_item & bottom message stay in lockstep
        fake_resp = mock.Mock()
        fake_resp.raise_for_status.return_value = None
        fake_resp.json.return_value = {
            'data': {
                'client_list': [{'id': 'c1', 'fresh': True}],
                'search_ready_clients': 1,
                'runtime': {'injection': {'started': True}},
            }
        }
        with mock.patch('providers.channels._is_local_port_open', return_value=True), \
             mock.patch('providers.channels.is_wechat_running', return_value=True), \
             mock.patch('providers.channels.requests.get', return_value=fake_resp):
            res = probe_channels_status({'wx_api': 'http://127.0.0.1:2026'}, timeout=0.5)
            self.assertTrue(res['listening'])
            self.assertEqual(res['live_clients'], 1)
            self.assertEqual(res['search_ready_clients'], 1)
            self.assertEqual(res['health_item']['status'], 'ok')
            self.assertEqual(res['health_item']['summary'], '视频号已连接（1 个活跃页面）')
            self.assertEqual(res['message'], '视频号已连接（1 个活跃页面），可以搜索账号')
            self.assertEqual(res['health_item']['connection_message'], res['message'])

        # 3) Stale Channels window
        stale_resp = mock.Mock()
        stale_resp.raise_for_status.return_value = None
        stale_resp.json.return_value = {
            'data': {
                'client_list': [{'id': 'c1', 'fresh': False}],
                'search_ready_clients': 0,
                'runtime': {'injection': {'started': True}},
            }
        }
        with mock.patch('providers.channels._is_local_port_open', return_value=True), \
             mock.patch('providers.channels.is_wechat_running', return_value=True), \
             mock.patch('providers.channels.requests.get', return_value=stale_resp):
            res = probe_channels_status({'wx_api': 'http://127.0.0.1:2026'}, timeout=0.5)
            self.assertEqual(res['health_item']['status'], 'warn')
            self.assertIn('关闭或休眠', res['health_item']['summary'])

    def test_api_library_connection_returns_health_item_without_blocking(self):
        import accounts
        # Pins the Windows-probe contract; macOS routes probe_channels_status to wx_mac.
        patcher = mock.patch('wx_mac.is_mac', return_value=False)
        patcher.start(); self.addCleanup(patcher.stop)

        with mock.patch('providers.channels._is_local_port_open', return_value=False), \
             mock.patch('providers.channels.is_wechat_running', return_value=False), \
             mock.patch.object(accounts, 'ensure_wx_helper') as m_ensure:
            res = self.client.get('/api/library/connection')
            self.assertEqual(res.status_code, 200)
            payload = res.get_json()
            self.assertTrue(payload['ok'])
            data = payload['data']
            self.assertFalse(data['listening'])
            self.assertFalse(data['starting'])
            self.assertEqual(data['health_item']['key'], 'channels')
            self.assertEqual(data['health_item']['status'], 'warn')
            m_ensure.assert_not_called()

        with mock.patch('providers.channels._is_local_port_open', return_value=False), \
             mock.patch('providers.channels.is_wechat_running', return_value=True), \
             mock.patch.object(accounts, 'trigger_wx_helper_async', return_value=True) as m_trigger:
            res = self.client.get('/api/library/connection?start=1')
            self.assertEqual(res.status_code, 200)
            data = res.get_json()['data']
            self.assertTrue(data['starting'])
            self.assertIn('正在启动视频号助手', data['health_item']['summary'])
            m_trigger.assert_called_once_with(force=True)

    def test_douyin_health_copy_removes_raw_f2_jargon(self):
        dy = providers.get_provider('douyin')
        for has_rt in (True, False):
            for cookie in ('', 'sessionid=demo'):
                with mock.patch.object(dy, 'runtime_path', return_value=Path(__file__ if has_rt else '__missing_rt__')):
                    item = dy.check_health({'douyin_cookie': cookie})
                    self.assertEqual(item['label'], '抖音主页同步')
                    for field in ('label', 'summary', 'hint'):
                        self.assertNotIn('F2', str(item.get(field) or ''))

    def test_local_asr_silent_video_friendly_error(self):
        import local_asr

        fake_proc = mock.Mock(returncode=1, stdout='', stderr='[out#0/wav] Output file does not contain any stream')
        with mock.patch.object(local_asr.subprocess, 'run', return_value=fake_proc):
            with self.assertRaises(ValueError) as ctx:
                local_asr.run(['ffmpeg', '-i', 'silent.mp4', 'speech.wav'])
            self.assertIn('不含音轨', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
