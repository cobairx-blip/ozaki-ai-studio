"""End-to-end result retrieval using an in-process fake ComfyUI."""
from http.server import ThreadingHTTPServer
from pathlib import Path
import copy
import json
import subprocess
import threading
import unittest

from internal import media
from test_wan_graph_endpoint import WanGraphEndpoint
from test_wan_result import Fake, JOB, NAME, GRAPH, VIEW


class WanResultEndpoint(WanGraphEndpoint):
    def setUp(self):
        super().setUp()
        self.comfy = ThreadingHTTPServer(('127.0.0.1', 0), Fake)
        self.addCleanup(self.comfy.server_close)
        threading.Thread(target=self.comfy.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(self.comfy.shutdown)
        self.comfy.paths = []
        self.comfy.kind = 'video/mp4'
        self.comfy.history = {JOB: {'prompt': [0, JOB, copy.deepcopy(GRAPH), {}, ['108']],
                                     'status': {'completed': True, 'status_str': 'success'},
                                     'outputs': {'108': {'images': [{'filename': NAME, 'type': 'output',
                                                                      'subfolder': ''}]}}}}
        if not media.ffmpeg():
            self.skipTest('FFmpeg unavailable')
        source = Path(self.tmp.name) / 'synthetic.mp4'
        proc = subprocess.run([media.ffmpeg(), '-nostdin', '-v', 'error', '-f', 'lavfi',
                               '-i', 'color=blue:s=64x64:r=4:d=0.5', '-c:v', 'mpeg4',
                               '-f', 'mp4', '-y', str(source)], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30)
        if proc.returncode:
            self.skipTest('FFmpeg synthetic MP4 encoder unavailable')
        self.comfy.video = source.read_bytes()

    def test_retrieve_decode_and_serve(self):
        body = {'job': JOB, 'port': self.comfy.server_port}
        self.assertEqual(self.request('/api/wan-result', body, Origin='null')[0], 403)
        self.assertEqual(self.comfy.paths, [])
        status, raw = self.request('/api/wan-result', body)
        self.assertEqual(status, 200, raw)
        result = json.loads(raw)
        self.assertTrue(result['ok'])
        self.assertEqual(result['bytes'], len(self.comfy.video))
        self.assertEqual(len(result['sha256']), 64)
        self.assertNotIn('path', result)
        self.assertEqual(self.request(result['file'])[1], self.comfy.video)
        self.assertEqual(self.request(result['file'], Cookie='')[0], 403)
        status, partial = self.request(result['file'], Range='bytes=0-11')
        self.assertEqual((status, partial), (206, self.comfy.video[:12]))
        file = next((Path(self.tmp.name) / 'wan-results').glob('*.mp4'))
        file.write_bytes(b'tampered')
        self.assertEqual(self.request(result['file'])[0], 404)
        self.assertEqual(self.comfy.paths, ['/history/' + JOB, VIEW])

    def test_incomplete_job_does_not_return_a_file(self):
        self.comfy.history[JOB]['status']['completed'] = False
        status, _ = self.request('/api/wan-result', {'job': JOB, 'port': self.comfy.server_port})
        self.assertEqual(status, 400)
        self.assertNotIn(VIEW, self.comfy.paths)


if __name__ == '__main__':
    unittest.main()
