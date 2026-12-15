import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
from transcripts import candidates, caption_text, download_channels


def response(data, status=200):
    return SimpleNamespace(status_code=status, json=lambda:data, raise_for_status=lambda:None)


class TranscriptTests(unittest.TestCase):
    def test_music_is_never_speech_audio(self):
        self.assertEqual(candidates({'music':{'play_url':{'url_list':['https://example.com/music']}}}),([],[]))

    def test_only_explicit_subtitle_and_audio_fields(self):
        self.assertEqual(candidates({'video':{'subtitle_infos':[{'url':'caption'}],
            'audio':{'url_list':['speech']}}}),(['caption'],['speech']))

    def test_subtitle_text_is_not_caption_timestamps(self):
        self.assertEqual(caption_text('1\n00:00:00,000 --> 00:00:01,000\n你好\n'.encode()),'你好')
        self.assertEqual(caption_text(b'<html>error</html>'),'')

    def test_structured_captions(self):
        self.assertEqual(caption_text(b'{"utterances":[{"text":"hello"}]}'),'hello')

    def test_douyin_actual_audio_track_shape(self):
        raw={'video':{'bit_rate_audio':[{'audio_meta':{'url_list':{'main_url':'audio-url'}}}]}}
        self.assertEqual(candidates(raw),([],['audio-url']))

    def test_completed_download_uses_exact_id_and_skips_redownload(self):
        with tempfile.TemporaryDirectory() as root:
            video = Path(root)/'video.mp4'
            video.write_bytes(b'test fixture')
            record = {'videoId':'123','status':'completed','filePath':str(video)}
            with patch('wx_mac.is_mac', return_value=False), \
                    patch('transcripts.requests.get',return_value=response({'data':record})) as get, \
                    patch('transcripts.requests.post') as post:
                path=download_channels({'id':'123'}, {}, {}, {'wx_download':'http://127.0.0.1:2025'}, Mock())
                self.assertEqual(path,video)
                self.assertTrue(get.call_args.args[0].endswith('/api/downloads/123'))
                self.assertNotIn('params',get.call_args.kwargs)
                post.assert_not_called()

    def test_download_telemetry_then_completion(self):
        with tempfile.TemporaryDirectory() as root:
            video=Path(root)/'video.mp4';video.write_bytes(b'test fixture')
            responses=[response({},404),response({'data':{'videoId':'123','status':'in_progress'}}),
                       response({'data':{'currentTask':{'videoId':'123','progress':37,'totalMB':10,'downloadedMB':3.7}}}),
                       response({'data':{'videoId':'123','status':'completed','filePath':str(video)}})]
            progress=Mock()
            with patch('wx_mac.is_mac', return_value=False), \
                    patch('transcripts.requests.get',side_effect=responses), \
                    patch('transcripts.requests.post',return_value=response({'success':True})),patch('transcripts.time.sleep'):
                path=download_channels({'id':'123','title':'标题'},{'name':'账号'},
                    {'objectDesc':{'media':[{'url':'https://video.qq.com/test'}]}},
                    {'wx_download':'http://127.0.0.1:2025'},progress)
            self.assertEqual(path,video)
            progress.assert_any_call('正在下载视频并解密',37,'已下载 3.7 / 10.0 MB')
            progress.assert_any_call('视频下载完成',100)

    def test_download_failure_does_not_wait_ten_minutes(self):
        with patch('wx_mac.is_mac', return_value=False), \
                patch('transcripts.requests.get',side_effect=[response({},404),response({'data':{
                'videoId':'123','status':'failed','errorMessage':'链接过期'}})]), \
                patch('transcripts.requests.post',return_value=response({'success':True})), \
                patch('transcripts.time.sleep') as sleep:
            with self.assertRaisesRegex(ValueError,'链接过期'):
                download_channels({'id':'123','title':'标题'},{'name':'账号'},
                    {'objectDesc':{'media':[{'url':'https://video.qq.com/test'}]}},
                    {'wx_download':'http://127.0.0.1:2025'},Mock())
            sleep.assert_not_called()

class AcquisitionStorageTests(unittest.TestCase):
    def test_platform_captions_skip_all_media_and_reuse_cache(self):
        import transcripts
        with tempfile.TemporaryDirectory() as root:
            base=Path(root);vca=Mock();notes=Mock()
            item={'id':'caption','raw':{'video':{'subtitle_infos':[{'url':'https://video.qq.com/sub'}]}}}
            with patch.object(transcripts,'CACHE_ROOT',base/'cache'),patch.object(transcripts,'MEDIA_ROOT',base/'media'),patch.object(transcripts,'remote_bytes',return_value=b'1\n00:00:00,000 --> 00:00:01,000\nhello\n') as fetch:
                result=transcripts.acquire(item,{'platform':'douyin'},vca,notes,Mock(),{},Mock())
                self.assertEqual(result['text'],'hello');vca.download.assert_not_called();vca.transcribe.assert_not_called()
                self.assertEqual(list((base/'media').iterdir()),[])
                transcripts.acquire(item,{'platform':'douyin'},vca,notes,Mock(),{},Mock());fetch.assert_called_once()

    def test_owned_media_cleanup_and_explicit_local_engine(self):
        import transcripts
        for fail in (False,True):
            with self.subTest(fail=fail),tempfile.TemporaryDirectory() as root:
                base=Path(root);paths=[]
                def download(url,platform,folder):
                    path=folder/'video.mp4';path.write_bytes(b'fixture');paths.append(path);return path,''
                def transcribe(path,folder,cfg,progress):
                    self.assertTrue(path.is_relative_to(base/'media'))
                    if fail:raise ValueError('ASR failed')
                    return 'hello','本地 SenseVoice（coli）'
                vca=SimpleNamespace(download=download)
                notes=SimpleNamespace(read_srt_text=lambda p:p.read_text(encoding='utf-8'))
                with patch.object(transcripts,'CACHE_ROOT',base/'cache'),patch.object(transcripts,'MEDIA_ROOT',base/'media'),patch('local_asr.transcribe',side_effect=transcribe):
                    args=({'id':'video','url':'fixture','raw':{}},{'platform':'douyin'},vca,notes,Mock(),{},Mock())
                    if fail:
                        with self.assertRaisesRegex(ValueError,'ASR failed'):transcripts.acquire(*args)
                    else:self.assertEqual(transcripts.acquire(*args)['text'],'hello')
                    self.assertEqual(list((base/'media').iterdir()),[]);self.assertTrue(all(not p.exists() for p in paths))
                    self.assertEqual(len(list((base/'cache').rglob('transcript.json'))),0 if fail else 1)

    def test_borrowed_helper_video_is_never_deleted(self):
        import transcripts
        with tempfile.TemporaryDirectory() as root:
            base=Path(root);original=base/'helper.mp4';original.write_bytes(b'existing')
            vca=Mock();vca.transcribe.side_effect=lambda p,srt,**kw:srt.write_text('hello',encoding='utf-8')
            notes=SimpleNamespace(read_srt_text=lambda p:p.read_text(encoding='utf-8'))
            with patch.object(transcripts,'CACHE_ROOT',base/'cache'),patch.object(transcripts,'MEDIA_ROOT',base/'media'),patch.object(transcripts,'download_channels',return_value=original),patch('local_asr.transcribe',return_value=('hello','本地 SenseVoice（coli）')):
                transcripts.acquire({'id':'borrow','raw':{}},{'platform':'channels'},vca,notes,lambda *a:{},{},Mock())
                self.assertEqual(original.read_bytes(),b'existing');self.assertEqual(list((base/'media').iterdir()),[])
