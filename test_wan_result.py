"""Offline tests using only an in-process fake ComfyUI on loopback."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import copy
import json
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from gpu.wan_lora_workflow import make_graph
from internal import media, wan_result

JOB = '13374242-ff23-4083-8547-2613e823876a'
NAME = 'ozaki_neutral_test_00001_.mp4'
VIEW = '/view?type=output&filename=' + NAME
GRAPH = make_graph(image='sea.png', high_model='high.safetensors', low_model='low.safetensors',
                   high_lora='hi.safetensors', low_lora='lo.safetensors',
                   text_encoder='encoder.safetensors', vae='vae.safetensors')


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        if self.path == '/history/' + JOB:
            data = json.dumps(self.server.history).encode()
            kind = 'application/json'
        elif self.path == VIEW:
            data = self.server.video
            kind = self.server.kind
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class WanResult(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dest = Path(self.temp.name).resolve()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Fake)
        self.port = self.server.server_port
        self.server.paths = []
        self.server.video = b'\x00\x00\x00\x18ftypisom' + b'0' * 10
        self.server.kind = 'video/mp4'
        self.server.history = {JOB: {'prompt': [0, JOB, copy.deepcopy(GRAPH), {}, ['108']],
                                     'status': {'completed': True, 'status_str': 'success'},
                                     'outputs': {'108': {'images': [{'filename': NAME, 'type': 'output',
                                                                      'subfolder': ''}]}}}}
        thread = threading.Thread(target=self.server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_retrieves_and_reports_checksum(self):
        with patch.object(wan_result, '_inspect', return_value={'bytes': len(self.server.video), 'sha256': 'a'*64}):
            result = wan_result.retrieve(JOB, self.dest, self.port)
        self.assertEqual(Path(result['path']).read_bytes(), self.server.video)
        self.assertEqual(result['sha256'], 'a'*64)
        self.assertIn('LoRA', result['detail'])
        self.assertEqual(self.server.paths, ['/history/' + JOB, VIEW])

    def test_rejects_unexpected_prompt_location_and_traversal_before_view(self):
        for field, value in [('filename', '../' + NAME), ('subfolder', '../private'), ('type', 'input')]:
            with self.subTest(field=field):
                history = copy.deepcopy(self.server.history)
                self.server.history[JOB]['outputs']['108']['images'][0][field] = value
                with self.assertRaises(ValueError):
                    wan_result.retrieve(JOB, self.dest, self.port)
                self.server.history = history
        self.server.history[JOB]['prompt'][2]['93']['inputs']['text'] = 'Different prompt'
        with self.assertRaises(ValueError):
            wan_result.retrieve(JOB, self.dest, self.port)
        self.assertNotIn(VIEW, self.server.paths)
        self.assertFalse(list(self.dest.iterdir()))

    def test_rejects_failed_or_foreign_job(self):
        self.server.history[JOB]['status']['completed'] = False
        with self.assertRaises(ValueError):
            wan_result.retrieve(JOB, self.dest, self.port)
        with self.assertRaises(ValueError):
            wan_result.retrieve('../bad', self.dest, self.port)
        self.assertNotIn(VIEW, self.server.paths)

    def test_bad_media_and_decoder_failure_are_cleaned(self):
        self.server.kind = 'text/html'
        with self.assertRaises(ValueError):
            wan_result.retrieve(JOB, self.dest, self.port)
        self.server.kind = 'video/mp4'
        self.server.video = b'not a video' * 3
        with self.assertRaises(ValueError):
            wan_result.retrieve(JOB, self.dest, self.port)
        self.server.video = b'\0\0\0\x18ftypisom' + b'0'*10
        with patch.object(wan_result, '_inspect', side_effect=ValueError('decode')):
            with self.assertRaises(ValueError):
                wan_result.retrieve(JOB, self.dest, self.port)
        self.assertFalse(list(self.dest.iterdir()))

    def test_size_limit_and_preexisting_file_are_preserved(self):
        with patch.object(wan_result, '_MAX_BYTES', 16):
            with self.assertRaises(ValueError):
                wan_result.retrieve(JOB, self.dest, self.port)
        self.assertFalse(list(self.dest.iterdir()))
        existing = self.dest / ('wan_neutral_' + 'a'*24 + '.mp4')
        existing.write_bytes(b'keep')
        with patch.object(wan_result.secrets, 'token_hex', return_value='a'*24):
            with self.assertRaises(FileExistsError):
                wan_result.retrieve(JOB, self.dest, self.port)
        self.assertEqual(existing.read_bytes(), b'keep')

    @unittest.skipUnless(media.ffmpeg(), 'FFmpeg unavailable')
    def test_real_decoding_of_local_synthetic_video(self):
        source = self.dest / 'source.mp4'
        proc = subprocess.run([media.ffmpeg(), '-nostdin', '-v', 'error', '-f', 'lavfi',
                               '-i', 'color=blue:s=64x64:r=4:d=0.5', '-c:v', 'mpeg4',
                               '-f', 'mp4', '-y', str(source)], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30)
        if proc.returncode:
            self.skipTest('FFmpeg synthetic MP4 encoder unavailable')
        self.server.video = source.read_bytes()
        result = wan_result.retrieve(JOB, self.dest, self.port)
        self.assertEqual(Path(result['path']).read_bytes(), source.read_bytes())
        self.assertEqual(len(result['sha256']), 64)


if __name__ == '__main__':
    unittest.main()
