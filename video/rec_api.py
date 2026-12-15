"""Re-record only the API scene (Swagger) into api.webm and splice it in via marks.json / focus.json."""
import importlib.util, json, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright
V, REPO = Path(sys.argv[1]), sys.argv[2]
spec = importlib.util.spec_from_file_location("rec", V / "record.py"); sys.argv = ["x", str(V), REPO]
rec = importlib.util.module_from_spec(spec); spec.loader.exec_module(rec)
D, LEAD, GAP = rec.LINES["api"], rec.LEAD, rec.GAP
focus = [f for f in json.loads((V / "focus.json").read_text()) if f.get("src") != "api.webm"]
with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": 1600, "height": 900}, record_video_dir=str(V / "apivid"),
                        record_video_size={"width": 1600, "height": 900})
    ctx.add_init_script(rec.OVERLAY_JS)
    pg = ctx.new_page()
    t0 = time.monotonic(); now = lambda: time.monotonic() - t0
    pg.goto(rec.API + "/docs", wait_until="networkidle")
    pg.wait_for_selector(".info .title", timeout=30000)
    pg.mouse.move(800, 600)
    time.sleep(1.5)
    start = now()
    line = lambda i: time.sleep(max(0, start + LEAD + sum(D[:i]) + GAP * i - now()))
    def spot(bb, label, pad=8, zoom=True):
        pg.evaluate("([b, l, p]) => window.thFocus(b, l, p)", [bb, label, pad])
        pg.mouse.move(bb["x"] + bb["width"] * 0.6, bb["y"] + bb["height"] / 2, steps=25)
        return now(), bb, zoom
    def done(s):
        pg.evaluate("() => window.thClear()")
        if s[2]:
            focus.append({"t": [round(s[0], 3), round(now(), 3)], "box": s[1], "src": "api.webm"})
    s = spot(pg.locator(".info").first.bounding_box(), "Same engine, as a <b>REST API</b> (FastAPI, OpenAPI docs)", 10, False)
    line(1); done(s)
    pg.evaluate("() => document.querySelector('[id^=operations-tag-cases]').scrollIntoView({behavior:'smooth', block:'start'})")
    time.sleep(1.4)
    ops = pg.locator("[id^=operations-tag-cases]").locator("xpath=..").locator(".opblock")
    head = pg.locator("[id^=operations-tag-cases]").bounding_box()
    last = ops.nth(min(5, ops.count() - 1)).bounding_box()
    bb = {"x": head["x"], "y": head["y"], "width": head["width"] * 0.62, "height": last["y"] + last["height"] - head["y"]}
    s = spot(bb, "Cases &middot; uploads with size limits &middot; zip-bomb checks &middot; link review", 6)
    line(2); done(s)
    pg.evaluate("() => window.scrollTo({top: 0, behavior: 'smooth'})")
    time.sleep(1.0)
    s = spot(pg.locator(".info").first.bounding_box(), "<b>62</b> automated tests + dependency vulnerability scan on every push", 10, False)
    time.sleep(max(0, start + rec.DUR["api"] - 1.2 - now())); done(s)
    time.sleep(max(0, start + rec.DUR["api"] - now()))
    end = now()
    video = pg.video.path(); ctx.close(); b.close()
Path(video).replace(V / "api.webm")
marks = json.loads((V / "marks.json").read_text()); marks["api"] = [round(start, 3), round(end, 3), "api.webm"]
(V / "marks.json").write_text(json.dumps(marks, indent=1)); (V / "focus.json").write_text(json.dumps(focus, indent=1))
print("api", marks["api"])
