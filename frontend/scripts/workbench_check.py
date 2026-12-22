"""Exercise the production bundle with synthetic REST + socket fixtures, never a real API."""

from pathlib import Path
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import subprocess
import json
import sys
import threading
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[2]
venv = (
    root / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
)
template = json.loads(
    subprocess.check_output(
        [
            str(venv),
            "-c",
            'import json;from app.domain.configuration import default_v3_config;print(json.dumps(default_v3_config("tsinghua17_hybrid")))',
        ],
        cwd=root / "backend",
    )
)
campus = json.loads(
    (root / "backend/app/assets/maps/tsinghua-grid-v1/manifest.json").read_text("utf8")
)
for field in ("arena_grid", "collision_grid"):
    campus.pop(field)


class Files(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kw):
        super().__init__(*args, directory=str(root / "frontend/dist"), **kw)

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Files)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"
fake = "test-only-sentinel-71"
errors = []
commands = []
attempts = []
model_requests = []
events = []
session = {"configured": False}
run = dict(
    run_id="demo",
    name="校园演示",
    status="DRAFT",
    last_seq=0,
    map_id=campus["map_id"],
    campus_clock=template["campus_clock"],
    simulation_mode="hybrid",
    budget={"max": 2000, "used": 0, "reserved": 0},
    schema_version=3,
    sim_time_ms=0,
    sim_speed=1,
    agents=[],
    activities=[],
    routes=[],
    locations=[dict(spot, is_open=True, notes=[]) for spot in campus["spots"]],
)
for i, actor in enumerate(template["agents"]):
    spot = campus["spots"][i if i > 1 else 0]
    run["agents"].append(
        dict(
            actor,
            location_id=spot["location_id"],
            position=spot["position"],
            arena_id=spot["arena_id"],
        )
    )


def respond(route):
    path = urlsplit(route.request.url).path[4:]
    method = route.request.method
    if "/model-" in path:
        model_requests.append(path)
    payload = route.request.post_data or ""
    if path != "/model-session" and fake in payload:
        errors.append("secret in " + path)
    data = {}
    if path == "/model-presets":
        data = {
            "enabled": True,
            "items": [{"id": "deepseek", "model": "deepseek-flash"}],
        }
    elif path == "/model-session":
        if method == "PUT":
            assert json.loads(payload)["key"] == fake
            session.update(configured=True, preset="deepseek", version="0" * 32)
        data = session
    elif path.startswith("/templates/"):
        data = {"name": "清华园演示", "config": template}
    elif path == "/experiments":
        data = json.loads(payload) if payload else {"items": []}
    elif path == "/runs" and method == "POST":
        req = json.loads(payload)
        assert req.get("personal", {}).get("preset") == "deepseek"
        attempts.append(req)
        if len(attempts) == 1:
            route.fulfill(status=503, json={"detail": "模拟创建回执丢失"})
            return
        run["run_id"] = req["run_id"]
        data = run
    elif path == "/runs":
        data = {"items": [run], "total": 1}
    elif path.endswith("/state"):
        data = run
    elif path.startswith("/maps/"):
        data = campus
    elif path.endswith("/model-access"):
        data = dict(session, personal=True, required="deepseek")
    elif path.endswith("/events"):
        data = {"items": events, "last_seq": len(events), "has_more": False}
    elif path.endswith("/commands"):
        kind = json.loads(payload)["type"]
        commands.append(kind)
        status, ev = {
            "ValidateConfig": ("READY", "ConfigValidated"),
            "StartRun": ("RUNNING", "RunStarted"),
            "PauseRun": ("PAUSED", "RunPaused"),
            "ResumeRun": ("RUNNING", "RunResumed"),
        }[kind]
        n = len(commands)
        run.update(status=status, last_seq=n)
        events.append(
            dict(
                run_id=run["run_id"],
                seq=n,
                sim_time_ms=0,
                event_id=str(n),
                type=ev,
                payload={},
                causation_id=str(n),
            )
        )
        data = {"command_id": str(n), "status": "applied", "result_event_ids": [str(n)]}
    elif "/commands/" in path:
        data = {
            "command_id": path.split("/")[-1],
            "status": "applied",
            "result_event_ids": ["ok"],
        }
    elif path.endswith("/replay/meta"):
        data = dict(
            run,
            initial_state=dict(run, last_seq=0, status="READY"),
            duration_ms=100000,
            total_seq=0,
            snapshot_cursors=[],
        )
    elif "/agents/" in path:
        data = {"schedule": [], "memories": []}
    elif path.endswith("/metrics"):
        data = dict(
            outbox_unpublished=0,
            streams=[],
            budget=run["budget"],
            model_calls={},
            decisions={},
            redis_available=False,
        )
    elif path == "/maps":
        data = {"items": [campus]}
    else:
        errors.append(path)
    route.fulfill(json=data)


with sync_playwright() as p:
    browser = p.chromium.launch(
        channel="chrome", headless=True, args=["--enable-unsafe-swiftshader"]
    )
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.set_default_timeout(12000)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on(
        "console",
        lambda m: errors.append(m.text[:100])
        if m.type == "error" and "503" not in m.text
        else None,
    )
    page.route("**/api/**", respond)
    page.route_web_socket("**/ws/**", lambda ws: ws.on_message(lambda msg: None))
    evidence = root / "frontend/test-results/pixel-ui"
    evidence.mkdir(parents=True, exist_ok=True)

    def capture(name):
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(280)
        verify_type()
        page.screenshot(path=str(evidence / (name + ".png")))

    def verify_type():
        page.evaluate("document.fonts.ready")
        failures = page.evaluate("""()=>[...document.querySelectorAll(
          'h1, .chapter, .ant-drawer-title, .hud button, input, textarea'
        )].filter(el=>el.getClientRects().length && !['checkbox','radio','hidden'].includes(el.type))
          .filter(el=>!getComputedStyle(el).fontFamily.includes('Fusion Pixel 10px')
            || (el.matches('input,textarea') && getComputedStyle(el).fontSize!=='20px'))
          .map(el=>[el.id,el.className,getComputedStyle(el).fontFamily,getComputedStyle(el).fontSize])""")
        assert not failures, failures
        assert page.evaluate("""()=>Array.from(document.fonts).some(
          f=>f.family.includes('Fusion Pixel 10px')&&f.status==='loaded')""")

    def verify_setup():
        for width in (390, 1024, 1280, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_timeout(100)
            clipped = page.evaluate("""()=>[...document.querySelectorAll('.setup-room button,.setup-room input,.experiment-card,.pond,.config-actions')].filter(el=>{
              const r=el.getBoundingClientRect();return r.width>0&&(r.left< -1||r.right>innerWidth+1)
            }).map(el=>el.className)""")
            assert not clipped, (width, clipped)

    try:
        page.goto(base)
        page.locator(".menu-board").wait_for()
        capture("menu")
        assert not page.locator(".season,.latin").count()
        page.get_by_text("历史回放", exact=True).click()
        page.get_by_test_id("archive-table").wait_for()
        capture("archive")
        assert page.locator(".ant-drawer-body").evaluate(
            "el=>getComputedStyle(el).backgroundColor==='rgb(43, 57, 59)'"
        )
        page.keyboard.press("Escape")
        page.locator(".ant-drawer-body").wait_for(state="hidden")
        page.get_by_text("新建实验", exact=True).click()
        page.get_by_test_id("new-tsinghua17-hybrid-experiment").wait_for()
        capture("templates")
        page.get_by_test_id("new-tsinghua17-hybrid-experiment").click()
        page.get_by_test_id("experiment-name").wait_for()
        page.get_by_label("个人 API Key").wait_for()
        verify_setup()
        assert page.locator(".config-center nav button").count() == 3
        assert page.locator(".setup-room").evaluate(
            "el=>getComputedStyle(el).fontSize==='20px'"
        )
        if page.locator(".pond").count():
            assert page.locator(".pond").evaluate("el=>el.naturalWidth>0")
        capture("configuration")
        page.get_by_text("切换模板或打开实验").click()
        page.get_by_test_id("more-presets-dropdown").wait_for()
        page.get_by_text("收起模板").click()
        assert page.get_by_test_id("more-presets-dropdown").is_hidden()
        page.get_by_role("button", name="活动安排").click()
        verify_setup()
        capture("activities")
        activity = page.locator(".public-activities details").first
        activity.locator("summary").click()
        verify_type()
        activity.locator("summary").click()
        page.get_by_role("button", name="人物管理").click()
        verify_setup()
        capture("characters")
        page.locator("#agent-biography").wait_for()
        page.get_by_role("button", name="实验设置").click()
        page.get_by_label("个人 API Key").fill(fake)
        page.get_by_text("设置密钥", exact=True).click()
        page.get_by_text("已配置 ·", exact=False).wait_for()
        page.locator(".config-summary summary").click()
        page.get_by_test_id("create-run").click()
        page.get_by_test_id("retry-create-run").click()
        page.get_by_test_id("control-StartRun").wait_for()
        assert len(attempts) == 2 and attempts[0] == attempts[1]
        assert commands == ["ValidateConfig"]
        page.get_by_test_id("control-StartRun").click()
        page.get_by_test_id("control-PauseRun").wait_for()
        page.wait_for_function(
            "document.querySelector('canvas')?.dataset.sky!==undefined"
        )
        for width, height in [
            (1280, 720),
            (1440, 900),
            (1920, 1080),
            (2560, 1080),
            (390, 844),
        ]:
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(220)
            info = page.evaluate("""()=>{const dims=s=>{const r=document.querySelector(s).getBoundingClientRect();
              return [r.x,r.y,r.width,r.height].map(Math.round)};
              return [dims('canvas'),dims('.hud'),dims('.map-toolbar'),document.body.scrollWidth]}""")
            print(width, info, flush=True)
            assert (
                info[0][2] >= width - 3
                and info[0][3] >= height - 3
                and info[3] <= width
            )
            for x, y, w, h in info[1:3]:
                assert (
                    x >= -1 and y >= -1 and x + w <= width + 1 and y + h <= height + 1
                )
            page.locator(".rail").get_by_text("地点", exact=True).click()
            page.locator(".folio").wait_for()
            assert page.locator(".folio").evaluate(
                "el=>el.getBoundingClientRect().right<=innerWidth"
            )
            page.keyboard.press("Escape")
            for mode in ["light", "clean", "standard"]:
                page.locator(".hud > button").last.click()
                page.locator(".game." + mode).wait_for()
        page.set_viewport_size({"width": 1440, "height": 900})
        page.get_by_text("人物", exact=True).first.click()
        page.locator(".agent-card-main").first.click()
        page.get_by_test_id("agent-detail").wait_for()
        page.keyboard.press("Escape")
        page.locator(".folio").wait_for(state="hidden")
        page.locator(".menu-trigger").click()
        page.get_by_text("保持运行并返回主菜单", exact=True).click()
        page.locator(".menu-board").wait_for()
        assert commands == ["ValidateConfig", "StartRun", "PauseRun", "ResumeRun"]
        assert fake not in page.evaluate(
            "JSON.stringify([sessionStorage,localStorage])"
        )
        model_requests.clear()
        page.goto(base + "/#replay/" + run["run_id"])
        page.get_by_test_id("replay-player-bar").wait_for()
        page.wait_for_timeout(400)
        capture("replay")
        boxed = page.evaluate("""()=>[...document.querySelectorAll(
          '.hud,.rail,.map-toolbar,.replay-player-bar,.rail button,.hud button,.map-toolbar button,.pixel-map-label,.pixel-nameplate,.replay-player-bar .ant-btn'
        )].filter(e=>{const s=getComputedStyle(e);return s.backgroundColor!=='rgba(0, 0, 0, 0)' ||
          s.boxShadow!=='none'||s.borderTopWidth!=='0px'}).map(e=>e.className)""")
        assert not boxed, boxed[:8]
        assert page.locator(".ant-slider-rail").evaluate("el=>el.offsetHeight===3")
        assert page.locator(".replay-slider-wrap").evaluate(
            "el=>getComputedStyle(el).backgroundImage==='none'"
        )
        for width in (390, 1024, 1280, 1440, 1920, 2560):
            page.set_viewport_size({"width": width, "height": 800})
            page.wait_for_timeout(150)
            boxes = page.evaluate("""()=>['.replay-controls-row>.ant-space','.map-toolbar','.replay-slider-wrap'].map(s=>{
              const el=document.querySelector(s),r=el.getBoundingClientRect()
              return [r.left,r.right,r.top,r.bottom]
            })""")
            print("replay", width, boxes, flush=True)
            controls, toolbar, slider = boxes
            assert controls[1] <= toolbar[0] or toolbar[3] <= controls[2], boxes
            assert all(0 <= x <= width and 0 < y <= width for x, y, _, _ in boxes)
            assert toolbar[3] <= slider[2] + 2
        page.set_viewport_size({"width": 1440, "height": 900})
        page.get_by_role("slider").focus()
        page.keyboard.press("End")
        page.wait_for_timeout(150)
        assert page.get_by_role("slider").get_attribute("aria-valuenow") == "100000"
        assert len(commands) == 4 and not model_requests
        page.goto(base + "/#live/" + run["run_id"])
        page.get_by_test_id("control-PauseRun").click()
        page.get_by_test_id("control-ResumeRun").wait_for()
        page.locator(".menu-trigger").click()
        page.get_by_text("保持暂停并返回主菜单", exact=True).click()
        page.locator(".menu-board").wait_for()
        assert commands[4:] == ["PauseRun"]
        page.get_by_text("新建实验", exact=True).click()
        page.get_by_test_id("new-tsinghua17-hybrid-experiment").click()
        page.locator(".config-summary summary").click()
        page.get_by_text("deepseek · 个人额度", exact=False).wait_for()
        assert not page.get_by_label("个人 API Key").input_value()
    finally:
        print("route", page.url, "errors", errors[:5], "commands", commands, flush=True)
        browser.close()
    assert not errors
server.shutdown()
