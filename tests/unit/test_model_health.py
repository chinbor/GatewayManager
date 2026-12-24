import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
from core import model_health


class ModelHealthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = patch.object(model_health, 'PATH', str(Path(self.temp.name) / 'health.json'))
        self.path.start()

    def tearDown(self):
        self.path.stop()
        self.temp.cleanup()

    def test_categories_and_video_modes(self):
        self.assertEqual(app.classify_model_meta('aistudio2api', 'gemini-3.8-flash-tts')['category'], 'audio')
        self.assertEqual(app.classify_model_meta('aistudio2api', 'lyria-3.5')['category'], 'music')
        self.assertEqual(app.classify_model_meta('flow2api', 'veo-3.1-lite-i2v-4s-portrait')['min_images'], 1)
        self.assertEqual(app.classify_model_meta('muse2api', 'muse-video')['durations'], [])

    def request(self, payload, responses):
        calls = []

        class FakeResponse:
            def __init__(self, raw: bytes):
                self.status = 200
                self.reason = "OK"
                self._buf = io.BytesIO(raw)

            def read(self):
                return self._buf.read()

            def readline(self):
                return self._buf.readline()

        class FakeConn:
            def __init__(self, host, port, timeout=None):
                self._resp = None

            def request(self, method, path, body=None, headers=None):
                calls.append(json.loads(body) if body else {})
                self._resp = FakeResponse(responses.pop(0))

            def getresponse(self):
                return self._resp

            def close(self):
                return None

        with (
            patch.object(app, '_get_service_api_key', return_value='test'),
            patch('core.model_tester.http.client.HTTPConnection', FakeConn),
        ):
            result = app.run_model_test(payload)
        return result, calls

    def test_stream_error_is_failure(self):
        result, _ = self.request({'id':'flow2api','model':'veo-3.1-lite-4s-landscape','prompt':'test'},
                                [b'data: {"error":{"message":"ACCESS_DENIED"}}\n\ndata: [DONE]\n'])
        self.assertFalse(result['ok'])
        self.assertIn('ACCESS_DENIED', result['error'])
        self.assertEqual(result['health']['status'], 'failed')

    def test_stream_inline_error_text_preserves_reason(self):
        payload = json.dumps({
            'choices': [{'delta': {'content': "[错误: {'message': 'PUBLIC_ERROR_MODEL_ACCESS_DENIED'}]"}}]
        })
        result, _ = self.request(
            {'id': 'flow2api', 'model': 'veo-3.1-lite-4s-landscape', 'prompt': 'test'},
            [f'data: {payload}\n\ndata: [DONE]\n'.encode()],
        )
        self.assertFalse(result['ok'])
        self.assertIn('PUBLIC_ERROR_MODEL_ACCESS_DENIED', result['error'])

    def test_reference_image_has_no_legacy_conflict(self):
        result, calls = self.request({'id':'muse2api','model':'muse-image','prompt':'test','images':['data:image/png;base64,AAAA']},
                                    [b'{"data":[{"url":"http://localhost/image.png"}]}'])
        self.assertTrue(result['ok'])
        self.assertIn('images', calls[0])
        self.assertNotIn('reference_image', calls[0])

    def test_empty_image_and_unfinished_video_fail(self):
        for model, response in [('muse-image', b'{"data":[]}'), ('muse-video', b'{}')]:
            result, _ = self.request({'id':'muse2api','model':model,'prompt':'test'}, [response])
            self.assertFalse(result['ok'])

    def test_music_video_container_claimed_as_audio(self):
        # Gemini 网页版音乐模型会以带封面图的 MP4 容器返回音频，validate_result 应兼容归入 audios
        result = model_health.validate_result('music', {'ok': True, 'videos': ['test.mp4'], 'audios': []})
        self.assertTrue(result['ok'])
        self.assertEqual(result['audios'], ['test.mp4'])

    def test_failed_and_successful_modes_stay_separate(self):
        model_health.record('muse2api','muse-image',{}, {'ok':True})
        h = model_health.record('muse2api','muse-image',{'images':['reference']}, {'ok':False,'error':'failed'})
        self.assertEqual(h['status'], 'partial')
        self.assertEqual(len(h['scopes']), 2)

    def test_invalid_input_does_not_change_health(self):
        result = app.run_model_test({'id':'flow2api','model':'veo-3.1-lite-i2v-4s-portrait','prompt':'test'})
        self.assertFalse(result['ok'])
        self.assertEqual(model_health.read(), {})

    def test_classify_error_410_and_observe_deprecated_lifecycle(self):
        self.assertEqual(model_health.classify_error(410, 'Gone'), 'deprecated')
        self.assertEqual(model_health.classify_error(400, '{"code":"model_deprecated"}'), 'deprecated')
        lifecycle_file = str(Path(self.temp.name) / 'lifecycle.json')
        with patch.object(model_health, 'LIFECYCLE_PATH', lifecycle_file):
            res = model_health.observe_outcome(
                'flow2api', 'veo-3.1-fast', False, 410, 'Model has been retired'
            )
            self.assertEqual(res.get('action'), 'auto_disabled')
            self.assertFalse(model_health.is_circuit_open('flow2api', 'veo-3.1-fast'))
            lc = model_health.read_lifecycle()
            self.assertEqual(lc['flow2api/veo-3.1-fast']['state'], 'auto_disabled')

    def test_classify_error_400_content_policy_does_not_trip_circuit(self):
        for msg in (
            'PUBLIC_ERROR_UNSAFE_GENERATION: blocked by safety filter',
            '{"error":{"code":"content_policy_violation","message":"quota safety check failed"}}',
            '请求因内容审核策略拒绝，请修改提示词',
        ):
            self.assertEqual(model_health.classify_error(400, msg), 'other')

        lifecycle_file = str(Path(self.temp.name) / 'lifecycle_policy.json')
        with patch.object(model_health, 'LIFECYCLE_PATH', lifecycle_file):
            res = model_health.observe_outcome(
                'flow2api', 'nano-banana-3', False, 400, 'PUBLIC_ERROR_UNSAFE_GENERATION'
            )
            self.assertEqual(res.get('action'), 'ignored')
            self.assertFalse(model_health.is_circuit_open('flow2api', 'nano-banana-3'))
            self.assertEqual(model_health.read_lifecycle(), {})


if __name__ == '__main__':
    unittest.main()
