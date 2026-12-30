"""Fake loopback ComfyUI tests. No real ComfyUI, GPU or external access."""
from http.server import ThreadingHTTPServer
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from gpu.wan_lora_workflow import make_graph
from internal import wan_runner as runner
from test_compute import Fake, JOB


class WanRun(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Fake)
        self.server.log = []
        self.server.routes = {
            ('GET', '/system_stats'): {'devices': [{'type': 'cuda', 'vram_total': 8192 << 20}]},
            ('GET', '/prompt'): {'exec_info': {'queue_remaining': 0}},
            ('POST', '/prompt'): {'prompt_id': JOB},
            ('GET', '/history/' + JOB): {JOB: {'status': {'completed': True, 'status_str': 'success'}}},
        }
        threading.Thread(target=self.server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port
        self.graph = make_graph(image='sea.png', high_model='high.safetensors', low_model='low.safetensors',
                                high_lora='hi.safetensors', low_lora='lo.safetensors',
                                text_encoder='encoder.safetensors', vae='vae.safetensors')

    def run_test(self, graph=None, **params):
        return runner.run(self.graph if graph is None else graph, self.port, confirm=True,
                          wait_seconds=5, guard_dir=self.temp.name, **params)

    def posts(self):
        return [json.loads(b) for method, path, b in self.server.log if method == 'POST']

    def test_submit_once_and_verify_status(self):
        result = self.run_test()
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(result['job'], JOB)
        self.assertEqual(self.posts(), [{'prompt': self.graph}])
        self.assertIn('журнал', result['detail'])

    def test_lightning_graph_and_invalid_mixed_schedule(self):
        args = dict(image='sea.png', high_model='high.safetensors', low_model='low.safetensors',
                    high_lora='wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors',
                    low_lora='wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors',
                    text_encoder='encoder.safetensors', vae='vae.safetensors', mode='lightning')
        lightning = make_graph(**args)
        self.assertEqual(self.run_test(lightning)['state'], 'completed')
        self.assertEqual(self.posts()[-1]['prompt']['86']['inputs']['steps'], 4)
        self.server.log.clear()
        mixed = copy.deepcopy(lightning)
        mixed['85']['inputs']['steps'] = 20
        self.assertEqual(self.run_test(mixed)['state'], 'invalid_graph')
        self.assertFalse(self.server.log)
        mixed = copy.deepcopy(lightning)
        mixed['86']['inputs']['steps'] = 20
        self.assertEqual(self.run_test(mixed)['state'], 'invalid_graph')
        self.assertFalse(self.server.log)

    @unittest.skipUnless(shutil.which('node'), 'Node.js required to check JavaScript JSON roundtrip')
    def test_javascript_json_roundtrip_allows_equivalent_numbers(self):
        result = subprocess.run(
            [shutil.which('node'), '-e',
             "let s='';process.stdin.setEncoding('utf8');process.stdin.on('data',x=>s+=x);"
             "process.stdin.on('end',()=>process.stdout.write(JSON.stringify(JSON.parse(s))))"],
            input=json.dumps(self.graph), capture_output=True, text=True, timeout=10, check=True)
        roundtripped = json.loads(result.stdout)
        self.assertIs(type(roundtripped['94']['inputs']['fps']), int)
        self.assertIs(type(self.graph['94']['inputs']['fps']), float)
        self.assertEqual(self.run_test(roundtripped)['state'], 'completed')
        self.assertEqual(len(self.posts()), 1)

    def test_refuse_modified_or_extra_nodes(self):
        graph = copy.deepcopy(self.graph)
        graph['93']['inputs']['text'] = 'different prompt'
        self.assertEqual(self.run_test(graph)['state'], 'invalid_graph')
        graph = copy.deepcopy(self.graph)
        graph['99'] = {'class_type': 'Other', 'inputs': {}}
        self.assertEqual(self.run_test(graph)['state'], 'invalid_graph')
        graph = copy.deepcopy(self.graph)
        graph['98']['inputs']['batch_size'] = True
        self.assertEqual(self.run_test(graph)['state'], 'invalid_graph')
        graph = copy.deepcopy(self.graph)
        graph['94']['inputs']['fps'] = 17
        self.assertEqual(self.run_test(graph)['state'], 'invalid_graph')
        self.assertFalse(self.server.log)

    def test_guard_and_queue(self):
        self.assertEqual(runner.run(self.graph, self.port)['state'], 'confirmation_required')
        self.assertEqual(runner.run(self.graph, 0, confirm=True)['state'], 'invalid_input')
        self.assertFalse(self.server.log)
        self.server.routes['GET', '/prompt'] = {'exec_info': {'queue_remaining': 1}}
        self.assertEqual(self.run_test()['state'], 'busy')
        self.assertFalse(self.posts())

    def test_unknown_after_post_never_retries(self):
        self.server.routes['POST', '/prompt'] = {'prompt_id': '../bad'}
        result = self.run_test()
        self.assertEqual(result['state'], 'submitted_unknown')
        self.assertEqual(len(self.posts()), 1)
        self.assertTrue(runner.guard_status(self.temp.name)['blocked'])
        self.assertEqual(self.run_test()['state'], 'guard_blocked')
        self.assertEqual(len(self.posts()), 1)
        self.assertTrue(runner.clear_guard(self.temp.name, confirm=True)['ok'])
        self.server.log.clear()
        self.server.routes['POST', '/prompt'] = {'prompt_id': JOB}
        self.server.routes['GET', '/history/' + JOB] = 404
        result = self.run_test()
        self.assertEqual(result['state'], 'submitted_unknown')
        self.assertEqual(result['job'], JOB)
        self.assertEqual(len(self.posts()), 1)

    def test_pending_survives_process_and_exclusive_creation(self):
        runner._mark_pending(self.temp.name, self.port)
        runner._record_job(self.temp.name, self.port, JOB)
        self.assertEqual(runner.guard_status(self.temp.name)['job'], JOB)
        self.assertEqual(runner.guard_status(self.temp.name)['port'], self.port)
        p = subprocess.run([sys.executable, '-B', '-c',
             'import sys; from internal.wan_runner import guard_status; print(guard_status(sys.argv[1])["blocked"])',
             self.temp.name], capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(p.stdout.strip(), 'True')
        self.assertEqual(self.run_test()['state'], 'guard_blocked')
        self.assertFalse(self.posts())
        self.assertFalse(runner.clear_guard(self.temp.name)['ok'])
        self.assertTrue(runner.clear_guard(self.temp.name, confirm=True)['ok'])
        self.assertEqual(self.run_test()['state'], 'completed')
        self.assertFalse(runner.guard_status(self.temp.name)['blocked'])

    def test_record_failure_keeps_marker_and_job_is_unknown(self):
        with patch.object(runner, '_record_job', side_effect=OSError('denied')):
            result = self.run_test()
        self.assertEqual(result['state'], 'submitted_unknown')
        self.assertEqual(result['job'], JOB)
        self.assertTrue(runner.guard_status(self.temp.name)['blocked'])
        self.assertEqual(runner.guard_status(self.temp.name)['port'], self.port)
        self.assertEqual(runner.guard_status(self.temp.name)['job'], '')
        self.assertEqual(len(self.posts()), 1)

    def test_no_submit_if_journal_unwritable(self):
        with patch.object(runner, '_mark_pending', side_effect=OSError('denied')):
            self.assertEqual(self.run_test()['state'], 'guard_error')
        self.assertFalse(self.posts())

    def test_guard_is_durable_before_submission_and_on_connection_loss(self):
        def interrupted(port, graph, deadline):
            self.assertTrue(runner.guard_status(self.temp.name)['blocked'])
            raise ConnectionError('lost after possible send')
        with patch.object(runner, '_submit', side_effect=interrupted):
            self.assertEqual(self.run_test()['state'], 'submitted_unknown')
        self.assertTrue(runner.guard_status(self.temp.name)['blocked'])
        self.assertEqual(self.run_test()['state'], 'guard_blocked')
        self.assertFalse(self.posts())

    def test_journal_clear_failure_does_not_claim_completion(self):
        with patch.object(runner, '_remove_pending', side_effect=OSError('denied')):
            self.assertEqual(self.run_test()['state'], 'submitted_unknown')
        self.assertTrue(runner.guard_status(self.temp.name)['blocked'])
        self.assertEqual(len(self.posts()), 1)

    def test_history_failure_and_timeout(self):
        self.server.routes['GET', '/history/' + JOB] = {JOB: {'status': {'status_str': 'error'}}}
        self.assertEqual(self.run_test()['state'], 'failed')
        self.server.log.clear()
        self.server.routes['GET', '/history/' + JOB] = {}
        with patch.object(runner.time, 'sleep', side_effect=TimeoutError):
            self.assertEqual(self.run_test()['state'], 'submitted_unknown')
        self.assertEqual(len(self.posts()), 1)


if __name__ == '__main__':
    unittest.main()
