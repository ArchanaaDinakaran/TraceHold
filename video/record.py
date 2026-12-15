"""Drive the live TraceHold app in Edge and record it, scene by scene, timed to the narration.

Inside the page: spotlight highlights with callout labels, an animated architecture diagram, animated cards.
Writes raw.webm, marks.json (scene start/end in raw.webm seconds) and focus.json (zoom targets: time window
plus the on-screen box), which assemble.py turns into smooth zooms.
"""
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

V = Path(sys.argv[1])
REPO = Path(sys.argv[2])
APP, API = "http://localhost:8599", "http://localhost:8600"
LEAD, GAP, TAIL = 0.6, 0.35, 0.8          # must match assemble.py
LINES = json.loads((V / "durations.json").read_text())
DUR = {k: LEAD + sum(v) + GAP * len(v) + TAIL for k, v in LINES.items()}
ROUND2 = sorted((REPO / "examples" / "goa_candolim" / "statements" / "round2_follow_up").iterdir())
W, H = 1600, 900

OVERLAY_JS = r"""
(() => {
  const css = `
  #th-cursor{position:fixed;left:-50px;top:-50px;width:22px;height:22px;border-radius:50%;background:rgba(229,83,61,.30);
    border:2px solid rgba(229,83,61,.95);pointer-events:none;z-index:2147483647;transform:translate(-50%,-50%);
    transition:width .12s,height .12s}
  .th-spot{position:fixed;border:3px solid #e5533d;border-radius:12px;pointer-events:none;z-index:2147483600;
    box-shadow:0 0 0 9999px rgba(12,18,26,0);opacity:0;transform:scale(1.06);
    transition:opacity .45s ease, transform .45s cubic-bezier(.2,.8,.2,1), box-shadow .6s ease}
  .th-spot.on{opacity:1;transform:scale(1);box-shadow:0 0 0 9999px rgba(12,18,26,.38)}
  .th-spot::after{content:"";position:absolute;inset:-3px;border-radius:12px;border:3px solid #e5533d;
    animation:thpulse 1.6s ease-out infinite}
  @keyframes thpulse{0%{opacity:.9;transform:scale(1)}100%{opacity:0;transform:scale(1.08)}}
  .th-label{position:fixed;z-index:2147483601;pointer-events:none;background:#0f1720;color:#fff;
    font:600 17px 'Segoe UI',system-ui,sans-serif;padding:9px 16px;border-radius:10px;max-width:560px;
    box-shadow:0 8px 24px rgba(0,0,0,.25);opacity:0;transform:translateY(10px);
    transition:opacity .45s ease .15s, transform .45s cubic-bezier(.2,.8,.2,1) .15s}
  .th-label b{color:#ff8a73;font-weight:700}
  .th-label.on{opacity:1;transform:translateY(0)}
  #th-arch{position:fixed;inset:0;z-index:2147483500;background:rgba(15,23,32,.94);display:flex;align-items:center;
    justify-content:center;opacity:0;transition:opacity .6s ease;font-family:'Segoe UI',system-ui,sans-serif}
  #th-arch.on{opacity:1}
  `;
  const add = () => {
    if (window.__thReady || !document.head || !document.body) return;
    window.__thReady = true;
    const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);
    const c = document.createElement('div'); c.id = 'th-cursor'; document.body.appendChild(c);
    document.addEventListener('mousemove', e => { c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px'; }, true);
    document.addEventListener('mousedown', () => { c.style.width = '14px'; c.style.height = '14px'; }, true);
    document.addEventListener('mouseup', () => { c.style.width = '22px'; c.style.height = '22px'; }, true);
  };
  window.thFocus = (b, label, pad) => {
    window.thClear(true);
    pad = pad ?? 8;
    const s = document.createElement('div'); s.className = 'th-spot';
    Object.assign(s.style, {left: (b.x - pad) + 'px', top: (b.y - pad) + 'px',
                            width: (b.width + 2 * pad) + 'px', height: (b.height + 2 * pad) + 'px'});
    document.body.appendChild(s);
    let l = null;
    if (label) {
      l = document.createElement('div'); l.className = 'th-label'; l.innerHTML = label;
      document.body.appendChild(l);
      const below = b.y + b.height + pad + 14, lw = Math.min(560, l.offsetWidth);
      const top = below + 50 < innerHeight ? below : Math.max(10, b.y - pad - 14 - l.offsetHeight);
      l.style.top = top + 'px';
      l.style.left = Math.max(12, Math.min(innerWidth - lw - 12, b.x)) + 'px';
    }
    requestAnimationFrame(() => requestAnimationFrame(() => { s.classList.add('on'); l && l.classList.add('on'); }));
    window.__thFocus = [s, l];
  };
  window.thClear = (now) => {
    (window.__thFocus || []).forEach(e => { if (!e) return; e.classList.remove('on'); setTimeout(() => e.remove(), now ? 0 : 500); });
    window.__thFocus = [];
  };
  window.thOverlay = (html) => {
    const o = document.createElement('div'); o.id = 'th-arch'; o.innerHTML = html; document.body.appendChild(o);
    requestAnimationFrame(() => requestAnimationFrame(() => o.classList.add('on')));
  };
  window.thOverlayOff = () => { const o = document.getElementById('th-arch'); if (o) { o.classList.remove('on'); setTimeout(() => o.remove(), 700); } };
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', add) : add();
})();
"""

ARCH = """
<style>
.ar{display:flex;align-items:center;gap:26px;color:#f3f1ea}
.bx{background:#18232f;border:2px solid #2f4152;border-radius:16px;padding:20px 22px;width:230px;opacity:0;
  transform:translateY(18px);animation:up .6s cubic-bezier(.2,.8,.2,1) forwards}
.bx h3{margin:0 0 8px;font-size:23px}.bx p{margin:0;font-size:15px;color:#aeb7c0;line-height:1.4}
.bx.hot{border-color:#e5533d}
.ar .arr{width:46px;height:4px;background:linear-gradient(90deg,#e5533d 50%,transparent 50%);background-size:14px 4px;
  opacity:0;animation:fl .5s linear infinite, ap .4s ease forwards}
@keyframes up{to{opacity:1;transform:none}} @keyframes ap{to{opacity:1}} @keyframes fl{to{background-position:14px 0}}
.cap{position:absolute;top:120px;width:100%;text-align:center;color:#fff;font:700 38px 'Segoe UI'}
.srv{position:absolute;bottom:130px;width:100%;text-align:center;color:#9fb0bf;font:500 19px 'Segoe UI';opacity:0;
  animation:ap .6s ease 3.4s forwards}
.srv span{border:2px dashed #3d5266;border-radius:30px;padding:10px 26px}
</style>
<div class="cap">How TraceHold is built</div>
<div class="ar">
 <div class="bx" style="animation-delay:.2s"><h3>Bank statements</h3><p>CSV, Excel and PDF from any bank, plus NCRP complaints</p></div>
 <div class="arr" style="animation-delay:0s,.7s"></div>
 <div class="bx hot" style="animation-delay:.9s"><h3>Python engine</h3><p>parse &amp; reconcile, cross-bank matching, tracing, mule scoring, min-cut</p></div>
 <div class="arr" style="animation-delay:0s,1.4s"></div>
 <div class="bx" style="animation-delay:1.6s"><h3>FastAPI backend</h3><p>roles, audit chain, uploads, reports, PostgreSQL</p></div>
 <div class="arr" style="animation-delay:0s,2.1s"></div>
 <div class="bx" style="animation-delay:2.3s"><h3>Investigator UI</h3><p>Streamlit screen used in this demo</p></div>
</div>
<div class="srv"><span>Runs on one police server, fully offline: no case data leaves the station</span></div>
"""

CARD = """<html><head><style>
body{margin:0;height:100vh;overflow:hidden;display:flex;align-items:center;justify-content:center;background:#0f1720;
font-family:'Segoe UI',system-ui,sans-serif;color:#f3f1ea}
.w{width:1180px;position:relative;z-index:2}
h1{font-size:96px;margin:0 0 6px;letter-spacing:-1px;opacity:0;transform:translateY(24px);animation:up .9s cubic-bezier(.2,.8,.2,1) .2s forwards}
h1 span{color:#e5533d}
.s{font-size:30px;color:#c9c6bb;margin-bottom:46px;opacity:0;animation:up .9s ease .7s forwards;transform:translateY(16px)}
.g{display:grid;grid-template-columns:repeat(%COLS%,1fr);gap:22px}
.c{background:#18232f;border:1px solid #2a3846;border-radius:14px;padding:22px 24px;opacity:0;transform:translateY(24px);
   animation:up .8s cubic-bezier(.2,.8,.2,1) forwards}
.c:nth-child(1){animation-delay:1.3s}.c:nth-child(2){animation-delay:1.6s}.c:nth-child(3){animation-delay:1.9s}.c:nth-child(4){animation-delay:2.2s}
.c b{display:block;font-size:%BIG%px;color:#fff;margin-bottom:6px} .c i{font-style:normal;font-size:19px;color:#aeb7c0}
.f{margin-top:40px;font-size:18px;color:#7f8a95;opacity:0;animation:up .8s ease 2.8s forwards}
@keyframes up{to{opacity:1;transform:none}}
svg{position:fixed;inset:0;z-index:1;opacity:.5}
.ln{fill:none;stroke:#e5533d;stroke-width:2;stroke-dasharray:8 10;animation:dash 2.5s linear infinite}
.nd{fill:#e5533d;opacity:.8}
@keyframes dash{to{stroke-dashoffset:-36}}
</style></head><body>
<svg viewBox="0 0 1600 900" preserveAspectRatio="none">
 <path class="ln" d="M60,820 C300,760 360,640 560,700 S900,860 1100,760 1500,640 1560,700"/>
 <path class="ln" d="M40,120 C260,200 420,60 640,130 S1040,240 1240,140 1480,90 1580,150" style="animation-duration:3.2s"/>
 <circle class="nd" cx="560" cy="700" r="6"/><circle class="nd" cx="1100" cy="760" r="6"/>
 <circle class="nd" cx="640" cy="130" r="6"/><circle class="nd" cx="1240" cy="140" r="6"/>
</svg>
<div class="w">%BODY%</div>%SCRIPT%</body></html>"""

TITLE = (CARD.replace("%COLS%", "3").replace("%BIG%", "30").replace("%SCRIPT%", "").replace("%BODY%", """
<h1>Trace<span>Hold</span></h1>
<div class="s">Follow stolen money through mule accounts, and hold it in time.</div>
<div class="g">
<div class="c"><b>Ingest &amp; verify</b><i>Statements from any bank, reconciled row by row, SHA-256 fingerprinted</i></div>
<div class="c"><b>Trace &amp; detect</b><i>Cross-bank matching, four legal tracing rules, explainable mule scores</i></div>
<div class="c"><b>Act</b><i>Ranked liens, minimum-cost cut, next s.94 BNSS requests, signed audit log</i></div>
</div>
<div class="f">Demonstrated on a synthetic replica of a publicly reported case. No real victim or account data.</div>"""))

COUNT = """<script>
setTimeout(() => document.querySelectorAll('[data-to]').forEach(el => {
  const to = +el.dataset.to, of = el.dataset.of || '', suf = el.dataset.suf || '', dec = +(el.dataset.dec || 0), t0 = performance.now();
  const step = now => { const u = Math.min(1, (now - t0) / 1600), e = 1 - Math.pow(1 - u, 3);
    el.textContent = (to * e).toFixed(dec) + suf + of; if (u < 1) requestAnimationFrame(step); };
  requestAnimationFrame(step);
}), 1300);
</script>"""

CLOSE = (CARD.replace("%COLS%", "4").replace("%BIG%", "46").replace("%SCRIPT%", COUNT).replace("%BODY%", """
<h1>Trace<span>Hold</span></h1>
<div class="s">Goa (Candolim) replica, scored against its answer key</div>
<div class="g">
<div class="c"><b data-to="71" data-of=" / 71">0</b><i>fraud payments found in the statements</i></div>
<div class="c"><b data-to="209" data-of=" / 209">0</b><i>statements reconcile row by row</i></div>
<div class="c"><b data-to="100" data-suf="%">0</b><i>of HIGH-risk flags are real mules (87.5% of mules caught)</i></div>
<div class="c"><b data-to="0" data-of=" / 73">0</b><i>legitimate decoy accounts flagged HIGH</i></div>
</div>
<div class="f">Next: real anonymised bank exports &middot; OCR for scanned statements &middot; pilot with a cyber crime cell</div>"""))


def main():
    marks, focus = {}, []
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        w = b.new_page(viewport={"width": W, "height": H})          # warm the server cache (not recorded)
        login(w)
        open_case(w)
        w.close()

        ctx = b.new_context(viewport={"width": W, "height": H}, record_video_dir=str(V / "rawvid"),
                            record_video_size={"width": W, "height": H})
        ctx.add_init_script(OVERLAY_JS)
        pg = ctx.new_page()
        t0 = time.monotonic()
        now = lambda: time.monotonic() - t0
        pg.set_content(TITLE)
        pg.mouse.move(-20, -20)
        cur = {"name": None, "start": 0.0}

        def scene(name, act=None):
            cur.update(name=name, start=now())
            if act:
                try:
                    act()
                except Exception as e:                       # a missed highlight must not end the recording
                    print("  scene action problem:", name, repr(e)[:200], flush=True)
            left = DUR[name] - (now() - cur["start"])
            if left > 0:
                time.sleep(left)
            pg.evaluate("() => window.thClear && window.thClear()")
            marks[name] = [round(cur["start"], 3), round(now(), 3)]
            print(name, marks[name], flush=True)

        def line(i):
            """Wait until narration line i of the current scene starts."""
            d = LINES[cur["name"]]
            at = cur["start"] + LEAD + sum(d[:i]) + GAP * i
            if at > now():
                time.sleep(at - now())

        def box_of(loc):
            loc.scroll_into_view_if_needed(timeout=5000)
            return loc.bounding_box()

        def spot(target, label=None, secs=None, zoom=True, pad=8, frac=None):
            """Highlight a locator (or an {x,y,width,height} box), show a callout, log a zoom window."""
            bb = target if isinstance(target, dict) else box_of(target)
            if bb is None:
                return
            if frac:                                          # part of the box: (x0, y0, x1, y1) fractions
                x0, y0, x1, y1 = frac
                bb = {"x": bb["x"] + bb["width"] * x0, "y": bb["y"] + bb["height"] * y0,
                      "width": bb["width"] * (x1 - x0), "height": bb["height"] * (y1 - y0)}
            pg.evaluate("([b, l, p]) => window.thFocus(b, l, p)", [bb, label, pad])
            pg.mouse.move(bb["x"] + bb["width"] * 0.6, bb["y"] + bb["height"] / 2, steps=25)
            start = now()
            if secs:
                time.sleep(secs)
                end_spot(start, bb, zoom)
            return (start, bb, zoom)

        def end_spot(start, bb, zoom=True):
            pg.evaluate("() => window.thClear()")
            if zoom:
                focus.append({"t": [round(start, 3), round(now(), 3)], "box": bb})

        def hold(s, until_line=None, extra=0.0):
            if until_line is not None:
                line(until_line)
            if extra > 0:
                time.sleep(extra)
            if s:
                end_spot(*s)

        def scroll(px, secs):
            n = max(1, int(secs / 0.04))
            for _ in range(n):
                pg.evaluate("d => document.querySelector('[data-testid=\"stMain\"]')?.scrollBy(0, d)", px / n)
                time.sleep(0.04)

        def glide(loc, click=True):
            bb = box_of(loc)
            pg.mouse.move(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2, steps=30)
            time.sleep(0.3)
            if click:
                pg.mouse.down(); time.sleep(0.08); pg.mouse.up()

        def tab(name):
            glide(pg.get_by_role("tab").filter(has_text=name).first)
            time.sleep(1.0)

        def to_top():
            pg.evaluate("() => document.querySelector('[data-testid=\"stMain\"]')?.scrollTo({top:0})")
            time.sleep(0.6)

        vis = lambda sel: pg.locator(f"{sel}:visible").first

        def up(text, testid):
            """The whole widget (metric, alert, ...) that contains this text."""
            el = pg.get_by_text(text).first
            anc = el.locator(f"xpath=ancestor::*[@data-testid='{testid}'][1]")
            return anc if anc.count() else el
        rest = lambda: DUR[cur["name"]] - (now() - cur["start"]) - 1.2

        # ---------------------------------------------------------------- scenes
        scene("title")

        pg.goto(APP, wait_until="networkidle")
        pg.wait_for_selector("text=Sign in", timeout=60000)
        time.sleep(1)

        def do_login():
            s = spot(pg.get_by_text("Where is the victim").first, "Three questions an investigator must answer fast",
                     pad=10)
            hold(s, until_line=1)
            pg.evaluate("h => window.thOverlay(h)", ARCH)
            line(2)
            pg.evaluate("() => window.thOverlayOff()")
            time.sleep(0.8)
            form = pg.locator("[data-testid='stForm']").first
            s = spot(form, "Role-based sign-in &middot; <b>PBKDF2</b> 600k rounds &middot; lockout &middot; "
                           "<b>2FA</b> on the API", pad=10)
            glide(pg.get_by_label("Username"))
            pg.keyboard.type("officer", delay=110)
            glide(pg.get_by_label("Password", exact=True))
            pg.keyboard.type("tracehold-demo", delay=90)
            hold(s, until_line=3, extra=4.0)
        scene("login", do_login)
        pg.get_by_role("button", name="Sign in").click()
        pg.wait_for_selector("text=Open case", timeout=60000)
        settle(pg)

        def do_cases():
            s = spot(vis("[data-testid='stDataFrame']"), "Goa replica: <b>40</b> complaints &middot; <b>100</b> "
                                                         "round-1 statements", pad=6)
            hold(s, until_line=2, extra=2.5)
            glide(pg.get_by_test_id("stBaseButton-primary").filter(has_text="Open"), click=False)
        scene("cases", do_cases)
        pg.get_by_test_id("stBaseButton-primary").filter(has_text="Open").click()
        pg.wait_for_selector("text=Conservation check", timeout=300000)
        settle(pg)

        def do_evidence():
            table = vis("[data-testid='stDataFrame']")
            s = spot(table, "CSV &middot; Excel &middot; PDF, one layout per bank", frac=(0, 0, 0.36, 1), pad=4)
            hold(s, until_line=1, extra=0.2)
            s = spot(table, "Columns recognised <b>by meaning</b>, not hard-coded per bank", frac=(0.23, 0, 0.58, 0.32),
                     pad=4)
            hold(s, until_line=3)
            s = spot(up("Reconciled (opening", "stMetric"),
                     "opening + credits &minus; debits = printed balance, <b>every row</b>", pad=10)
            hold(s, until_line=4)
            s = spot(table, "<b>SHA-256</b> of each file &rarr; Section 63 BSA certificate", frac=(0.70, 0, 1, 0.6),
                     pad=4)
            hold(s, extra=rest())
        scene("evidence", do_evidence)
        to_top()

        def do_kpis():
            s = spot(up("Cross-bank transfers matched", "stMetric"),
                     "Debit in one bank &harr; credit in another", pad=10)
            hold(s, until_line=1)
            s = spot(up("Cross-bank transfers matched", "stMetric"),
                     "<b>RRN / UTR</b> first &middot; else amount + time window per mode &rarr; officer review", pad=10,
                     zoom=False)
            hold(s, until_line=2)
            bb = box_of(pg.get_by_text("Victim money moved").first)
            row = {"x": bb["x"] - 6, "y": bb["y"] - 6, "width": W - bb["x"] - 70, "height": 90}
            s = spot(row, "The situation at the <b>golden hour</b>: 30 min after the first complaint", pad=6)
            hold(s, until_line=3)
            s = spot(up("Conservation check", "stMetric"),
                     "held + cashed out + beyond our data = money moved &rarr; <b>gap &lt; &#8377;1</b>", pad=10)
            hold(s, extra=rest())
        scene("kpis", do_kpis)

        tab("Money trail")
        time.sleep(6)
        scroll(330, 1.2)
        settle(pg)

        def do_trail():
            g = pg.locator("iframe").first
            s = spot(g, "Only the victims' money, hop by hop", pad=2, zoom=False)
            hold(s, until_line=1)
            gb = box_of(g)
            s = spot(gb, "Mixed with a mule's own money? Four legal rules: <b>FIFO &middot; pro-rata &middot; LIBR "
                         "&middot; taint-first</b>", frac=(0.18, 0.05, 0.62, 0.75), pad=2)
            hold(s, until_line=3)
            legend = pg.get_by_text("High-risk mule").first.locator("..").locator("..")
            s = spot(legend, "Blue: victims &middot; red/orange: suspected mules &middot; hollow: not in our data yet",
                     pad=6)
            hold(s, extra=rest())
        scene("trail", do_trail)
        to_top()

        tab("Mule risk")
        settle(pg)
        scroll(250, 0.6)

        def do_mule():
            table = vis("[data-testid='stDataFrame']")
            s = spot(table, "Every point has a <b>plain-English reason</b>", frac=(0.2, 0, 0.75, 0.45), pad=4)
            hold(s, until_line=1, extra=2)
            hold(None, until_line=2)
            s = spot(table, "Aged business account + large credits gone within the hour = <b>no protection</b>",
                     frac=(0, 0, 1, 0.3), pad=4, zoom=False)
            hold(s, until_line=3)
            scroll(500, 3)
            time.sleep(1.5)
        scene("mule", do_mule)
        to_top()

        tab("Hold plan")
        settle(pg)

        def do_hold():
            s = spot(up("Priority 1", "stAlert"), "Liens ranked by <b>expected recovery</b>", pad=6)
            hold(s, until_line=1)
            table = vis("[data-testid='stDataFrame']")
            s = spot(table, "Traced amount only &middot; <b>range across the four rules</b> shows contestable holds",
                     frac=(0.27, 0, 0.67, 0.55), pad=4)
            hold(s, until_line=2)
            s = spot(table, "Chance still there, from each account's own <b>dwell time</b>", frac=(0.66, 0, 0.85, 0.55),
                     pad=4)
            hold(s, until_line=3)
            head = pg.get_by_text("Fewest accounts to block every route").first
            head.scroll_into_view_if_needed()
            time.sleep(0.8)
            s = spot(head.locator("..").locator(".."), "<b>Edmonds-Karp</b> max-flow / min-cut: fewest holds that "
                                                       "block every route to cash-out", pad=8)
            hold(s, extra=rest())
        scene("hold", do_hold)
        to_top()

        tab("Delay cost")
        settle(pg)
        scroll(300, 0.6)

        def do_delay():
            chart = vis(".vega-embed")
            hold(None, until_line=1)
            s = spot(chart, "Replayed every <b>10 minutes</b> after each complaint", pad=6, zoom=False)
            hold(s, until_line=2)
            s = spot(chart, "All 40 victims together: steepest loss in the <b>first hours</b>", frac=(0, 0.05, 0.55, 0.75),
                     pad=4)
            hold(s, extra=rest())
        scene("delay", do_delay)
        to_top()

        tab("Next requests")
        settle(pg)

        def do_next():
            table = vis("[data-testid='stDataFrame']")
            s = spot(table, "Exactly which accounts to request next, and how much went to each", pad=4)
            hold(s, until_line=1)
            s = spot(pg.get_by_text("Where the trail leaves our data").first, "Drafted <b>Section 94 BNSS</b> notices",
                     pad=8, zoom=False)
            hold(s, until_line=2)
            to_top()
            tab("Case & evidence")
            glide(pg.get_by_text("Add statements (e.g. when banks reply)").first)
            time.sleep(1.2)
            pg.locator('[data-testid="stFileUploader"] input[type=file]').first.set_input_files([str(x) for x in ROUND2])
            btn = pg.get_by_role("button", name="Add to case")
            btn.wait_for(timeout=120000)
            time.sleep(0.6)
            spot(btn, "36 round-2 statements arrive", pad=10, zoom=False)
            glide(btn, click=False)
        scene("next", do_next)
        pg.evaluate("() => window.thClear(true)")
        pg.get_by_role("button", name="Add to case").click()
        pg.wait_for_selector("text=Conservation check", timeout=300000)
        settle(pg, quiet=4.0)
        pg.get_by_role("button", name="Latest").click()
        settle(pg, quiet=4.0)
        to_top()

        def do_round2():
            bb = box_of(pg.get_by_text("Victim money moved").first)
            row = {"x": bb["x"] - 6, "y": bb["y"] - 6, "width": W - bb["x"] - 70, "height": 90}
            s = spot(row, "Trail extended automatically: <b>136 statements</b>, all 40 complaints", pad=6)
            hold(s, until_line=1)
            tab("Money trail")
            time.sleep(1.5)
            scroll(330, 1.0)
            time.sleep(1.0)
            s = spot(pg.locator("iframe").first, "Precision <b>100%</b> &middot; recall <b>87.5%</b> "
                                                 "&middot; <b>0 of 73</b> decoys flagged", pad=2, zoom=False)
            hold(s, extra=rest())
        scene("round2", do_round2)
        to_top()

        tab("Audit log")
        settle(pg)

        def do_audit():
            s = spot(up("Hash chain INTACT", "stAlert"),
                     "Each entry carries the <b>SHA-256 of the previous one</b>", pad=8)
            hold(s, until_line=1)
            s = spot(vis("[data-testid='stDataFrame']"), "Edit any entry and the chain breaks &middot; head signed "
                                                         "with a server key", frac=(0, 0, 1, 0.5), pad=4)
            hold(s, extra=rest())
        scene("audit", do_audit)

        pg.goto(API + "/docs", wait_until="networkidle")
        pg.wait_for_selector(".info .title", timeout=30000)   # Swagger renders after network idle
        time.sleep(1.5)

        def do_api():
            s = spot(pg.locator(".info").first, "Same engine, as a <b>REST API</b> (FastAPI, OpenAPI docs)", pad=10,
                     zoom=False)
            hold(s, until_line=1)
            pg.evaluate("() => document.querySelector('[id^=operations-tag-cases]')"
                        ".scrollIntoView({behavior: 'smooth', block: 'start'})")
            time.sleep(1.4)
            tag = pg.locator("[id^=operations-tag-cases]")
            ops = tag.locator("xpath=..").locator(".opblock")
            head, last = tag.bounding_box(), ops.nth(min(5, ops.count() - 1)).bounding_box()
            box = {"x": head["x"], "y": head["y"], "width": head["width"] * 0.62,
                   "height": last["y"] + last["height"] - head["y"]}
            s = spot(box, "Cases &middot; uploads with size limits &middot; zip-bomb checks &middot; link review", pad=6)
            hold(s, until_line=2)
            pg.evaluate("() => window.scrollTo({top: 0, behavior: 'smooth'})")
            time.sleep(1.0)
            s = spot(pg.locator(".info").first, "<b>62</b> automated tests + dependency vulnerability scan on every push",
                     pad=10, zoom=False)
            hold(s, extra=rest())
        scene("api", do_api)

        pg.set_content(CLOSE)
        pg.mouse.move(-20, -20)
        scene("close")
        time.sleep(1)
        video = pg.video.path()
        ctx.close()
        b.close()
    Path(video).replace(V / "raw.webm")
    (V / "marks.json").write_text(json.dumps(marks, indent=1))
    (V / "focus.json").write_text(json.dumps(focus, indent=1))
    print("done", V / "raw.webm", len(focus), "zooms")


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
