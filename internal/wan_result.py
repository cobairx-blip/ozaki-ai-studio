"""Retrieve a completed neutral Wan test from trusted loopback ComfyUI.

This checks the job graph, returned location, transfer size, MP4 signature and
FFmpeg decoding. A decoded video is not evidence that either LoRA was applied.
"""
from contextlib import closing
from pathlib import Path
import http.client
import re
import secrets
import subprocess
import time
import uuid

from internal import media
from internal.catalog import digest
from internal.compute import _local, _port_ok
from internal.wan_runner import _canonical

_MAX_BYTES = 128 * 1024 * 1024
_TIMEOUT = 120.0
_SOCKET_TIMEOUT = 5.0
_FILENAME = re.compile(r"ozaki_neutral_test_[0-9]{5,10}_\.mp4\Z")


def _inspect(path):
    binary = media.ffmpeg()
    if not binary:
        raise RuntimeError("Для проверки результата требуется FFmpeg.")
    result = subprocess.run([binary, "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
                             "-format_whitelist", "mov", "-i", str(path), "-map", "0:v:0",
                             "-f", "null", "-"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=45, check=False)
    if result.returncode:
        raise ValueError("FFmpeg не смог декодировать видео.")
    return {"bytes": path.stat().st_size, "sha256": digest(path)}


def _record(history, job):
    item = history.get(job)
    if not isinstance(item, dict):
        raise ValueError("История задания недоступна.")
    status = item.get("status")
    if not isinstance(status, dict) or status.get("status_str") != "success" or status.get("completed") is not True:
        raise ValueError("Задание не подтверждено как завершённое.")
    prompt = item.get("prompt")
    if not isinstance(prompt, list) or len(prompt) < 3 or prompt[1] != job:
        raise ValueError("Нет исходного графа задания.")
    _canonical(prompt[2])
    try:
        records = item["outputs"]["108"]["images"]
        if not isinstance(records, list) or len(records) != 1:
            raise ValueError("Ожидался один видеофайл.")
        record = records[0]
        name = record["filename"]
        if record["type"] != "output" or record.get("subfolder", "") != "":
            raise ValueError("Недопустимое расположение результата.")
    except (KeyError, TypeError) as exc:
        raise ValueError("Нет результата SaveVideo.") from exc
    if not isinstance(name, str) or not _FILENAME.fullmatch(name):
        raise ValueError("Недопустимое имя результата.")
    return name


def _download(port, filename, out, deadline):
    timeout = min(_SOCKET_TIMEOUT, deadline - time.monotonic())
    if timeout <= 0:
        raise TimeoutError
    # Filename was constrained to ASCII and cannot introduce query parameters.
    path = "/view?type=output&filename=" + filename
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)) as conn:
        conn.request("GET", path, headers={"Accept": "video/mp4", "Connection": "close"})
        with conn.getresponse() as response:
            if response.status != 200 or response.getheader("Content-Type", "").split(";")[0].strip().lower() != "video/mp4":
                raise ValueError("Узел не вернул MP4.")
            if response.length is None or not 16 <= response.length <= _MAX_BYTES:
                raise ValueError("Размер видео неизвестен или превышает лимит.")
            size = response.length
            written = 0
            while response.length:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                chunk = response.read1(min(response.length, 65536))
                if not chunk:
                    raise ValueError("Передача видео прервалась.")
                written += len(chunk)
                out.write(chunk)
    if written != size:
        raise ValueError("Размер сохранённого файла не совпадает.")


def retrieve(job, output_dir, port=8188):
    """Retrieve exactly one completed neutral test without overwriting files.

    The caller supplies a local existing directory. The resulting file remains
    separate from the catalog until the caller explicitly integrates it.
    """
    if not isinstance(job, str):
        raise ValueError("Неверный идентификатор задания.")
    try:
        if str(uuid.UUID(job)) != job:
            raise ValueError
    except (ValueError, AttributeError):
        raise ValueError("Неверный идентификатор задания.") from None
    if not _port_ok(port):
        raise ValueError("Неверный порт.")
    raw = str(output_dir)
    dest_dir = Path(output_dir)
    if raw.startswith(("//", "\\\\")) or not dest_dir.is_absolute() or dest_dir.is_symlink() or not dest_dir.is_dir():
        raise ValueError("Выберите существующий локальный каталог.")
    dest_dir = dest_dir.resolve(strict=True)
    deadline = time.monotonic() + _TIMEOUT
    name = _record(_local(port, "/history/" + job, deadline), job)
    output = dest_dir / ("wan_neutral_" + secrets.token_hex(12) + ".mp4")
    created = False
    try:
        with output.open("xb") as out:
            created = True
            _download(port, name, out, deadline)
        with output.open("rb") as f:
            header = f.read(12)
        if header[4:8] != b"ftyp":
            raise ValueError("Полученный файл не имеет заголовка MP4.")
        details = _inspect(output)
        return {"path": str(output), "bytes": details["bytes"], "sha256": details["sha256"],
                "detail": "Видео получено и декодировано. Применение LoRA требует проверки журнала."}
    except Exception:
        # The path was freshly randomized and created exclusively by this call.
        if created:
            output.unlink(missing_ok=True)
        raise
