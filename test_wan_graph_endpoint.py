"""Loopback tests for the local-only Wan graph preparation endpoint."""
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from gpu.wan_lora_workflow import make_graph
from internal import wan_runner
from internal.service import Service
from studio import LocalServer


class WanGraphEndpoint(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server = LocalServer()
        self.app = self.server.app = Service(Path(self.tmp.name))
        self.addCleanup(self.app.close)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.cookie = ''
        self.assertEqual(self.request('/start/' + self.server.claim)[0], 303)

    def request(self, path, body=None, **headers):
        conn = http.client.HTTPConnection(self.server.host, timeout=10)
        base = {'Cookie': self.cookie, 'Content-Type': 'application/json',
                'X-Ozaki': self.server.csrf, 'Origin': self.server.origin}
        conn.request('GET' if body is None else 'POST', path,
                     None if body is None else json.dumps(body), {**base, **headers})
        res = conn.getresponse()
        if res.status == 303:
            self.cookie = res.getheader('Set-Cookie').split(';')[0]
        result = res.status, res.read()
        conn.close()
        return result

    def test_build_neutral_graph_without_submission(self):
        values = {'image': 'sea.png', 'high_model': 'high.safetensors',
                  'low_model': 'low.safetensors', 'high_lora': 'high_lora.safetensors',
                  'low_lora': 'low_lora.safetensors', 'text_encoder': 'text.safetensors',
                  'vae': 'vae.safetensors', 'mode': 'standard'}
        before = self.app.status()
        with patch('internal.compute.probe', side_effect=AssertionError('unexpected connection')):
            status, raw = self.request('/api/wan-graph', values)
        self.assertEqual(status, 200)
        result = json.loads(raw)
        self.assertTrue(result['ok'])
        graph = result['graph']
        self.assertEqual(graph['97']['inputs']['image'], 'sea.png')
        self.assertEqual(graph['101']['inputs']['lora_name'], 'high_lora.safetensors')
        self.assertEqual(graph['102']['inputs']['lora_name'], 'low_lora.safetensors')
        self.assertEqual(graph['101']['inputs']['model'], ['95', 0])
        self.assertEqual(graph['102']['inputs']['model'], ['96', 0])
        self.assertIn('не отправлено', result['message'])
        after = self.app.status()
        for key in ('jobs', 'projects', 'cost', 'compute'):
            self.assertEqual(before[key], after[key])
        for bad in ({**values, 'image': '../sea.png'}, {**values, 'high_lora': ''},
                    {**values, 'image': None}, {**values, 'cost': 1}):
            self.assertEqual(self.request('/api/wan-graph', bad)[0], 400)
        for bad in ({'Origin': 'null'}, {'X-Ozaki': ''}, {'Cookie': ''}):
            self.assertEqual(self.request('/api/wan-graph', values, **bad)[0], 403)

    def test_both_modes_and_lightning_adapters(self):
        base = {'image': 'sea.png', 'high_model': 'high.safetensors',
                'low_model': 'low.safetensors', 'high_lora': 'high.safetensors',
                'low_lora': 'low.safetensors', 'text_encoder': 'encoder.safetensors',
                'vae': 'vae.safetensors'}
        for mode, steps, split in [('standard', 20, 10), ('lightning', 4, 2)]:
            status, raw = self.request('/api/wan-graph', {**base, 'mode': mode})
            self.assertEqual(status, 200)
            graph = json.loads(raw)['graph']
            self.assertEqual(graph['86']['inputs']['steps'], steps)
            self.assertEqual(graph['86']['inputs']['end_at_step'], split)
            self.assertEqual(graph['85']['inputs']['start_at_step'], split)
            self.assertEqual(graph['85']['inputs']['steps'], steps)
        lightning = {**base, 'high_lora': 'wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors'}
        self.assertEqual(self.request('/api/wan-graph', {**lightning, 'mode': 'standard'})[0], 400)
        self.assertEqual(self.request('/api/wan-graph', {**lightning, 'mode': 'lightning'})[0], 200)
        self.assertEqual(self.request('/api/wan-graph', base)[0], 400)
        self.assertEqual(self.request('/api/wan-graph', {**base, 'mode': 'other'})[0], 400)

    def test_run_endpoint_validates_access_and_passes_single_request(self):
        graph = make_graph(image='sea.png', high_model='high.safetensors', low_model='low.safetensors',
                           high_lora='hi.safetensors', low_lora='lo.safetensors',
                           text_encoder='encoder.safetensors', vae='vae.safetensors')
        body = dict(graph=graph, port=8188, confirm=True, wait_seconds=60)
        result = dict(state='submitted_unknown', detail='check queue', job='', submitted=True)
        with patch('studio.wan_runner.run', return_value=result) as call:
            self.assertEqual(self.request('/api/wan-run', body, Origin='null')[0], 403)
            self.assertEqual(self.request('/api/wan-run', {**body, 'extra': 1})[0], 400)
            self.assertEqual(call.call_count, 0)
            status, raw = self.request('/api/wan-run', body)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw), {'ok': False, **result})
            call.assert_called_once_with(graph, 8188, confirm=True, wait_seconds=60, guard_dir=self.app.root)

    def test_guard_survives_new_server_port_and_clear_requires_auth(self):
        wan_runner._mark_pending(self.app.root, 8188)
        self.assertTrue(json.loads(self.request('/api/status')[1])['wan_guard']['blocked'])
        second = LocalServer()
        second.app = self.app
        self.addCleanup(second.server_close)
        threading.Thread(target=second.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(second.shutdown)
        conn = http.client.HTTPConnection(second.host, timeout=10)
        conn.request('GET', '/start/' + second.claim)
        response = conn.getresponse()
        self.assertEqual(response.status, 303)
        cookie = response.getheader('Set-Cookie').split(';')[0]
        response.read()
        conn.request('GET', '/api/status', headers={'Cookie':cookie})
        response = conn.getresponse()
        self.assertTrue(json.loads(response.read())['wan_guard']['blocked'])
        headers = {'Cookie':cookie, 'Content-Type':'application/json', 'X-Ozaki':second.csrf,
                   'Origin':second.origin}
        conn.request('POST', '/api/wan-clear', '{"confirm":false}', headers)
        response = conn.getresponse()
        self.assertFalse(json.loads(response.read())['ok'])
        self.assertTrue(wan_runner.guard_status(self.app.root)['blocked'])
        conn.request('POST', '/api/wan-clear', '{"confirm":true}', {**headers, 'Origin':'null'})
        response = conn.getresponse()
        self.assertEqual(response.status, 403)
        response.read()
        conn.request('POST', '/api/wan-clear', '{"confirm":true}', headers)
        response = conn.getresponse()
        self.assertTrue(json.loads(response.read())['ok'])
        conn.close()
        self.assertFalse(json.loads(self.request('/api/status')[1])['wan_guard']['blocked'])


if __name__ == '__main__':
    unittest.main()
