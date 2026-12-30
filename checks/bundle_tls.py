"""Preserve the TLS policy supplied alongside ssl.py on patched Python builds."""
from pathlib import Path
import shutil
import ssl
import sys


def install(directory):
    destination = Path(directory) / "_internal"
    if not (destination / "_ssl.pyd").is_file():
        raise RuntimeError("Missing Windows TLS module")
    policy = Path(ssl.__file__).with_name("codex-rejected-cas.pem")
    if policy.is_file():
        bundled = destination / policy.name
        shutil.copyfile(policy, bundled)
        if policy.read_bytes() != bundled.read_bytes():
            raise RuntimeError("TLS policy copy failed")


if __name__ == "__main__":
    install(sys.argv[1])
