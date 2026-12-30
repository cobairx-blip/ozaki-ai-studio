"""Offline synthetic render and read-only inspection of a user-selected clip."""
import json
import os
import shutil
import struct
import subprocess
import time
from pathlib import Path

from internal.catalog import digest


def ffmpeg():
    """The system binary or an opt-in imageio-ffmpeg installation."""
    if os.name == "nt" and os.getenv("LOCALAPPDATA"):
        local = Path(os.environ["LOCALAPPDATA"]) / "OzakiStudio/tools/ffmpeg.exe"
        if local.is_file():
            return str(local)
    binary = shutil.which("ffmpeg", path=os.getenv("PATH", ""))
    if binary:
        return binary
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError, OSError):
        return None


def _diagnostic_gif():
    # 32 x 16 animated scan. Reinitialize a 2-bit GIF palette before each
    # literal pair so every code has fixed length even without an image library.
    data = bytearray(b'GIF89a' + struct.pack('<HHBBB', 32, 16, 0x81, 0, 0))
    data.extend(bytes.fromhex('171b21 354045 75e4bb ffd484'))
    data.extend(b'!\xff\x0bNETSCAPE2.0\x03\x01\0\0\0')
    for n in range(32):
        data.extend(b'!\xf9\x04\0\x06\0\0\0,')
        data.extend(struct.pack('<HHHHBB', 0, 0, 32, 16, 0, 2))
        codes = []
        for y in range(16):
            for x in range(32):
                if x % 2 == 0:
                    codes.append(4)
                codes.append(3 if x == n else 2 if y == 8 and x < n else
                             1 if y % 4 == 0 or x % 4 == 0 else 0)
        codes.append(5)
        bits = sum(v << (i*3) for i, v in enumerate(codes))
        packed = bits.to_bytes((len(codes)*3+7)//8, 'little')
        for i in range(0, len(packed), 255):
            chunk = packed[i:i+255]
            data.append(len(chunk))
            data.extend(chunk)
        data.append(0)
    return data + b';'


def _execute(args, cancelled):
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as proc:
        start = time.monotonic()
        while proc.poll() is None:
            if cancelled() or time.monotonic() - start > 55:
                proc.kill()
                proc.wait()
                raise InterruptedError("Задание остановлено или истёк срок ожидания.")
            time.sleep(.06)
        if proc.returncode:
            raise RuntimeError("FFmpeg не завершил тест. Проверьте кодеки H.264 и AAC.")


def render(binary, path, cancelled):
    """No source path or filter expression comes from the browser."""
    if not binary:
        path.write_bytes(_diagnostic_gif())
        return "GIF • 32 кадра. Для теста MP4 подключите FFmpeg."
    cmd = [binary, "-nostdin", "-v", "error", "-xerror", "-n"]
    _execute(cmd + [
        "-f", "lavfi", "-i", "testsrc2=size=640x320:rate=24:duration=3",
        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=3",
        "-af", "volume=0.10,afade=t=in:d=0.08,afade=t=out:st=2.7:d=0.3",
        "-ac", "2", "-c:a", "aac", "-c:v", "libx264", "-preset", "veryfast",
        "-threads", "2", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-f", "mp4", str(path)], cancelled)
    _execute(cmd + ["-i", str(path), "-map", "0:v:0", "-map", "0:a:0",
                    "-f", "null", "-"], cancelled)
    return "MP4 • 640 × 320 • 24 fps • 3 с • AAC 48 кГц. Декодирование прошло."


def inspect(path):
    """Read a local movie in place. Return technical fields only."""
    path = Path(path).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix.lower() not in {'.mov', '.mp4', '.mkv', '.webm'}:
        raise ValueError("Выберите локальный файл MP4, MOV, MKV или WebM.")
    binary = ffmpeg()
    if not binary:
        raise RuntimeError("Для декодирования подключите FFmpeg.")
    flags = ["-v", "error", "-protocol_whitelist", "file",
             "-format_whitelist", "mov,matroska,webm"]
    probe = shutil.which("ffprobe")
    result = {"bytes": path.stat().st_size, "sha256": digest(path)}
    if probe:
        keys = "stream=codec_type,codec_name,width,height,avg_frame_rate,channels,sample_rate:format=duration"
        info = subprocess.run([probe, *flags, "-show_entries", keys, "-of", "json", str(path)],
                              capture_output=True, timeout=45)
        if info.returncode:
            raise ValueError("ffprobe не прочитал контейнер.")
        result.update(json.loads(info.stdout))
    run = subprocess.run([binary, "-nostdin", "-xerror", *flags, "-i", str(path),
                          "-map", "0:v:0", "-map", "0:a:0?", "-f", "null", "-"],
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=900)
    result["decoded"] = run.returncode == 0
    return result
