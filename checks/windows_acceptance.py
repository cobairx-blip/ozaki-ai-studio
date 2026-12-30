"""CPU-only end-to-end acceptance of an Ozaki EXE. Only uses an isolated test folder."""
import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from internal.media import ffmpeg


def verify_signal(path):
    cmd = [ffmpeg(), "-hide_banner", "-nostdin", "-xerror", "-threads", "2",
           "-hwaccel", "none", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0",
           "-af", "volumedetect", "-progress", "pipe:1", "-f", "null", "-"]
    result = subprocess.run(cmd, capture_output=True, timeout=45, check=True)
    log = result.stderr.decode("utf-8", "replace")
    assert re.search(r"Video: h264.*640x320.*24 fps", log)
    assert re.search(r"Audio: aac.*48000 Hz, stereo", log)
    assert re.search(rb"(?m)^frame=72\s*$", result.stdout)
    peak = float(re.search(r"max_volume: ([-\d.]+) dB", log)[1])
    assert -70 < peak < 0
    return dict(codec="H.264", width=640, height=320, fps=24, frames=72,
                sound="AAC stereo", hz=48000, peak_db=peak,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest())


@contextmanager
def dashboard(browser, exe, folder, width=1366):
    launch = [str(exe), "--no-browser", "--data", str(folder)]
    with subprocess.Popen(launch, stdout=subprocess.PIPE, cwd=folder.parent) as proc:
        page = None
        try:
            url = proc.stdout.readline().decode("ascii").strip().rsplit(" ", 1)[-1]
            if not re.fullmatch(r"http://127\.0\.0\.1:\d+/start/[\w-]+", url):
                raise RuntimeError("Local session not available")
            page = browser.new_page(viewport={"width": width, "height": 840})
            page.set_default_timeout(20000)
            external, errors = [], []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            def local_only(route):
                loc = urlsplit(route.request.url)
                if loc.scheme in ("http", "https") and loc.netloc != urlsplit(url).netloc:
                    external.append(loc.hostname)
                    route.abort()
                else:
                    route.continue_()
            page.route("**/*", local_only)
            page.goto(url)
            expect(page.locator("#stateText")).to_have_text("На связи")
            expect(page.locator("#svcCost strong")).to_contain_text("Не отслеживаются")
            expect(page.locator("#svcFf strong")).to_contain_text("Доступен")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            yield page
            page.click("#stop")
            page.click("#confirmAction")
            expect(page.locator("#stateText")).to_have_text("Остановлена")
            assert proc.wait(15) == 0
            assert not external and not errors
        finally:
            if page:
                page.close()
            if proc.poll() is None:
                proc.terminate()


def test_reference(root):
    path = root / "reference.mp4"
    subprocess.run([ffmpeg(), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "color=c=teal:s=1280x640:r=24:d=76", "-threads", "2",
                    "-c:v", "libx264", "-preset", "ultrafast", "-g", "24", str(path)],
                   check=True, timeout=100)
    return path


def pilot_preview(page, reference, clip, button, expected):
    page.click("[data-panel=pilot]")
    expect(page.locator("#shots article")).to_have_count(6)
    page.click("#treatmentTitle")
    expect(page.locator("#beats article")).to_have_count(9)
    expect(page.locator("#beats article").last).to_contain_text("Пустая доска")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.click("#treatmentTitle")
    if clip:
        page.set_input_files("#inputVideo", clip)
        expect(page.locator("#reference")).to_contain_text("отключено")
        expect(page.locator("#cutB")).to_be_disabled()
    page.set_input_files("#inputVideo", reference)
    expect(page.locator("#reference")).to_contain_text("SHA-256 совпадает", timeout=15000)
    expect(page.locator("#saveEdit")).to_be_disabled()
    page.click("#cut"+button)
    expect(page.locator("#cutStatus")).to_contain_text("Просмотрен "+button, timeout=35000)
    expect(page.locator("#editState")).to_contain_text("A / 0" if button=="B" else "B / 1")
    page.click("#saveEdit")
    expect(page.locator("#editState")).to_contain_text(expected)
    page.click("#clearVideo")
    expect(page.locator("#cutB")).to_be_disabled()


def acceptance(exe, report, channel, reference=None):
    os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
    with tempfile.TemporaryDirectory(prefix="CPU Озaки ") as scratch, sync_playwright() as pw:
        root = Path(scratch)
        data = root / "Первый каталог"
        data.mkdir()
        reference = reference or test_reference(root)
        pin = hashlib.sha256(reference.read_bytes()).hexdigest()
        (data / "brief.json").write_text(json.dumps({"title":"Private brief","text":"private note",
                                                     "source_sha256": pin}))
        browser = pw.chromium.launch(channel=channel, args=["--disable-gpu", "--mute-audio"])
        with dashboard(browser, exe, data) as p:
            expect(p.locator("#briefTitle")).to_have_text("Private brief")
            p.click("#brief summary")
            expect(p.locator("#briefText")).to_have_text("private note")
            p.click("#newProject")
            p.fill("#projectName", "Дубль 02")
            p.click("#createProject")
            expect(p.locator("#project option:checked")).to_have_text("Дубль 02")
            p.click("#pause")
            expect(p.locator("#pauseText")).to_have_text("Возобновить")
            p.click("#test")
            expect(p.locator("#queueCount")).to_have_text("1")
            p.click("#rows .job button")
            p.click("#confirmAction")
            expect(p.locator("#queueCount")).to_have_text("0")
            p.click("[data-panel=history]")
            expect(p.locator(".job .chip")).to_have_text("Отменено")
            # The server received this job, but the browser loses the first response.
            def lose_response(route):
                response = route.fetch()
                assert response.ok
                route.abort()
            p.route("**/api/test", lose_response, times=1)
            p.click("#test")
            expect(p.locator("#testLabel")).to_have_text("Повторить запрос")
            p.click("#test")
            expect(p.locator("#testLabel")).to_have_text("Поставить тест в очередь")
            expect(p.locator("#queueCount")).to_have_text("1")
            p.click("#pause")
            p.click("#showLatest", timeout=80000)
            video = p.locator("#media video")
            expect(video).to_have_js_property("videoWidth", 640)
            expect(video).to_have_js_property("duration", 3)
            video.press("Space")
            expect(video).to_have_js_property("ended", True, timeout=15000)
            with p.expect_download() as download:
                p.click("#saveFile")
            signal = root / "control.mp4"
            download.value.save_as(signal)
            tech = verify_signal(signal)
            assert p.locator("#hash").text_content() == tech["sha256"]
            p.click("#preview [data-close]")
            p.click("#rehearse")
            expect(p.locator("#checkScore.good")).to_be_visible()
            p.click("#checkScore")
            with p.expect_download() as checks:
                p.click("#saveChecks")
            rehearsal = json.loads(checks.value.path().read_bytes())
            assert rehearsal["ok"] and rehearsal["simulation"] and rehearsal["cost_usd"] == 0
            passed = [c["id"] for c in rehearsal["checks"] if c["ok"]]
            assert {"lost_reply","reconcile","expiry","profile_wan","profile_flux"} <= set(passed)
            pilot_preview(p, reference, signal, "B", "B / 1")
            with socket.socket() as unused:
                unused.bind(("127.0.0.1", 0))
                p.fill("#port", str(unused.getsockname()[1]))
                p.click("#probe")
                expect(p.locator("#gpuFlag")).to_have_text("Нет связи")
                expect(p.locator("#stateText")).to_have_text("На связи")
            p.click("#backup")
            expect(p.locator(".copy-info")).to_have_count(1)
            p.click("#snapshot")
            expect(p.locator(".copy-info")).to_have_count(2)
            with p.expect_download() as download:
                p.click("#report")
            info = json.loads(download.value.path().read_bytes())
            assert info["cost"] == 0 and info["local_only"] and info["worker"] and info["db"]
            assert not any(s in str(info) for s in ("private note", "Дубль", "Private brief", str(root), pin, "afterimage"))
            assert sorted(j["status"] for j in info["jobs"]) == ["cancelled","done"]
        with dashboard(browser, exe, data, 390) as p:
            expect(p.locator("#showLatest")).to_be_visible()
            pilot_preview(p, reference, None, "A", "A / 2")
            assert p.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            p.click("[data-panel=backups]")
            expect(p.locator(".copy-info")).to_have_count(2)
            p.click("[data-panel=history]")
            expect(p.locator(".job")).to_have_count(2)
        bundle, = (data / "backups").glob("*.ozaki")
        restored = root / "Из копии"
        command = [str(exe), "--restore", str(bundle), "--data", str(restored)]
        subprocess.run(command, capture_output=True, timeout=30, check=True)
        assert subprocess.run(command, capture_output=True, timeout=30).returncode != 0
        with dashboard(browser, exe, restored) as p:
            expect(p.locator("#brief")).to_be_hidden()
            expect(p.locator("#pauseText")).to_have_text("Возобновить")
            p.click("[data-panel=pilot]")
            expect(p.locator("#editState")).to_contain_text("B / 1")
            expect(p.locator("#reference")).to_contain_text("brief.json")
            p.click("[data-panel=active]")
            p.click("#showLatest")
            expect(p.locator("#media video")).to_have_js_property("videoWidth", 640)
            assert p.locator("#hash").text_content() == tech["sha256"]
            p.click("#preview [data-close]")
        browser.close()
        assert hashlib.sha256(reference.read_bytes()).hexdigest() == pin
        outcome = dict(ok=True, version=info["version"], channel=channel, browser=browser.version,
                       simulated=passed,
                       signal=tech, cost=info["cost"], session_count=3, widths=[1366,390],
                       passed=["project", "pause", "cancel", "lost_response_replay_once",
                               "preview_play_to_end", "download_sha256", "offline_probe",
                               "two_backup_types", "report_privacy", "restart", "cli_restore",
                               "rehearsal", "pilot_wrong_media", "pilot_ABA", "edit_restore",
                               "no_overwrite", "restored_preview", "shutdown", "no_external_web_requests"])
        report.write_text(json.dumps(outcome, indent=2), encoding="utf-8")
        print(json.dumps(outcome))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--channel", choices=["chrome","msedge"], default="chrome")
    parser.add_argument("--reference", type=Path, help="Optional read-only local V18 instead of synthetic input")
    args = parser.parse_args()
    acceptance(args.exe.resolve(), args.report, args.channel, args.reference)
