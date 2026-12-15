import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import accounts
import wx_mac


def resp(body, status=200):
    return SimpleNamespace(status_code=status, json=lambda: body, content=b'{}')


CFG = {'wx_api': 'http://127.0.0.1:2026', 'wx_token': ''}


class WxMacTranslateTests(unittest.TestCase):
    def test_translate_get_shapes(self):
        self.assertEqual(
            wx_mac._translate_get('/api/channels/feed/search', {'keyword': '历史', 'next_marker': 'm1'}),
            ('/api/channels/contact/search', {'keyword': '历史', 'next_marker': 'm1'}),
        )
        self.assertEqual(
            wx_mac._translate_get('/api/channels/contact/feed/list', {'username': 'u@finder', 'next_marker': 'n'}),
            ('/api/channels/contact/feed/list', {'username': 'u@finder', 'next_marker': 'n'}),
        )
        self.assertEqual(
            wx_mac._translate_get('/api/channels/feed/profile', {'object_id': '123', 'nonce_id': 'ns'}),
            ('/api/channels/feed/profile', {'oid': '123', 'nid': 'ns'}),
        )
        self.assertEqual(
            wx_mac._translate_get('/api/channels/feed/profile', {'url': 'https://weixin.qq.com/sph/abc'}),
            ('/api/channels/parse_sph', {'url': 'https://weixin.qq.com/sph/abc'}),
        )
        self.assertEqual(
            wx_mac._translate_get('/api/channels/shared_feed/profile', {'url': 'https://weixin.qq.com/sph/abc'}),
            ('/api/channels/parse_sph', {'url': 'https://weixin.qq.com/sph/abc'}),
        )

    def test_unwrap_engine_envelopes_and_errors(self):
        self.assertEqual(
            wx_mac._unwrap(resp({'code': 0, 'data': {'errCode': 0, 'errMsg': '', 'data': {'object': {'id': '1'}}, 'payload': {'scene': 146}}})),
            {'object': {'id': '1'}},
        )
        with self.assertRaises(wx_mac.NotConnected):
            wx_mac._unwrap(resp({'code': 400, 'msg': 'please initialize the client socket connection first'}))
        with self.assertRaises(wx_mac.RateLimited):
            wx_mac._unwrap(resp({'code': 429, 'msg': '请求过于频繁'}))
        with self.assertRaises(wx_mac.RateLimited):
            wx_mac._unwrap(resp({'code': 500, 'msg': 'request timed out'}))
        with self.assertRaises(wx_mac.NotConnected):
            wx_mac._unwrap(resp({'msg': 'busy'}, status=503))
        with self.assertRaisesRegex(ValueError, '暂时不可用'):
            wx_mac._unwrap(resp({'msg': 'db down'}, status=500))
        with self.assertRaisesRegex(ValueError, '无法解析'):
            wx_mac._unwrap(SimpleNamespace(status_code=200, json=lambda: (_ for _ in ()).throw(ValueError('bad'))))

    def test_wx_get_search_maps_lastbuff_to_lastbuffer(self):
        body = {'code': 0, 'data': {'errCode': 0, 'data': {'objectList': [{'id': '1'}], 'lastBuff': 'NEXT'}}}
        with mock.patch.object(wx_mac.requests, 'get', return_value=resp(body)) as get:
            out = wx_mac.wx_get(CFG, '/api/channels/feed/search', {'keyword': '历史', 'next_marker': 'm1'})
        get.assert_called_once_with(
            'http://127.0.0.1:2026/api/channels/contact/search',
            params={'keyword': '历史', 'next_marker': 'm1'},
            headers={'X-Local-Auth': ''}, timeout=45,
        )
        self.assertEqual(out['objectList'], [{'id': '1'}])
        self.assertEqual(out['lastBuffer'], 'NEXT')

    def test_wx_get_transport_error_is_helper_offline(self):
        with mock.patch.object(wx_mac.requests, 'get', side_effect=wx_mac.requests.ConnectionError('down')):
            with self.assertRaises(wx_mac.HelperOffline):
                wx_mac.wx_get(CFG, '/api/channels/contact/feed/list', {'username': 'u'})

    def test_wx_post_resolve_share_urls(self):
        obj = {
            'id': '1450', 'objectNonceId': 'ns',
            'objectDesc': {'description': '标题', 'media': [{'url': 'https://v', 'urlToken': '?t', 'decodeKey': 'k',
                                                               'videoPlayLen': 61, 'fileSize': 100, 'coverUrl': 'c'}]},
            'contact': {'nickname': '作者'},
        }
        calls = []

        def fake_get(cfg, path, params=None, timeout=45):
            calls.append((path, params))
            if params['url'].endswith('/ok'):
                return {'object': obj}
            raise ValueError('解析失败')

        with mock.patch.object(wx_mac, 'wx_get', side_effect=fake_get):
            out = wx_mac.wx_post(CFG, '/api/channels/share/resolve', {
                'urls': ['https://weixin.qq.com/sph/ok', 'https://weixin.qq.com/sph/bad']})
        self.assertEqual(len(out['resolved']), 1)
        entry = out['resolved'][0]
        self.assertEqual((entry['id'], entry['title'], entry['authorName'], entry['durationMs']),
                         ('1450', '标题', '作者', 61000))
        self.assertEqual(entry['url'], 'https://v?t')
        self.assertEqual(entry['key'], 'k')
        self.assertEqual(out['failed'][0]['inputUrl'], 'https://weixin.qq.com/sph/bad')
        self.assertTrue(all(c[0] == '/api/channels/parse_sph' for c in calls))


class WxMacDownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dl_dir = Path(self.tmp.name)
        p = mock.patch.object(wx_mac.app_paths, 'wx_downloads_dir', return_value=self.dl_dir)
        p.start(); self.addCleanup(p.stop)
        s = mock.patch.object(wx_mac.time, 'sleep', return_value=None)
        s.start(); self.addCleanup(s.stop)
        self.raw = {'id': '1450', 'objectDesc': {'description': '标题', 'media': [{'url': 'https://v?flag=1',
                                                                                   'decodeKey': 'k', 'spec': []}]}}

    def test_download_waits_for_finished_task_and_reports_progress(self):
        video = self.dl_dir / 'out.mp4'
        video.write_bytes(b'video')
        created = resp({'code': 0, 'data': {'tasks': [{'code': 0, 'data': {'id': 7}}], 'ids': [7]}})
        details = [
            resp({'code': 0, 'data': {'id': 7, 'status': 2, 'size': 10 * 1048576, 'downloaded': 3.7 * 1048576,
                                      'progress': 37, 'files': []}}),
            resp({'code': 0, 'data': {'id': 7, 'status': 5, 'files': [{'local_path': str(video), 'status': 'completed'}]}}),
        ]
        progress = mock.Mock()
        with mock.patch.object(wx_mac.requests, 'post', return_value=created) as post, \
                mock.patch.object(wx_mac.requests, 'get', side_effect=details) as get:
            path = wx_mac.download_video(CFG, self.raw, progress=progress)
        self.assertEqual(path, video)
        body = post.call_args.kwargs['json']['objects'][0]
        self.assertEqual(body['platform'], 'wxchannels')
        self.assertEqual(body['config'], {'existing_action': 'skip'})
        self.assertTrue(body['auto_start'])
        self.assertTrue(body['download_dir'].endswith(str(self.dl_dir)))
        self.assertEqual(get.call_args.kwargs['params'], {'id': 7})
        progress.assert_any_call('正在下载视频并解密', 37, '已下载 3.7 / 10.0 MB')
        progress.assert_any_call('视频下载完成', 100)

    def test_download_failure_raises_engine_reason(self):
        created = resp({'code': 0, 'data': {'tasks': [{'code': 0, 'data': {'id': 8}}], 'ids': [8]}})
        detail = resp({'code': 0, 'data': {'id': 8, 'status': 6, 'error': '链接已过期'}})
        with mock.patch.object(wx_mac.requests, 'post', return_value=created), \
                mock.patch.object(wx_mac.requests, 'get', return_value=detail):
            with self.assertRaisesRegex(ValueError, '视频下载失败：链接已过期'):
                wx_mac.download_video(CFG, self.raw)

    def test_skipped_existing_failed_task_is_recreated_with_overwrite(self):
        video = self.dl_dir / 'fresh.mp4'
        video.write_bytes(b'video')
        skip_created = resp({'code': 0, 'data': {'tasks': [
            {'code': 0, 'msg': 'Skipped existing download task',
             'data': {'id': 5, 'skipped': True, 'action': 'skip'}}], 'ids': []}})
        overwrite_created = resp({'code': 0, 'data': {'tasks': [{'code': 0, 'data': {'id': 9}}], 'ids': [9]}})
        details = [
            resp({'code': 0, 'data': {'id': 5, 'status': 6, 'error': '旧任务失败'}}),
            resp({'code': 0, 'data': {'id': 9, 'status': 5, 'files': [{'local_path': str(video)}]}}),
        ]
        with mock.patch.object(wx_mac.requests, 'post', side_effect=[skip_created, overwrite_created]) as post, \
                mock.patch.object(wx_mac.requests, 'get', side_effect=details):
            path = wx_mac.download_video(CFG, self.raw, spec='xWT111')
        self.assertEqual(path, video)
        first = post.call_args_list[0].kwargs['json']['objects'][0]
        second = post.call_args_list[1].kwargs['json']['objects'][0]
        self.assertEqual(first['config'], {'existing_action': 'skip', 'spec': 'xWT111'})
        self.assertEqual(second['config'], {'existing_action': 'overwrite', 'spec': 'xWT111'})

    def test_create_task_without_ids_or_task_data_fails(self):
        bad = resp({'code': 0, 'data': {'tasks': [{'code': 400, 'msg': 'content 无效', 'data': {}}], 'ids': []}})
        with mock.patch.object(wx_mac.requests, 'post', return_value=bad):
            with self.assertRaisesRegex(ValueError, 'content 无效'):
                wx_mac.download_video(CFG, self.raw)

    def test_missing_raw_object_is_rejected_before_any_request(self):
        with mock.patch.object(wx_mac.requests, 'post') as post:
            with self.assertRaisesRegex(ValueError, '作品数据缺失'):
                wx_mac.download_video(CFG, {})
        post.assert_not_called()


class WxMacProbeTests(unittest.TestCase):
    def test_closed_port_and_no_wechat(self):
        with mock.patch.object(wx_mac, 'port_open', return_value=False), \
                mock.patch.object(wx_mac, 'is_wechat_running', return_value=False):
            res = wx_mac.probe_channels_status(CFG)
        self.assertFalse(res['listening'])
        self.assertEqual(res['health_item']['status'], 'warn')
        self.assertIn('未检测到电脑微信运行', res['health_item']['summary'])

    def test_closed_port_with_wechat_points_to_admin_authorization(self):
        with mock.patch.object(wx_mac, 'port_open', return_value=False), \
                mock.patch.object(wx_mac, 'is_wechat_running', return_value=True):
            res = wx_mac.probe_channels_status(CFG)
        self.assertFalse(res['listening'])
        self.assertIn('检查视频号连接', res['health_item']['hint'])

    def test_available_page_reports_ok(self):
        with mock.patch.object(wx_mac, 'port_open', return_value=True), \
                mock.patch.object(wx_mac, 'is_wechat_running', return_value=True), \
                mock.patch.object(wx_mac.requests, 'get', return_value=resp({'code': 0, 'data': {'available': True}})):
            res = wx_mac.probe_channels_status(CFG)
        self.assertTrue(res['listening'])
        self.assertEqual(res['search_ready_clients'], 1)
        self.assertEqual(res['health_item']['status'], 'ok')
        self.assertEqual(res['health_item']['connection_message'], res['message'])

    def test_engine_up_but_page_not_open(self):
        with mock.patch.object(wx_mac, 'port_open', return_value=True), \
                mock.patch.object(wx_mac, 'is_wechat_running', return_value=True), \
                mock.patch.object(wx_mac.requests, 'get', return_value=resp({'code': 0, 'data': {'available': False}})):
            res = wx_mac.probe_channels_status(CFG)
        self.assertTrue(res['listening'])
        self.assertEqual(res['live_clients'], 0)
        self.assertEqual(res['health_item']['status'], 'warn')
        self.assertIn('等待电脑微信打开视频号窗口', res['health_item']['summary'])

    def test_engine_up_but_wechat_not_running(self):
        with mock.patch.object(wx_mac, 'port_open', return_value=True), \
                mock.patch.object(wx_mac, 'is_wechat_running', return_value=False), \
                mock.patch.object(wx_mac.requests, 'get', return_value=resp({'code': 0, 'data': {'available': False}})):
            res = wx_mac.probe_channels_status(CFG)
        self.assertIn('未检测到电脑微信运行', res['health_item']['summary'])

    def test_status_timeout_branch(self):
        with mock.patch.object(wx_mac, 'port_open', return_value=True), \
                mock.patch.object(wx_mac, 'is_wechat_running', return_value=True), \
                mock.patch.object(wx_mac.requests, 'get', side_effect=TimeoutError('slow')):
            res = wx_mac.probe_channels_status(CFG)
        self.assertTrue(res['listening'])
        self.assertIn('响应缓慢', res['health_item']['summary'])

    def test_status_ready_payload_accepts_both_engine_styles(self):
        self.assertTrue(wx_mac.status_ready_payload({'data': {'available': True}}))
        self.assertFalse(wx_mac.status_ready_payload({'data': {'available': False}}))
        self.assertTrue(wx_mac.status_ready_payload({'data': {'runtime': {'injection': {'started': True}}}}))
        self.assertFalse(wx_mac.status_ready_payload({'data': {}}))
        self.assertFalse(wx_mac.status_ready_payload(None))


class WxMacAccountsIntegrationTests(unittest.TestCase):
    def test_accounts_wx_uses_engine_translation_on_mac(self):
        with mock.patch.object(wx_mac, 'is_mac', return_value=True), \
                mock.patch.object(wx_mac, 'wx_get', return_value={'infoList': [], 'lastBuffer': 'x'}) as get:
            out = accounts.wx('/api/channels/contact/search', {'keyword': '历史'})
        self.assertEqual(out['lastBuffer'], 'x')
        self.assertEqual(get.call_args.args[1], '/api/channels/contact/search')

    def test_accounts_wx_maps_rate_limit(self):
        with mock.patch.object(wx_mac, 'is_mac', return_value=True), \
                mock.patch.object(wx_mac, 'wx_get', side_effect=wx_mac.RateLimited('太频繁')):
            with self.assertRaises(accounts.FeedRateLimit):
                accounts.wx('/api/channels/contact/feed/list', {'username': 'u'})

    def test_accounts_wx_maps_not_connected(self):
        with mock.patch.object(wx_mac, 'is_mac', return_value=True), \
                mock.patch.object(wx_mac, 'wx_get', side_effect=wx_mac.NotConnected(wx_mac.NOT_CONNECTED_MESSAGE)):
            with self.assertRaisesRegex(ValueError, '还没有可用的视频号页面'):
                accounts.wx('/api/channels/contact/feed/list', {'username': 'u'})

    def test_ensure_wx_helper_returns_status_when_already_listening(self):
        status = resp({'code': 0, 'data': {'available': True}})
        with mock.patch.object(wx_mac, 'is_mac', return_value=True), \
                mock.patch.object(accounts, 'wx_helper_listening', return_value=True), \
                mock.patch.object(accounts.requests, 'get', return_value=status):
            self.assertTrue(accounts.ensure_wx_helper())
        idle = resp({'code': 0, 'data': {'available': False}})
        with mock.patch.object(wx_mac, 'is_mac', return_value=True), \
                mock.patch.object(accounts, 'wx_helper_listening', return_value=True), \
                mock.patch.object(accounts.requests, 'get', return_value=idle):
            self.assertFalse(accounts.ensure_wx_helper())

    def test_ensure_wx_helper_stops_when_admin_dialog_cancelled(self):
        with mock.patch.object(wx_mac, 'is_mac', return_value=True), \
                mock.patch.object(accounts, 'wx_helper_listening', return_value=False), \
                mock.patch.object(wx_mac, 'popen_helper', return_value=True), \
                mock.patch.object(wx_mac, 'launch_exited', return_value=True), \
                mock.patch('accounts.time.sleep'):
            self.assertFalse(accounts.ensure_wx_helper())

    def test_providers_channels_delegates_to_wx_mac(self):
        from providers import channels
        with mock.patch.object(wx_mac, 'is_mac', return_value=True), \
                mock.patch.object(wx_mac, 'is_wechat_running', return_value=True):
            self.assertTrue(channels.is_wechat_running())
        sentinel = {'listening': True, 'health_item': {'status': 'ok'}}
        with mock.patch.object(wx_mac, 'is_mac', return_value=True), \
                mock.patch.object(wx_mac, 'probe_channels_status', return_value=sentinel) as probe:
            self.assertEqual(channels.probe_channels_status(CFG), sentinel)
        probe.assert_called_once()


if __name__ == '__main__':
    unittest.main()
