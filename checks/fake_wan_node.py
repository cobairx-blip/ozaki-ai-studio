"""Local operator smoke test. Fake responses, no inference or external access."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys

JOB = '13374242-ff23-4083-8547-2613e823876a'
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def send_json(self, obj):
        data = json.dumps(obj).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        if self.path == '/system_stats':
            return self.send_json({'devices':[{'type':'cuda','vram_total':24 * 1024**3}]})
        if self.path == '/prompt':
            return self.send_json({'exec_info':{'queue_remaining':0}})
        if self.path.startswith('/object_info/'):
            node = self.path.rsplit('/', 1)[-1]
            field = {'CheckpointLoaderSimple':'ckpt_name','UNETLoader':'unet_name'}.get(node)
            return self.send_json({node:{'input':{'required':{field:[['wan_high.safetensors'],{}]}}}} if field else {})
        if self.path == '/history/' + JOB:
            return self.send_json({JOB:{'status':{'completed':True,'status_str':'success'},
                'prompt':[0, JOB, self.server.graph],
                'outputs':{'108':{'images':[{'filename':'ozaki_neutral_test_00001_.mp4',
                                              'type':'output','subfolder':''}]}}}})
        if self.path == '/view?type=output&filename=ozaki_neutral_test_00001_.mp4':
            data = self.server.fixture.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_error(404)
    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        if self.path != '/prompt' or length < 2 or length > 65536:
            return self.send_error(400)
        data = json.loads(self.rfile.read(length))
        if not isinstance(data.get('prompt'), dict):
            return self.send_error(400)
        self.server.graph = data['prompt']
        return self.send_json({'prompt_id':JOB})

if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
        raise SystemExit('Provide an existing local synthetic MP4 fixture.')
    with ThreadingHTTPServer(('127.0.0.1', 18188), Handler) as server:
        server.fixture = Path(sys.argv[1]).resolve(strict=True)
        server.graph = {}
        print('Simulated ComfyUI on 127.0.0.1:18188. No GPU; no video.', flush=True)
        server.serve_forever()
