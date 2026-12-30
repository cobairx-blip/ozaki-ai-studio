"""Linux, offline. Fake Git, venv, GPU and official examples. No external connections."""
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import examples


class Offline(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)

    def test_examples(self):
        for name, (filename, nodes) in examples.FILES.items():
            dest = self.temp / name
            data = json.dumps({"nodes": [], "links": [], "definitions": {"subgraphs": [
                {"nodes": [{"id": i, "type": n} for i, n in enumerate(nodes)]}]}}).encode()
            with patch.object(examples, "obtain", side_effect=[data, b"MIT License\nCopyright fixture"]) as reader:
                result = examples.manage("fetch", name, dest)
                self.assertEqual(reader.call_count, 2)
                self.assertEqual(result, examples.manage("verify", name, dest))
                self.assertEqual(reader.call_count, 2)
                with self.assertRaises(ValueError):
                    examples.manage("fetch", name, dest)
                (dest / filename).write_bytes(data+b" ")
                with self.assertRaises(ValueError):
                    examples.manage("verify", name, dest)
            with self.assertRaises(ValueError):
                examples.inspect_example(name, b'{"nodes":[],"links":[]}', b"MIT License\nCopyright")

    def test_fixed_urls(self):
        with patch.object(examples.http.client, "HTTPSConnection") as ctor:
            mock = ctor.return_value
            mock.getresponse.return_value.status = 302
            with self.assertRaises(ValueError):
                examples.obtain("LICENSE")
            ctor.assert_called_once_with("raw.githubusercontent.com", timeout=15)
            mock.request.assert_called_once_with("GET", "/Comfy-Org/workflow_templates/" + examples.REV + "/LICENSE")
            with self.assertRaises(ValueError):
                examples.obtain("anything_else")
            ctor.assert_called_once()

    @unittest.skipIf(os.name != "posix" or getattr(os, "geteuid", lambda: 0)() == 0,
                     "Requires non-root Linux")
    def test_lifecycle(self):
        base = self.temp / "work space"
        repo = self.temp / "git repo"
        venv = self.temp / "mock env"
        repo.mkdir()
        (venv / "bin").mkdir(parents=True)
        (venv / "pyvenv.cfg").touch()
        fake_git = self.temp / "git"
        fake_git.write_text("""#!/usr/bin/env bash
set -eu
case "$*" in
  *rev-parse*) printf '%s\\n' "${REV:-908b255d84823bcd8449ce149bdd1ef3706a6490}" ;;
  *cat-file*) exit 0 ;;
  *show*) echo torch ;;
  *archive*) cat "$FIX/archive.tar" ;;
  *) exit 2 ;;
esac
""")
        fake_git.chmod(0o700)
        with tarfile.open(self.temp / "archive.tar", "w") as tar:
            item = tarfile.TarInfo("main.py")
            item.size = 1
            tar.addfile(item, io.BytesIO(b"#"))
        python = venv / "bin" / "python"
        python.write_text("""#!/usr/bin/env bash
set -eu
if [[ $1 == -I ]]; then
  cat > "$FIX/preflight.py"
  exit 0
fi
test -f main.py
printf '%s\\n' "$@" > "$FIX/options"
""")
        python.chmod(0o700)
        env = dict(os.environ, PATH=str(self.temp) + ":" + os.environ["PATH"], FIX=str(self.temp), REV="")

        def run(action, code=0):
            process = subprocess.run(["bash", Path(__file__).with_name("node.sh"), action, repo, venv, base],
                                     env=env, capture_output=True, timeout=10)
            self.assertEqual(process.returncode, code, process.stderr)
        run("verify")
        compile((self.temp / "preflight.py").read_text(), "<preflight>", "exec")
        self.assertFalse(base.exists())
        run("setup")
        run("setup", 1)
        run("start")
        options = (self.temp / "options").read_text().splitlines()
        self.assertEqual(options[options.index("--listen")+1], "127.0.0.1")
        self.assertEqual(options[options.index("--port")+1], "8188")
        self.assertIn("--offline", options)
        self.assertIn("--disable-all-custom-nodes", options)
        self.assertNotIn("--enable-manager", options)
        self.assertFalse(list((base / "runs").iterdir()))
        env["REV"] = "wrong"
        run("start", 1)


if __name__ == "__main__":
    unittest.main()
