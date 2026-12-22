"""Private, local-only evidence under frontend/test-results/qa. No images enter the repository."""

from pathlib import Path
import json
import sys
from hashlib import sha256
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import threading
from playwright.sync_api import sync_playwright

project = Path(__file__).resolve().parents[2]
name = sys.argv[1] if len(sys.argv) > 1 else "qa"
assert name in ("qa", "qa2", "qa3")
folder = project / "frontend/test-results" / name
assert (folder / "scripts/visual.html").exists()
out = folder / "evidence"
out.mkdir(exist_ok=True)
meta = json.loads(
    (project / "backend/app/assets/maps/tsinghua-grid-v1/manifest.json").read_text(
        "utf8"
    )
)


class Local(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kw):
        super().__init__(*args, directory=str(folder), **kw)

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Local)
threading.Thread(target=server.serve_forever, daemon=True).start()
root = f"http://127.0.0.1:{server.server_port}/scripts/visual.html?scene=day"
result = {"errors": [], "poses": {}, "scenes": {}}
with sync_playwright() as p:
    browser = p.chromium.launch(
        channel="chrome",
        headless=True,
        args=["--enable-precise-memory-info", "--enable-unsafe-swiftshader"],
    )
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.on("pageerror", lambda e: result["errors"].append(str(e)))
    page.on(
        "response",
        lambda r: result["errors"].append(r.status) if r.status >= 400 else None,
    )
    page.set_default_timeout(12000)
    page.goto(root)
    page.wait_for_function("document.querySelector('canvas')?.dataset.sky")
    canvas = page.locator("canvas")

    def shot():
        page.evaluate(
            "()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(1))))"
        )
        return canvas.screenshot()

    def stamp(ms):
        page.wait_for_function(
            """ms=>{const d=document.querySelector('.campus-stage-shell').dataset;
          return d.frozen==='true'&&Number(d.simTimeMs)===ms}""",
            arg=ms,
        )

    def freeze(ms):
        page.evaluate("ms=>window.freeze(ms)", ms)
        stamp(ms)

    page.evaluate("window.online(false)")
    page.wait_for_function(
        "document.querySelector('.campus-stage-shell').dataset.frozen==='true'"
    )
    t = page.locator(".campus-stage-shell").get_attribute("data-sim-time-ms")
    a = shot()
    page.wait_for_timeout(410)
    result["offline"] = (
        a == shot()
        and page.locator(".campus-stage-shell").get_attribute("data-sim-time-ms") == t
    )
    page.evaluate("window.online(true)")
    freeze(744000)
    first = shot()
    page.wait_for_timeout(540)
    result["freeze"] = first == shot()
    freeze(612000)
    freeze(744000)
    result["backwards"] = first == shot()
    page.evaluate("window.replayAt(744000)")
    page.wait_for_timeout(300)
    result["replay"] = first == shot()
    print({k: v for k, v in result.items() if k != "scenes"}, flush=True)
    page.evaluate("window.home()")
    points = [
        "overview",
        "second-gate-arch",
        "auditorium-seats",
        "lotus-pavilion",
        "old-lib-desks",
        "canteen-dining-tables",
        "dorm-301-beds",
        "ginkgo-promenade",
    ]
    page.locator(".atlas-tabs button").last.click()

    def locate(place):
        page.locator(f'.atlas-place[data-location-id="{place}"]').click()
        page.wait_for_timeout(80)

    for place in points:
        if place != "overview":
            locate(place)
        hashes = {}
        for minute in (315, 430, 600, 750, 900, 1070, 1390, 1439, 0):
            ms = (minute - 600) % 1440 * 1000
            freeze(ms)
            image = shot()
            (out / f"{place}-{minute}.png").write_bytes(image)
            hashes[minute] = sha256(image).hexdigest()
        result["scenes"][place] = len(set(hashes.values()))
        print(place, result["scenes"][place], flush=True)
    for spot in meta["spots"]:
        use = [
            s
            for s in spot["slots"]
            if s["kind"] in ("chair", "bed", "sofa", "bench", "auditorium_seat")
        ]
        if not use:
            continue
        place = spot["location_id"]
        locate(place)
        page.evaluate("place=>window.details(721000,place)", place)
        stamp(721000)
        image = shot()
        (out / f"pose-{place}.png").write_bytes(image)
        coords = page.locator(".pixel-agent-anchor").evaluate_all(
            'els=>els.filter(e=>e.style.visibility==="visible").map(e=>[+e.dataset.x,+e.dataset.y])'
        )
        result["poses"][place] = sum(
            [s["x"] * 32 + 16, s["y"] * 32 + 16] in coords for s in use
        )
    print("positions", sum(result["poses"].values()), flush=True)
    page.goto(root)
    page.wait_for_function("document.querySelector('canvas')?.dataset.sky")
    cdp = page.context.new_cdp_session(page)

    def memory():
        cdp.send("HeapProfiler.collectGarbage")
        return cdp.send("Runtime.getHeapUsage")["usedSize"]

    page.evaluate("window.released=[]")
    usage = [memory()]
    for i in range(20):
        page.evaluate(
            "()=>{window.oldCanvas=document.querySelector('canvas');window.released.push(new WeakRef(window.oldCanvas));window.remount()}"
        )
        page.wait_for_function(
            "document.querySelector('canvas')?.dataset.sky && !window.oldCanvas.isConnected"
        )
        page.evaluate("window.oldCanvas=null")
        page.wait_for_timeout(120)
        assert page.locator("canvas").count() == 1
        if i % 5 == 4:
            usage.append(memory())
    result["js_heap_bytes"] = usage
    memory()
    result["retained_canvases"] = page.evaluate(
        "released.filter(ref=>ref.deref()).length"
    )
    print("retained canvases", result["retained_canvases"], flush=True)
    print("heap", usage, "errors", result["errors"], flush=True)
    browser.close()
    canvas_browser = p.chromium.launch(
        channel="chrome", headless=True, args=["--disable-webgl"]
    )
    fallback = canvas_browser.new_page(viewport={"width": 1280, "height": 720})
    fallback.on("pageerror", lambda e: result["errors"].append(str(e)))
    fallback.add_init_script("""
        window.drawn = [];
        const draw = CanvasRenderingContext2D.prototype.drawImage;
        CanvasRenderingContext2D.prototype.drawImage = function(image,...args){
          if (image.width===1280 && image.height===2080 && args.length === 8){
            const [x,y,w,h,dx,dy,dw,dh] = args;
            const p = this.getTransform().transformPoint(new DOMPoint(dx,dy));
            window.drawn.push([x/40+32*y/40,w,h,dw,dh,p.x,p.y]);
          }
          return draw.call(this,image,...args);
        };
    """)
    fallback.goto(root)
    fallback.wait_for_function("document.querySelector('canvas')?.dataset.sky")
    fallback.evaluate("window.freeze(744000)")
    fallback.wait_for_function(
        "document.querySelector('.campus-stage-shell').dataset.frozen==='true'"
    )
    result["canvas2d"] = fallback.evaluate(
        "!!document.querySelector('canvas').getContext('2d')"
    )
    print("Canvas fallback", result["canvas2d"], flush=True)
    # Inspect actual canvas blits in the cafe. A cropped texture or moving
    # anchor can pass world-coordinate checks while visibly splitting a body.
    fallback.locator(".atlas-tabs button").last.click()
    cafe = "canteen-coffee-lounge"
    fallback.locator(f'.atlas-place[data-location-id="{cafe}"]').click()
    fallback.wait_for_timeout(550)
    anchors = {}
    frames = {}
    for offset in range(4):
        fallback.evaluate(
            "([ms,loc])=>window.details(ms,loc)", [721000 + offset * 500, cafe]
        )
        fallback.wait_for_timeout(180)
        fallback.evaluate("window.drawn=[]")
        fallback.wait_for_function("window.drawn.length>0", timeout=4000)
        drawn = fallback.evaluate("window.drawn")
        for index, w, h, dw, dh, x, y in drawn:
            if not 16 <= index % 64 < 32:
                continue
            # CanvasRenderer rounds the destination with a half-pixel bleed.
            assert w == h == 40 and dw == dh and dw in (40, 40.5)
            frames.setdefault(index // 64, set()).add(index % 4)
            anchors.setdefault(index // 64, set()).add((round(x), round(y)))
    assert len(anchors) >= 2 and all(len(a) == 1 for a in anchors.values()), anchors
    assert all(len(a) == 4 for a in frames.values()), frames
    result["cafe_anchors"] = len(anchors)
    print("Uncropped stable cafe seats", len(anchors), flush=True)
    canvas_browser.close()
server.shutdown()
(out / "checks.json").write_text(json.dumps(result, indent=2))
assert all(result[k] for k in ["offline", "freeze", "backwards", "replay"])
assert sum(result["poses"].values()) == 129 and not result["errors"]
assert result["canvas2d"] and result["retained_canvases"] == 0
assert usage[-1] - usage[0] < max(30 * 1024**2, usage[0] * 0.15)
