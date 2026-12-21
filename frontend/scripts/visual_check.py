"""Local isolated fixture. Run after node scripts/build-visual.mjs before|after."""

import json, sys, threading, statistics as stats
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from playwright.sync_api import sync_playwright

folder = Path(__file__).resolve().parents[1] / "test-results" / sys.argv[1]
assert (
    sys.argv[1] in ("before", "after", "qa", "qa2", "qa3")
    and (folder / "scripts/visual.html").exists()
)


class Local(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kw):
        super().__init__(*args, directory=str(folder), **kw)

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Local)
threading.Thread(target=server.serve_forever, daemon=True).start()
root = f"http://127.0.0.1:{server.server_port}/scripts/visual.html?scene="
errors = []
with sync_playwright() as p:
    browser = p.chromium.launch(
        channel="chrome",
        headless=True,
        args=["--enable-precise-memory-info", "--enable-unsafe-swiftshader"],
    )
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on(
        "response",
        lambda r: errors.append([r.status, r.url]) if r.status >= 400 else None,
    )
    page.set_default_timeout(10000)
    results = {}
    for scene in ("day", "hall", "pond", "night", "replay", "town"):
        page.goto(root + scene)
        page.wait_for_selector("canvas")
        page.wait_for_function(
            "document.querySelector('.campus-stage-shell')?.dataset.simTimeMs>0"
        )
        if scene in ("hall", "pond", "night"):
            page.locator(".atlas-tabs button").last.click()
            page.locator(".atlas-place").nth(
                {"hall": 6, "pond": 26, "night": 12}[scene]
            ).click()
        rows = []
        if sys.argv[1] in ("qa", "qa2", "qa3"):
            page.wait_for_function(
                "document.querySelector('canvas') && document.querySelector('.campus-stage-shell')?.dataset.frozen==='false'"
            )
        for i in range(1 if "quick" in sys.argv else 3):
            page.wait_for_timeout(250 if "quick" in sys.argv else 15000)
            data = page.evaluate(
                """duration=>new Promise(resolve=>{
              let prev,start;const times=[];
              function tick(t){
                start??=t;
                if(prev)times.push(t-prev);
                prev=t;
                if(t-start<duration) requestAnimationFrame(tick);
                else resolve(times)
              }
              requestAnimationFrame(tick)
            })""",
                10000 if "quick" in sys.argv else 60000,
            )
            row = dict(
                fps=round(1000 / stats.mean(data), 1),
                p95=round(sorted(data)[int(0.95 * len(data))], 2),
                median=round(stats.median(data), 2),
                zoom=page.locator(".campus-stage-shell").get_attribute("data-zoom"),
                webgl=page.evaluate(
                    "!!document.querySelector('canvas').getContext('webgl')"
                ),
            )
            rows.append(row)
            print(scene, row, errors[:2], flush=True)
            results[scene] = rows
            results["errors"] = errors
            (
                folder / ("smoke.json" if "quick" in sys.argv else "perf.json")
            ).write_text(json.dumps(results, indent=2))
    browser.close()
assert not errors, errors[:3]
