"""Exercise the entire local dashboard using synthetic data, in an isolated profile."""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from playwright.sync_api import expect, sync_playwright


def exercise(url, root, browser_path):
    with sync_playwright() as playwright:
        options = {"executable_path": browser_path} if browser_path else {"channel": "chrome"}
        browser = playwright.chromium.launch(**options, args=["--disable-gpu"])
        page = browser.new_page(viewport={"width": 1366, "height": 850})
        page.set_default_timeout(12000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url)
        expect(page.locator("#stateText")).to_have_text("На связи")
        expect(page.locator("#project option")).to_have_text("Техническая проверка")
        page.click("#pause")
        expect(page.locator("#pauseText")).to_have_text("Возобновить")
        page.click("#test")
        expect(page.locator("#queueCount")).to_have_text("1")
        page.click("#pause")
        page.locator("#showLatest").wait_for(timeout=80000)
        page.click("#showLatest")
        page.locator("#media > *").wait_for()
        is_mp4 = page.locator("#media video").count() > 0
        if is_mp4:
            expect(page.locator("#media video")).to_have_js_property("videoWidth", 640)
        else:
            expect(page.locator("#media img")).to_have_js_property("naturalWidth", 32)
        with page.expect_download() as d:
            page.click("#saveFile")
        item = root / ("synthetic.mp4" if is_mp4 else "synthetic.gif")
        d.value.save_as(item)
        assert item.stat().st_size > 100
        page.click("#preview [data-close]")
        page.click("#backup")
        expect(page.locator(".copy-info")).to_be_visible()
        if is_mp4:
            page.click("[data-panel=review]")
            page.set_input_files("#inputVideo", item)
            expect(page.locator("#videoMeta")).to_contain_text("640 × 320")
            page.click("#following")
            page.fill("#note", "Проверка")
            page.click("#addNote")
            with page.expect_download() as d:
                page.click("#reviewExport")
            report = json.loads(d.value.path().read_bytes())
            assert report["notes"] == [{"time_ms": 42, "text": "Проверка"}]
            assert item.name not in str(report)
        page.click("#stop")
        page.click("#confirmAction")
        expect(page.locator("#stateText")).to_have_text("Остановлена")
        assert not errors, errors
        browser.close()
        print("OK: local UI, queue, preview, download, backup, shutdown.", item.suffix)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--browser", type=Path)
    args = parser.parse_args()
    launch = [str(args.exe.resolve())] if args.exe else [sys.executable, str(Path(__file__).resolve().parents[1] / "studio.py")]
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        with subprocess.Popen([*launch, "--no-browser", "--data", str(root / "Тест 01")],
                              cwd=root, stdout=subprocess.PIPE) as process:
            try:
                line = process.stdout.readline().decode("ascii").strip()
                url = line.rsplit(" ", 1)[-1]
                if not re.fullmatch(r"http://127\.0\.0\.1:\d+/start/[A-Za-z0-9_-]+", url):
                    raise RuntimeError("No local session")
                exercise(url, root, args.browser)
                if process.wait(timeout=15):
                    raise RuntimeError("Unexpected server exit")
            finally:
                if process.poll() is None:
                    process.terminate()


if __name__ == "__main__":
    main()
