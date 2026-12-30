"""Copy or inspect two pinned ComfyUI examples. No graph submission or model downloads."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess

REV = "413543c5d469526da711a17f47ca27565c129525"
FILES = {
    "wan": ("video_wan2_2_14B_i2v.json", {"LoadImage", "UNETLoader", "WanImageToVideo", "SaveVideo"}),
    "flux": ("flux_schnell.json", {"CheckpointLoaderSimple", "CLIPTextEncode", "SaveImage"}),
}
LIMIT = 4 << 20


def obtain(path, repo=None):
    if path not in {"LICENSE", *("templates/" + file for file, _ in FILES.values())}:
        raise ValueError("Unknown resource")
    if repo is not None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="")
        raw = subprocess.check_output(["git", "--no-replace-objects", "-c", "protocol.allow=never",
                                       "-C", str(repo), "cat-file", "blob", REV + ":" + path],
                                      env=env, timeout=15)
    else:
        conn = http.client.HTTPSConnection("raw.githubusercontent.com", timeout=15)
        try:
            conn.request("GET", "/Comfy-Org/workflow_templates/" + REV + "/" + path)
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError(f"GitHub returned {response.status}. No fallback.")
            raw = response.read(LIMIT+1)
            if response.length:
                raise ValueError("Incomplete response")
        finally:
            conn.close()
    if not raw or len(raw) > LIMIT:
        raise ValueError("Unexpected file size")
    return raw


def inspect_example(key, graph, license_text):
    if not license_text.lstrip().startswith(b"MIT License") or b"Copyright" not in license_text:
        raise ValueError("Unexpected license")
    obj = json.loads(graph)
    if not isinstance(obj, dict) or not isinstance(obj.get("nodes"), list) or not isinstance(obj.get("links"), list):
        raise ValueError("Expected a UI workflow")
    found = set()

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("type"), str) and "id" in x:
                found.add(x["type"])
            for child in x.values():
                walk(child)
        elif isinstance(x, list):
            for child in x:
                walk(child)
    walk(obj)
    file, expected = FILES[key]
    if not expected.issubset(found):
        raise ValueError("Missing expected workflow nodes")
    return {"file": file, "repository": "Comfy-Org/workflow_templates", "revision": REV,
            "sha256": hashlib.sha256(graph).hexdigest(), "license": "MIT",
            "license_sha256": hashlib.sha256(license_text).hexdigest(), "expected_nodes": sorted(expected)}


def manage(action, key, dest, repo=None):
    filename = FILES[key][0]
    path, license_path = dest / filename, dest / "LICENSE"
    receipt = dest / "source.json"
    if action == "verify":
        for p in (path, license_path, receipt):
            if not p.is_file() or p.is_symlink() or p.stat().st_size > LIMIT:
                raise ValueError("Unexpected files")
        graph, license_text = path.read_bytes(), license_path.read_bytes()
        result = inspect_example(key, graph, license_text)
        if result != json.loads(receipt.read_bytes()):
            raise ValueError("Files do not match the recorded source")
        if repo is not None:
            if graph != obtain("templates/" + filename, repo) or license_text != obtain("LICENSE", repo):
                raise ValueError("Files differ from pinned Git objects")
        return result
    if action != "fetch" or dest.exists() or dest.is_symlink():
        raise ValueError("Use a new directory")
    graph = obtain("templates/" + filename, repo)
    license_text = obtain("LICENSE", repo)
    result = inspect_example(key, graph, license_text)
    dest.mkdir(mode=0o700, exist_ok=False)
    for file, payload in [(path, graph), (license_path, license_text),
                          (receipt, (json.dumps(result, indent=2)+"\n").encode())]:
        with file.open("xb") as out:
            out.write(payload)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("fetch", "verify"))
    parser.add_argument("name", choices=FILES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--repo", type=Path, help="Read pinned objects in a local workflow_templates clone")
    args = parser.parse_args()
    try:
        print(json.dumps(manage(args.action, args.name, args.directory, args.repo), indent=2))
    except (OSError, ValueError, RecursionError, http.client.HTTPException, subprocess.SubprocessError) as exc:
        raise SystemExit("Example unavailable: " + str(exc))
