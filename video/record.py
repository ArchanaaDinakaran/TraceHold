"""Drive the live TraceHold app in Edge and record it, scene by scene, timed to the narration.

Writes raw.webm (the whole session) and marks.json (start/end of each scene in raw.webm seconds).
Loading waits happen between scenes and are cut out when the video is assembled.
"""
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

V = Path(sys.argv[1])
REPO = Path(sys.argv[2])
APP, API = "http://localhost:8599", "http://localhost:8600"
GAP, TAIL = 0.35, 0.6
dur_lines = json.loads((V / "durations.json").read_text())
DUR = {k: sum(v) + GAP * len(v) + TAIL for k, v in dur_lines.items()}
ROUND2 = sorted((REPO / "examples" / "goa_candolim" / "statements" / "round2_follow_up").iterdir())

CURSOR = """
(() => {
  const add = () => {
    if (document.getElementById('th-cursor') || !document.body) return;
    const c = document.createElement('div'); c.id = 'th-cursor';
    c.style.cssText = 'position:fixed;left:-50px;top:-50px;width:22px;height:22px;border-radius:50%;' +
      'background:rgba(208,59,59,.35);border:2px solid rgba(208,59,59,.9);pointer-events:none;' +
      'z-index:2147483647;transform:translate(-50%,-50%);transition:width .12s,height .12s';
    document.body.appendChild(c);
    document.addEventListener('mousemove', e => { c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px'; }, true);
    document.addEventListener('mousedown', () => { c.style.width = '14px'; c.style.height = '14px'; }, true);
    document.addEventListener('mouseup', () => { c.style.width = '22px'; c.style.height = '22px'; }, true);
  };
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', add) : add();
})();
"""

CARD = """<html><head><style>
body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;background:#0f1720;
font-family:'Segoe UI',system-ui,sans-serif;color:#f3f1ea}
.w{width:1180px} h1{font-size:92px;margin:0 0 6px;letter-spacing:-1px} h1 span{color:#e5533d}
.s{font-size:30px;color:#c9c6bb;margin-bottom:46px} .g{display:grid;grid-template-columns:repeat(%COLS%,1fr);gap:22px}
.c{background:#18232f;border:1px solid #2a3846;border-radius:14px;padding:22px 24px}
.c b{display:block;font-size:%BIG%px;color:#fff;margin-bottom:6px} .c i{font-style:normal;font-size:19px;color:#aeb7c0}
.f{margin-top:40px;font-size:18px;color:#7f8a95}
</style></head><body><div class="w">%BODY%</div></body></html>"""

TITLE = CARD.replace("%COLS%", "3").replace("%BIG%", "30").replace("%BODY%", """
<h1>Trace<span>Hold</span></h1>
<div class="s">Follow stolen money through mule accounts, and hold it in time.</div>
<div class="g">
<div class="c"><b>Ingest &amp; verify</b><i>Statements from any bank, reconciled row by row, SHA-256 fingerprinted</i></div>
<div class="c"><b>Trace &amp; detect</b><i>Cross-bank matching, four legal tracing rules, explainable mule scores</i></div>
<div class="c"><b>Act</b><i>Ranked liens, minimum-cost cut, next s.94 BNSS requests, signed audit log</i></div>
</div>
<div class="f">Demonstrated on a synthetic replica of a publicly reported case. No real victim or account data.</div>""")

CLOSE = CARD.replace("%COLS%", "4").replace("%BIG%", "44").replace("%BODY%", """
<h1>Trace<span>Hold</span></h1>
<div class="s">Goa (Candolim) replica: scored against the answer key</div>
<div class="g">
<div class="c"><b>71 / 71</b><i>fraud payments found in the statements</i></div>
<div class="c"><b>209 / 209</b><i>statements reconcile row by row</i></div>
<div class="c"><b>100%</b><i>of HIGH-risk flags are real mules (87.5% of mules caught)</i></div>
<div class="c"><b>0 / 73</b><i>legitimate decoy accounts flagged HIGH</i></div>
</div>
<div class="f">Next: real anonymised bank exports &middot; OCR for scanned statements &middot; pilot with a cyber crime cell</div>""")


def main():
    marks = {}
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)

        # warm the server-side cache (not recorded), so opening the case in the video is instant
        w = b.new_page(viewport={"width": 1600, "height": 900})
        login(w)
        open_case(w)
        w.close()

        ctx = b.new_context(viewport={"width": 1600, "height": 900}, record_video_dir=str(V / "rawvid"),
                            record_video_size={"width": 1600, "height": 900})
        ctx.add_init_script(CURSOR)
        pg = ctx.new_page()
        t0 = time.monotonic()
        pg.set_content(TITLE)
        pg.mouse.move(800, 450)

        def scene(name, act=None):
            start = time.monotonic() - t0
            if act:
                act()
            left = DUR[name] - (time.monotonic() - t0 - start)
            if left > 0:
                time.sleep(left)
            marks[name] = [round(start, 3), round(time.monotonic() - t0, 3)]
            print(name, marks[name], flush=True)

        def glide(loc, click=True):
            loc.scroll_into_view_if_needed()
            bb = loc.bounding_box()
            pg.mouse.move(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2, steps=30)
            time.sleep(0.3)
            if click:
                pg.mouse.down(); time.sleep(0.08); pg.mouse.up()

        def scroll(px, secs, x=None, y=None):
            # scroll the page itself: a mouse wheel over a chart or the graph would zoom it instead
            n = max(1, int(secs / 0.04))
            for _ in range(n):
                pg.evaluate("d => document.querySelector('[data-testid=\"stMain\"]')?.scrollBy(0, d)", px / n)
                time.sleep(0.04)

        def tab(name):
            glide(pg.get_by_role("tab").filter(has_text=name).first)
            time.sleep(1.2)

        def to_top():
            pg.evaluate("() => document.querySelector('[data-testid=\"stMain\"]')?.scrollTo({top:0, behavior:'smooth'})")
            time.sleep(1.0)

        scene("title")

        pg.goto(APP, wait_until="networkidle")
        pg.wait_for_selector("text=Sign in", timeout=60000)
        time.sleep(1)

        def do_login():
            time.sleep(4)
            glide(pg.get_by_label("Username"))
            pg.keyboard.type("officer", delay=110)
            glide(pg.get_by_label("Password", exact=True))
            pg.keyboard.type("tracehold-demo", delay=90)
            time.sleep(DUR["login"] - 12)
        scene("login", do_login)
        pg.get_by_role("button", name="Sign in").click()
        pg.wait_for_selector("text=Open case", timeout=60000)
        settle(pg)

        def do_cases():
            time.sleep(3)
            pg.mouse.move(700, 250, steps=30)
            time.sleep(6)
            glide(pg.get_by_test_id("stBaseButton-primary").filter(has_text="Open"), click=False)
        scene("cases", do_cases)
        pg.get_by_test_id("stBaseButton-primary").filter(has_text="Open").click()
        pg.wait_for_selector("text=Conservation check", timeout=300000)
        settle(pg)

        def do_evidence():
            time.sleep(2)
            glide(pg.get_by_text("Statements ingested").first, click=False)
            time.sleep(4)
            scroll(700, 10)
            time.sleep(6)
            pg.mouse.move(1400, 600, steps=40)       # toward the SHA-256 column
            time.sleep(6)
            scroll(600, 8)
        scene("evidence", do_evidence)
        to_top()

        def do_kpis():
            glide(pg.get_by_text("Cross-bank transfers matched").first, click=False)
            time.sleep(10)
            glide(pg.get_by_text("Holdable now").first, click=False)
            time.sleep(6)
            glide(pg.get_by_text("Conservation check").first, click=False)
        scene("kpis", do_kpis)

        tab("Money trail")
        time.sleep(8)
        scroll(330, 1.5)
        settle(pg)

        def do_trail():
            time.sleep(6)
            pg.mouse.move(1000, 700, steps=40)
            time.sleep(8)
            pg.mouse.move(760, 640, steps=40)
        scene("trail", do_trail)
        to_top()

        tab("Mule risk")
        settle(pg)

        def do_mule():
            time.sleep(4)
            scroll(450, 6)
            time.sleep(10)
            scroll(400, 6)
        scene("mule", do_mule)
        to_top()

        tab("Hold plan")
        settle(pg)

        def do_hold():
            glide(pg.get_by_text("Priority 1").first, click=False)
            time.sleep(8)
            scroll(500, 6)
            time.sleep(6)
            scroll(700, 6)
        scene("hold", do_hold)
        to_top()

        tab("Delay cost")
        settle(pg)

        def do_delay():
            time.sleep(3)
            scroll(330, 3)
            pg.mouse.move(600, 500, steps=40)
            time.sleep(5)
            pg.mouse.move(1300, 560, steps=60)
        scene("delay", do_delay)
        to_top()

        tab("Next requests")
        settle(pg)

        def do_next():
            time.sleep(2)
            scroll(250, 3)
            time.sleep(max(1, DUR["next"] - 16))
            to_top()
            tab("Case & evidence")
            glide(pg.get_by_text("Add statements (e.g. when banks reply)").first)
            time.sleep(1.5)
            pg.locator('[data-testid="stFileUploader"] input[type=file]').first.set_input_files([str(x) for x in ROUND2])
            pg.get_by_role("button", name="Add to case").wait_for(timeout=120000)
            time.sleep(1.0)
            glide(pg.get_by_role("button", name="Add to case"), click=False)
        scene("next", do_next)
        pg.get_by_role("button", name="Add to case").click()
        pg.wait_for_selector("text=Conservation check", timeout=300000)
        settle(pg, quiet=4.0)
        pg.get_by_role("button", name="Latest").click()
        settle(pg, quiet=4.0)

        def do_round2():
            glide(pg.get_by_text("Statements ingested").first, click=False)
            time.sleep(5)
            tab("Money trail")
            time.sleep(4)
            scroll(330, 2)
            time.sleep(6)
            pg.mouse.move(1100, 700, steps=50)
        scene("round2", do_round2)
        to_top()

        tab("Audit log")
        settle(pg)
        scene("audit", lambda: (time.sleep(3), scroll(300, 5)))

        pg.goto(API + "/docs", wait_until="networkidle")
        time.sleep(2)

        def do_api():
            time.sleep(3)
            for _ in range(5):
                pg.evaluate("() => window.scrollBy({top: 260, behavior: 'smooth'})"); time.sleep(2.2)
        scene("api", do_api)

        pg.set_content(CLOSE)
        pg.mouse.move(-10, -10)
        scene("close")
        time.sleep(1)
        video = pg.video.path()
        ctx.close()
        b.close()
    Path(video).replace(V / "raw.webm")
    (V / "marks.json").write_text(json.dumps(marks, indent=1))
    print("done", V / "raw.webm")


def login(pg):
    pg.goto(APP, wait_until="networkidle")
    pg.wait_for_selector("text=Sign in", timeout=60000)
    pg.get_by_label("Username").fill("officer")
    pg.get_by_label("Password", exact=True).fill("tracehold-demo")
    pg.get_by_role("button", name="Sign in").click()
    pg.wait_for_selector("text=Open case", timeout=60000)


def open_case(pg):
    pg.get_by_test_id("stBaseButton-primary").filter(has_text="Open").click()
    pg.wait_for_selector("text=Conservation check", timeout=300000)
    settle(pg)


def settle(pg, quiet=2.0, timeout=300):
    """Wait until Streamlit has finished running the script and nothing is loading."""
    end = time.time() + timeout
    calm = None
    while time.time() < end:
        busy = pg.evaluate("""() => !!document.querySelector('[data-testid="stSpinner"]') ||
            [...document.querySelectorAll('[data-testid="stStatusWidget"]')].some(e => e.innerText.includes('Running'))""")
        if busy:
            calm = None
        elif calm is None:
            calm = time.time()
        elif time.time() - calm >= quiet:
            return
        time.sleep(0.25)


if __name__ == "__main__":
    main()
