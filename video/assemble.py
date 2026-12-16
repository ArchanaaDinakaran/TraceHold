"""Turn the recording into the finished video.

- each scene is cut from raw.webm, with smooth eased zooms into the parts being explained (focus.json)
- scenes are joined with cross-dissolves / slides
- sliding chapter titles, burned-in balanced two-line subtitles, the narration on one timeline

Outputs (in OUT): TraceHold_demo.mp4, TraceHold_demo.srt, narration.wav
    python assemble.py <work dir> <out dir> [--skip-cut]
"""
import json
import subprocess
import sys
import wave
from pathlib import Path

V = Path(sys.argv[1])
OUT = Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
LEAD, GAP = 0.6, 0.35                 # must match record.py
XF = 0.8                              # transition length between scenes
RAMP = 1.0                            # zoom in / out time
SRC_W, SRC_H = 1600, 900
FPS = 50                              # source is a steady 25 fps: every frame shown exactly twice,
                                      # while zooms and transitions move on every output frame

script = json.loads((V / "script.json").read_text(encoding="utf-8"))
marks = json.loads((V / "marks.json").read_text())
focus = json.loads((V / "focus.json").read_text()) if (V / "focus.json").exists() else []

CHAPTER = {"login": "Architecture & access", "cases": "The case", "evidence": "1 · Ingest & verify",
           "kpis": "2 · Match across banks", "trail": "3 · Trace the money", "mule": "4 · Mule risk",
           "hold": "5 · Hold plan", "delay": "6 · Cost of delay", "next": "7 · Next requests",
           "round2": "8 · Banks reply", "audit": "9 · Audit trail", "api": "REST API & tests"}
TRANSITION = {"login": "fade", "close": "fade", "api": "fadeblack"}


def run(cmd):
    r = subprocess.run(cmd, cwd=V, capture_output=True, text=True)
    if r.returncode:
        print(r.stderr[-4000:])
        raise SystemExit(f"failed: {' '.join(map(str, cmd[:8]))}")


def zoom_expr(wins):
    """ffmpeg expressions for zoom and centre over time, from zoom windows [(a, b, z, cx, cy)] (clip seconds).
    Each window eases in and out (smootherstep); windows never overlap, so their effects simply add up."""
    T = f"(in/{FPS})"
    if not wins:
        return "1", f"{SRC_W/2}", f"{SRC_H/2}"
    tz, tx, ty = [], [], []
    for a, b, z, cx, cy in wins:
        r = min(RAMP, (b - a) / 2.5)
        u = f"clip(min(({T}-{a:.3f})/{r:.3f},({b:.3f}-{T})/{r:.3f}),0,1)"
        e = f"({u}*{u}*{u}*({u}*(6*{u}-15)+10))"     # smootherstep: no jolt at start or end
        tz.append(f"{z - 1:.4f}*{e}")
        tx.append(f"{cx - SRC_W / 2:.2f}*{e}")
        ty.append(f"{cy - SRC_H / 2:.2f}*{e}")
    return "1+" + "+".join(tz), f"{SRC_W/2}+" + "+".join(tx), f"{SRC_H/2}+" + "+".join(ty)


def windows_for(a, b, src="raw.webm"):
    """Zoom windows inside scene [a, b] (raw seconds), as clip-relative times, trimmed so they never overlap."""
    out = []
    for f in focus:
        if f.get("src", "raw.webm") != src:
            continue
        s, e = f["t"]
        if e <= a or s >= b or e - s < 1.6:
            continue
        s, e = max(s - a, XF + 0.3), min(e, b) - a     # never zoom while the scene transition is still running
        bx = f["box"]
        pad = 60
        w, h = bx["width"] + 2 * pad, bx["height"] + 2 * pad
        z = max(1.0, min(2.1, 0.92 * min(SRC_W / w, SRC_H / h)))
        if z < 1.12:
            continue
        cx = min(max(bx["x"] + bx["width"] / 2, SRC_W / z / 2), SRC_W - SRC_W / z / 2)
        cy = min(max(bx["y"] + bx["height"] / 2, SRC_H / z / 2), SRC_H - SRC_H / z / 2)
        if out and s < out[-1][1]:
            s = out[-1][1]
        if e - s >= 1.6:
            out.append((s + 0.15, e, z, cx, cy))
    return out


# 1. scenes: cut, zoom, 1080p
clips, scene_len = [], []
for seg in script:
    a, b, *rest = marks[seg["id"]]
    src = rest[0] if rest else "raw.webm"      # a scene re-recorded on its own has its own file
    d = b - a
    clip = V / f"clip_{seg['id']}.mp4"
    only = sys.argv[sys.argv.index("--only") + 1].split(",") if "--only" in sys.argv else None
    if "--skip-cut" not in sys.argv and (only is None or seg["id"] in only):
        wins = windows_for(a, b, src)
        z, cx, cy = zoom_expr(wins)
        # 2x upscale first so the moving crop is smooth (sub-pixel steps), then zoompan back to 1080p.
        UP = 2
        vf = (f"fps={FPS},scale={SRC_W*UP}:{SRC_H*UP}:flags=lanczos,"
              f"zoompan=z='{z}':x='clip(({cx})*{UP}-iw/zoom/2,0,iw-iw/zoom)':"
              f"y='clip(({cy})*{UP}-ih/zoom/2,0,ih-ih/zoom)':d=1:s=1920x1080:fps={FPS},format=yuv420p")
        (V / f"vf_{seg['id']}.txt").write_text(vf)
        run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{a:.3f}", "-t", f"{d:.3f}", "-i", src,
             "-/filter:v", f"vf_{seg['id']}.txt", "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "17",
             clip.name])
        print(f"  {seg['id']}: {d:.1f}s, {len(wins)} zooms", flush=True)
    clips.append(clip)
    scene_len.append(d)

starts, t = [], 0.0
for d in scene_len:
    starts.append(t)
    t += d - XF
total = starts[-1] + scene_len[-1]


# 2. narration timeline and subtitle cues
def read(p):
    with wave.open(str(p)) as w:
        return w.getparams(), w.readframes(w.getnframes())


params, _ = read(V / "tts" / f"{script[0]['id']}_0.wav")
rate, width, ch = params.framerate, params.sampwidth, params.nchannels
buf = bytearray(int((total + 1) * rate) * width * ch)


def _split_balanced(text, n, bonus=1.0):
    words = text.split()
    if n <= 1 or len(words) < 2:
        return [text]
    out, rest = [], words
    for k in range(n, 1, -1):
        target = len(" ".join(rest)) / k
        best, best_cost = 1, None
        for i in range(1, len(rest)):
            pos = len(" ".join(rest[:i]))
            cost = abs(pos - target) - bonus * (30 if rest[i - 1][-1] in ".?" else 14 if rest[i - 1][-1] in ",;:" else 0)
            if best_cost is None or cost < best_cost:
                best, best_cost = i, cost
        out.append(" ".join(rest[:best]))
        rest = rest[best:]
    out.append(" ".join(rest))
    return out


def chunks(text, per_cue=104, per_line=56):
    n = -(-len(text) // per_cue)
    return ["\n".join(_split_balanced(p, 2, bonus=0.25)) if len(p) > per_line else p
            for p in _split_balanced(text, n)]


cues = []
for seg, t0 in zip(script, starts):
    t = t0 + LEAD
    for i, text in enumerate(seg["lines"]):
        p, frames = read(V / "tts" / f"{seg['id']}_{i}.wav")
        off = int(t * rate) * width * ch
        buf[off:off + len(frames)] = frames
        dur = len(frames) / (width * ch) / rate
        pieces = chunks(text)
        wts = [len(x.replace("\n", " ")) for x in pieces]
        s = t
        for piece, wt in zip(pieces, wts):
            e = s + dur * wt / sum(wts)
            cues.append((s, e, piece))
            s = e
        t += dur + GAP

with wave.open(str(OUT / "narration.wav"), "wb") as w:
    w.setnchannels(ch); w.setsampwidth(width); w.setframerate(rate)
    w.writeframes(bytes(buf[: int(total * rate) * width * ch]))


def ts(x):
    h, r = divmod(x, 3600); m, s = divmod(r, 60)
    return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s - int(s)) * 1000)) % 1000:03d}"


srt = "".join(f"{k}\n{ts(s)} --> {ts(e - 0.02)}\n{x}\n\n" for k, (s, e, x) in enumerate(cues, 1))
(OUT / "TraceHold_demo.srt").write_text(srt, encoding="utf-8")
(V / "subs.srt").write_text(srt, encoding="utf-8")

# 3. one filter graph: transitions, sliding chapter titles, subtitles
lines, prev = [], "[0:v]"
for i in range(1, len(clips)):
    kind = TRANSITION.get(script[i]["id"], "smoothleft")
    lines.append(f"{prev}[{i}:v]xfade=transition={kind}:duration={XF}:offset={starts[i]:.3f}[x{i}]")
    prev = f"[x{i}]"
font = "C\\\\:/Windows/Fonts/seguisb.ttf"
draw = []
for seg, t0 in zip(script, starts):
    name = CHAPTER.get(seg["id"])
    if not name:
        continue
    a, b = t0 + XF + 0.2, t0 + XF + 4.6
    # slides in from the left, holds, slides back out
    slide = (f"if(lt(t\\,{a + 0.45:.2f})\\,-tw-80+(tw+140)*((t-{a:.2f})/0.45)\\,"
             f"if(gt(t\\,{b - 0.45:.2f})\\,60-(tw+140)*((t-{b - 0.45:.2f})/0.45)\\,60))")
    txt = name.replace(":", "\\:").replace("'", "").replace("&", "and")
    en = f"between(t\\,{a:.2f}\\,{b:.2f})"
    draw.append(f"drawtext=fontfile={font}:text='{txt}':fontsize=34:fontcolor=white:x={slide}:y=60:"
                f"box=1:boxcolor=0x0f1720@0.9:boxborderw=18|26:enable={en}")
style = ("FontName=Segoe UI,FontSize=8.5,PrimaryColour=&H00FFFFFF,OutlineColour=&H70000000,"
         "BorderStyle=3,Outline=3,Shadow=0,MarginV=22,Alignment=2")
lines.append(f"{prev}{','.join(draw)},subtitles=subs.srt:force_style='{style}',format=yuv420p[v]")
(V / "graph.txt").write_text(";\n".join(lines), encoding="utf-8")

cmd = ["ffmpeg", "-y", "-loglevel", "error"]
for c in clips:
    cmd += ["-i", c.name]
cmd += ["-i", str(OUT / "narration.wav"), "-/filter_complex", "graph.txt", "-map", "[v]", "-map", f"{len(clips)}:a",
        "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-r", str(FPS),
        "-pix_fmt", "yuv420p", "-profile:v", "high",      # 4:2:0 High profile: plays in every Windows/phone player
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
        "-af", "loudnorm=I=-16:TP=-1.5", "-shortest", "-movflags", "+faststart", str(OUT / "TraceHold_demo.mp4")]
run(cmd)
print(f"done: {total / 60:.1f} min, {len(cues)} cues, {len(focus)} zoom targets -> {OUT}")
