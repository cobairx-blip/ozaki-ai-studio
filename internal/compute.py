"""Адаптер ComfyUI. Python 3.10+, стандартная библиотека.

Из корня студии запускайте python -m internal.compute probe [--port 8188].
Проверка читает сводку устройств и два списка загрузчиков с 127.0.0.1.
detected означает наличие GPU и имён моделей, без проверки весов и графов.
partial означает неполный список. cpu_only, unknown_device и no_models
обозначают CPU, неопределённый тип ускорителя и отсутствие моделей.
offline, invalid_response и invalid_port требуют проверки подключения.
vram_mb — полная видеопамять выбранного устройства в МиБ, не остаток.
wan и flux — предположения по именам файлов. Имена и пути в отчёт не входят.

Отдельный тест только на доверенном компьютере с запущенным ComfyUI
    python -m internal.compute test --confirm --output <существующая_папка>
Одна попытка EmptyImage → PreviewImage. Файл 64 × 64. В ComfyUI остаются
временный файл и история теста. При submitted_error проверьте очередь
до повторной команды. Для автономной проверки на имитаторе используйте
python -m unittest test_compute. Внешние исполнители не подключены.
"""
import argparse
from contextlib import closing
import http.client
import json
from pathlib import Path
import re
import secrets
import struct
import threading
import time
import uuid
import zlib

_HOST = "127.0.0.1"
_TIMEOUT = 1.5
_PROBE_SECONDS = 3.5
_TEST_SECONDS = 15.0
_LIMIT = 2 * 1024 * 1024
_FAILED = (OSError, ValueError, TypeError, http.client.HTTPException, RecursionError, zlib.error)
_GATE = threading.Lock()
_ROUTES = {"/system_stats", "/prompt", "/object_info/CheckpointLoaderSimple",
           "/object_info/UNETLoader", "/object_info/EmptyImage", "/object_info/PreviewImage"}
_PREVIEW = r"ComfyUI_temp_[a-zA-Z0-9_-]{1,80}\.png"
_HISTORY = r"/history/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_ACCELERATORS = {"cuda", "hip", "rocm", "xpu", "mps", "directml", "vulkan", "dml"}


def _port_ok(port):
    return type(port) is int and 1 <= port <= 65535


def _local(port, endpoint, deadline, *, submit=False, png=False):
    """No environment proxy, DNS name, cookies, URL parsing or automatic redirects."""
    if not _port_ok(port) or not (
            endpoint in _ROUTES or re.fullmatch(_HISTORY, endpoint)
            or (png and re.fullmatch(r"/view\?type=temp&filename=" + _PREVIEW, endpoint))):
        raise ValueError("unavailable endpoint")
    data = None
    if submit:
        if endpoint != "/prompt":
            raise ValueError("only the built-in diagnostic")
        # Only this exact pair of nodes is eligible for submission, with no external data.
        data = json.dumps({"prompt": {
            "1": {"class_type": "EmptyImage", "inputs": {
                "width": 64, "height": 64, "batch_size": 1, "color": 65535}},
            "2": {"class_type": "PreviewImage", "inputs": {"images": ["1", 0]}}
        }}).encode("ascii")
    timeout = min(_TIMEOUT, deadline - time.monotonic())
    if timeout <= 0:
        raise TimeoutError
    headers = {"Accept": "image/png" if png else "application/json", "Connection": "close"}
    if data:
        headers["Content-Type"] = "application/json"
    with closing(http.client.HTTPConnection(_HOST, port, timeout=timeout)) as client:
        client.request("POST" if data else "GET", endpoint, body=data, headers=headers)
        with client.getresponse() as response:
            if response.status != 200 or (response.length or 0) > _LIMIT:
                raise ValueError("unexpected response")
            payload = bytearray()
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                part = response.read1(min(_LIMIT + 1 - len(payload), 65536))
                if not part:
                    break
                payload.extend(part)
                if len(payload) > _LIMIT:
                    raise ValueError("response too large")
            if response.length:
                raise ValueError("truncated response")
    if png:
        return bytes(payload)
    obj = json.loads(payload)
    if not isinstance(obj, dict):
        raise ValueError("object expected")
    return obj


def _empty(state, detail):
    return dict(online=False, gpu=False, device="", vram_mb=0, models=0, wan=False,
                flux=False, state=state, detail=detail)


def _devices(stats):
    devices = stats.get("devices")
    if not isinstance(devices, list) or not isinstance(stats.get("system", {}), dict):
        raise ValueError("unexpected stats")
    label, vr, gpu = "", 0, False
    for device in devices:
        if not isinstance(device, dict):
            continue
        kind = str(device.get("type", "")).lower().split(":")[0]
        if kind == "cpu" and not gpu:
            label = "CPU"
        elif kind in _ACCELERATORS:
            total = device.get("vram_total")
            memory = total // (1 << 20) if type(total) is int and 0 < total < 1 << 60 else 0
            if not gpu or memory > vr:
                label, vr, gpu = kind.upper(), memory, True
    return dict(device=label, vram_mb=vr, gpu=gpu)


def _models(obj, node, field):
    try:
        spec = obj[node]["input"]["required"][field]
        options = spec[1]["options"] if spec[0] == "COMBO" else spec[0]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("unsupported loader") from exc
    if not isinstance(options, list) or any(not isinstance(n, str) for n in options):
        raise ValueError("unsupported choices")
    return {n.strip().replace("\\", "/").casefold() for n in options if n.strip()}


def probe(port=8188):
    """Read only device and model metadata. Never load model weights or queue a job."""
    if not _port_ok(port):
        return _empty("invalid_port", "Укажите целый номер порта от 1 до 65535.")
    end = time.monotonic() + _PROBE_SECONDS
    try:
        hw = _devices(_local(port, "/system_stats", end))
    except (OSError, http.client.HTTPException):
        return _empty("offline", "Нет ответа от локального ComfyUI.")
    except _FAILED:
        return _empty("invalid_response", "Не удалось подтвердить ответ ComfyUI.")
    names = set()
    partial = False
    for node, field in (("CheckpointLoaderSimple", "ckpt_name"), ("UNETLoader", "unet_name")):
        try:
            names.update(_models(_local(port, "/object_info/" + node, end), node, field))
        except _FAILED:
            partial = True
    basenames = [n.rsplit("/", 1)[-1] for n in names]
    wan = any(re.search(r"(?<![a-z])wan(?:video)?(?![a-z])", n) for n in basenames)
    flux = any(re.search(r"(?<![a-z])flux(?![a-z])", n) for n in basenames)
    if partial:
        state, detail = "partial", "Список моделей может быть неполным. Проверьте оба загрузчика."
    elif hw["device"] == "CPU":
        state, detail = "cpu_only", "ComfyUI сообщает о работе на CPU."
    elif not hw["gpu"]:
        state, detail = "unknown_device", "Тип ускорителя не определён."
    elif not names:
        state, detail = "no_models", "GPU обнаружен. Оба списка моделей пусты."
    else:
        state, detail = "detected", "GPU и имена моделей обнаружены. Загрузка весов не проверена."
    return dict(online=True, **hw, models=len(names), wan=wan, flux=flux, state=state, detail=detail)


def simulate(mode="offline"):
    """Synthetic states only. No connection and no real model or GPU operation."""
    cases = {
        "offline": ("offline", "Связь отключена.", {}),
        "error": ("gpu_error", "Ошибка ускорителя.", {"online": True}),
        "cpu": ("cpu_only", "Доступен только CPU.", {"online": True, "device": "CPU"}),
        "low_vram": ("detected", "Мало видеопамяти.", {"vram_mb": 2048}),
        "gpu": ("detected", "GPU и обе модели доступны.", {"vram_mb": 24576}),
    }
    state, text, fields = cases.get(mode, ("invalid_mode", "Неизвестный режим.", {}))
    result = _empty(state, "Имитация. " + text)
    if "vram_mb" in fields:
        result.update(online=True, device="CUDA", gpu=True, wan=True, flux=True, models=2)
    result.update(fields, simulation=True)
    return result


def validate_profile(profile, status):
    """Check declared local assumptions, never issue a permit, submit or reserve."""
    def result(state, detail, ok=False):
        return dict(ok=ok, state=state, detail=detail, can_run=False)

    allowed = {"family", "min_vram_mb", "executor", "cost"}
    if not isinstance(profile, dict) or set(profile) - allowed or not isinstance(status, dict):
        return result("invalid_profile", "Указаны неподдерживаемые параметры.")
    price = profile.get("cost", 0)
    if profile.get("executor", "local") != "local" or type(price) not in (int, float) or price != 0:
        return result("blocked", "Внешние исполнители и платные операции отключены.")
    family, minimum = profile.get("family"), profile.get("min_vram_mb", 0)
    if family not in ("wan", "flux") or type(minimum) is not int or minimum < 0:
        return result("invalid_profile", "Проверьте семейство модели и требуемую видеопамять.")
    if status.get("online") is not True:
        return result("offline", "Нет подключения к ComfyUI.")
    if status.get("gpu") is not True:
        return result("no_gpu", "Нет подтверждённого GPU.")
    if status.get("state") == "partial":
        return result("partial", "Сначала проверьте оба списка моделей.")
    if status.get("state") != "detected" or status.get(family) is not True:
        return result("model_missing", "Нужное семейство не найдено по именам моделей.")
    memory = status.get("vram_mb")
    if type(memory) is not int or memory <= 0 or memory < minimum:
        return result("vram", "Объём видеопамяти неизвестен или ниже заданного.")
    return result("matched", "Предварительные параметры совпадают. Запуск отключён.", True)


def _clean_preview(blob):
    """Check CRCs and all pixels of the expected cyan swatch. Strip optional metadata."""
    signature = b"\x89PNG\r\n\x1a\n"
    header = struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0)
    if not blob.startswith(signature):
        raise ValueError("not PNG")
    pos, compressed = 8, bytearray()
    while pos + 12 <= len(blob):
        length = int.from_bytes(blob[pos:pos+4], "big")
        kind = blob[pos+4:pos+8]
        stop = pos + 8 + length
        data = blob[pos+8:stop]
        if stop + 4 > len(blob) or zlib.crc32(kind + data) != int.from_bytes(blob[stop:stop+4], "big"):
            raise ValueError("PNG checksum")
        if pos == 8 and (kind != b"IHDR" or data != header):
            raise ValueError("expected 64x64 RGB")
        if kind == b"IDAT":
            compressed.extend(data)
        elif kind == b"IEND":
            if length or stop + 4 != len(blob):
                raise ValueError("invalid PNG ending")
            break
        elif pos != 8 and not kind[:1].islower():
            raise ValueError("unsupported PNG")
        pos = stop + 4
    else:
        raise ValueError("truncated PNG")
    decoder = zlib.decompressobj()
    raw = decoder.decompress(compressed, 64 * 193 + 1)
    if len(raw) != 64 * 193 or not decoder.eof or decoder.unused_data:
        raise ValueError("invalid pixel data")
    # A solid RGB field permits exact validation even with adaptive PNG filters.
    pixel = b"\x00\xff\xff"
    for y in range(64):
        row = raw[y*193:(y+1)*193]
        method = row[0]
        if method > 4:
            raise ValueError("invalid PNG filter")
        for x in range(192):
            v = pixel[x % 3]
            left, above = (v if x >= 3 else 0), (v if y else 0)
            predictor = (0, left, above, (left+above)//2, max(left, above))[method]
            if row[x+1] != v - predictor:
                raise ValueError("unexpected pixel")

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return signature + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def _outcome(state, text, file=""):
    return dict(ok=state == "verified", state=state, detail=text, file=file)


def tech_test(output_dir, port=8188, *, confirm=False):
    """One explicitly requested 64px diagnostic on the operator's trusted local instance."""
    if confirm is not True:
        return _outcome("confirmation_required", "Техтест выполняется только по явной команде.")
    if not _port_ok(port):
        return _outcome("invalid_port", "Неверный порт.")
    if not _GATE.acquire(blocking=False):
        return _outcome("busy", "Дождитесь окончания текущего теста.")
    phase = "preflight"
    try:
        dest = Path(output_dir)
        if str(dest).startswith(("//", "\\\\")) or not dest.is_dir():
            return _outcome("output", "Выберите существующую локальную папку.")
        end = time.monotonic() + _TEST_SECONDS
        stats = _local(port, "/system_stats", end)
        _devices(stats)
        for name in ("EmptyImage", "PreviewImage"):
            info = _local(port, "/object_info/" + name, end).get(name)
            if not isinstance(info, dict) or info.get("python_module") not in (
                    "nodes", "comfy_extras.nodes_images", "comfy_extras.nodes_image"):
                return _outcome("unsupported", "Встроенные узлы не подтверждены.")
        view = _local(port, "/prompt", end).get("exec_info")
        remaining = view.get("queue_remaining") if isinstance(view, dict) else None
        if type(remaining) is not int or remaining != 0:
            return _outcome("busy", "Очередь занята или её состояние неизвестно.")
        phase = "submitted"
        job = _local(port, "/prompt", end, submit=True).get("prompt_id")
        if not isinstance(job, str) or str(uuid.UUID(job)) != job:
            raise ValueError("invalid job identifier")
        while time.monotonic() < end:
            item = _local(port, "/history/" + job, end).get(job)
            if item is None:
                time.sleep(0.25)
                continue
            if not isinstance(item, dict):
                raise ValueError("invalid history")
            status = item.get("status")
            if not isinstance(status, dict) or status.get("completed") is not True or status.get("status_str") != "success":
                return _outcome("failed", "ComfyUI не подтвердил завершение теста.")
            phase = "preview"
            try:
                [record] = item["outputs"]["2"]["images"]
                filename = record["filename"]
                if record["type"] != "temp" or record.get("subfolder", "") != "":
                    raise ValueError("invalid location")
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("invalid preview") from exc
            if not isinstance(filename, str) or not re.fullmatch(_PREVIEW, filename):
                raise ValueError("invalid file")
            clean = _clean_preview(_local(port, "/view?type=temp&filename=" + filename, end, png=True))
            phase = "write"
            target = dest / ("comfy_test_" + secrets.token_hex(6) + ".png")
            with target.open("xb") as f:
                f.write(clean)
            return _outcome("verified", "Проверены очередь и все пиксели PNG 64 × 64. Модели не запускались.", target.name)
        raise TimeoutError
    except _FAILED:
        messages = {
            "preflight": "Локальный ComfyUI не подтвердил готовность. Задание не отправлено.",
            "submitted": "Статус задания неизвестен. Сначала проверьте очередь ComfyUI.",
            "preview": "Изображение не прошло проверку.",
            "write": "Не удалось сохранить новый файл.",
        }
        return _outcome(phase + "_error", messages[phase])
    finally:
        _GATE.release()


def _main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("probe", "test"))
    parser.add_argument("--port", type=int, default=8188)
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.action == "test":
        if args.output is None:
            parser.error("--output is required for test")
        report = tech_test(args.output, args.port, confirm=args.confirm)
    else:
        report = probe(args.port)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok", report.get("online")) else 1


if __name__ == "__main__":
    raise SystemExit(_main())
