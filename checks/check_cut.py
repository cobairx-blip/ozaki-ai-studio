"""Offline CPU acceptance of the archived Key A/B demo. Usage: check_cut.py DEMO NEW_DIR."""
import argparse
from array import array
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from internal.catalog import digest
from internal.media import ffmpeg


PILOT = "98d53977b60587162b28fec85e6da980f54a9f9a215e71b65a354eb2bd257597"
CUT = (("S10", "A", 0, 72), ("S20", "B", 72, 168), ("S30", "A", 168, 240))
SAMPLES = 48000 // 24


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def source(name):
    return ["-hwaccel", "none", "-threads", "2", "-protocol_whitelist", "file", "-i", name]


def run(binary, folder, args):
    cmd = [binary, "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-n",
           "-filter_complex_threads", "1", *args]
    proc = subprocess.run(cmd, cwd=folder, capture_output=True, timeout=120)
    require(proc.returncode == 0, "FFmpeg failed at " + args[-1] +
            " (exit " + str(proc.returncode) + ")")
    return proc.stdout


def read_clip(binary, folder, name, marker):
    # Keep only one SHA-256 per decoded frame. AAC can pad its final packet.
    data = run(binary, folder, source(name) + [
        "-map", "0:v:0", "-pix_fmt", "yuv420p", "-c:v", "rawvideo", "-threads", "1",
        "-fps_mode", "passthrough", "-f", "framehash", "-hash", "sha256", "pipe:1"])
    lines = data.decode("ascii")
    require(re.search(r"#tb 0:\s*1/24\s", lines) and
            re.search(r"#dimensions 0:\s*360x640\s", lines), name + " wrong video profile")
    frames = []
    for line in lines.splitlines():
        if not line or line.startswith("#"):
            continue
        _, _, pts, duration, _, frame_hash = map(str.strip, line.split(","))
        require(int(pts) == len(frames) and int(duration) == 1, name + " invalid timestamp")
        frames.append(frame_hash)
    require(len(frames) == 240, name + " wrong frame count")
    audio = run(binary, folder, source(name) + [
        "-map", "0:a:0", "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1"])
    count = len(audio) // 2
    require(count == 480000 if name.endswith(".nut") else 480000 <= count < 481024,
            name + " wrong audio duration")
    audio = audio[:960000]
    pcm = array("h", audio)
    if sys.byteorder != "little":
        pcm.byteswap()
    peak = max(range(len(pcm)), key=lambda i: abs(pcm[i]))
    require(pcm[peak] and abs(peak - marker * SAMPLES) <= SAMPLES, name + " click out of sync")
    info = dict(sha256=digest(folder / name), frames=len(frames), samples_48k=len(pcm),
                padding_samples=count - len(pcm), peak_sample=peak, peak_s16=abs(pcm[peak]),
                peak_frame=peak // SAMPLES, expected_frame=marker,
                video_sha256=sha("".join(frames).encode()), pcm_sha256=sha(audio))
    return frames, audio, info


def assemble(binary, folder):
    args, graph, shots = [], [], []
    for i, (shot, take, start, end) in enumerate(CUT):
        name = f"Key_{take}.mp4"
        args.extend(source(name))
        shots.append(dict(id=shot, source=name, frames=[start, end]))
        graph += [f"[{i}:v]trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS[v{i}]",
                  f"[{i}:a]atrim=start_sample={start*SAMPLES}:end_sample={end*SAMPLES},"
                  f"asetpts=PTS-STARTPTS[a{i}]"]
    graph.append("[v0][a0][v1][a1][v2][a2]concat=n=3:v=1:a=1[v][a]")
    master = args + ["-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
                     "-r", "24", "-pix_fmt", "yuv420p", "-threads", "2", "-c:v", "ffv1",
                     "-g", "1", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "1", "Key_ABA.nut"]
    export = source("Key_ABA.nut") + ["-map", "0:v:0", "-map", "0:a:0", "-map_metadata", "-1",
              "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-ar", "48000", "-movflags", "+faststart", "Key_ABA.mp4"]
    recipe = dict(schema="ozaki-cpu-cut/1", fps=[24, 1], dimensions=[360, 640], audio_hz=48000,
                  ranges="zero-based half-open on full MP4 timeline", shots=shots,
                  rollback="Key_A.mp4", ffmpeg_args=[master, export])
    (folder / "cut.json").write_text(json.dumps(recipe, indent=2), encoding="utf-8")
    for command in recipe["ffmpeg_args"]:
        run(binary, folder, command)


def check(demo, out):
    binary = ffmpeg()
    require(binary, "FFmpeg required")
    require(not any((p / ".git").exists() for p in out.parents), "Choose a folder outside Git")
    html = (demo / "Studio_Pilot.html").read_bytes()
    require(len(html) == 686892 and sha(html) == PILOT, "Unexpected demo revision")
    clips = re.findall(rb'([AB]):"data:video/mp4;base64,([A-Za-z0-9+/=]+)"', html)
    require([label for label, _ in clips] == [b"A", b"B"], "Missing embedded clips")
    out.mkdir(parents=True, exist_ok=False)
    building = out / "building"
    building.mkdir()
    for label, payload in clips:
        name = "Key_" + label.decode() + ".mp4"
        original = base64.b64decode(payload, validate=True)
        require(original == (demo / name).read_bytes(), "Embedded file differs from " + name)
        (building / name).write_bytes(original)
    assemble(binary, building)
    folder = building.rename(out / "reopened")
    recipe = json.loads((folder / "cut.json").read_bytes())
    inputs = {k: read_clip(binary, folder, f"Key_{k}.mp4", marker)
              for k, marker in (("A", 128), ("B", 136))}
    frames, audio, master = read_clip(binary, folder, "Key_ABA.nut", 136)
    _, _, export = read_clip(binary, folder, "Key_ABA.mp4", 136)
    verified = {}
    for item in recipe["shots"]:
        start, end = item["frames"]
        src_frames, src_audio, _ = inputs[Path(item["source"]).stem[-1]]
        region = slice(start * SAMPLES * 2, end * SAMPLES * 2)
        require(src_frames[start:end] == frames[start:end] and src_audio[region] == audio[region],
                item["id"] + " differs from expected source")
        verified[item["id"]] = dict(matching_frames=end-start, matching_samples=(end-start)*SAMPLES)
    changed = sum(a != b for a, b in zip(inputs["A"][0], frames))
    require(0 < changed <= 96, "No visible edit or unexpected changes outside S20")
    for k, (_, _, info) in inputs.items():
        require(digest(demo / f"Key_{k}.mp4") == info["sha256"], "Source changed")
    report = dict(ok=True, cost=0, pilot_sha256=PILOT, embedded_identical=True,
                  reopened=True, input_A=inputs["A"][2], input_B=inputs["B"][2],
                  lossless_master=master, mp4_preview=export, exact_master_matches=verified,
                  changed_frames_vs_A=changed, recipe_sha256=digest(folder / "cut.json"))
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("demo", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        check(args.demo.resolve(), args.output.resolve())
    except (OSError, subprocess.TimeoutExpired) as exc:
        sys.exit("CPU cut failed: " + type(exc).__name__)
    except ValueError as exc:
        sys.exit("CPU cut failed: " + str(exc))
