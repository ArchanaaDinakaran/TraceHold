"""Cut the recorded scenes, lay the narration on one timeline, write subtitles, and render the final MP4.

Outputs (in OUT): TraceHold_demo.mp4 (subtitles burned in), TraceHold_demo.srt, narration.wav
"""
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

V = Path(sys.argv[1])
OUT = Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
GAP, LEAD = 0.35, 0.3
FADE = 0.25

script = json.loads((V / "script.json").read_text(encoding="utf-8"))
marks = json.loads((V / "marks.json").read_text())


def run(cmd):
    r = subprocess.run(cmd, cwd=V, capture_output=True, text=True)
    if r.returncode:
        print(r.stderr[-3000:])
        raise SystemExit(f"failed: {' '.join(map(str, cmd[:6]))}")


# 1. cut each scene from the raw recording (re-encoded, constant 30 fps, faded at the joins)
clips, scene_len = [], []
for seg in script:
    a, b = marks[seg["id"]]
    if "--skip-cut" in sys.argv:
        clips.append(V / f"clip_{seg['id']}.mp4"); scene_len.append(b - a); continue
    d = b - a
    clip = V / f"clip_{seg['id']}.mp4"
    vf = (f"fps=30,scale=1920:1080:flags=lanczos,format=yuv420p,"
          f"fade=t=in:st=0:d={FADE},fade=t=out:st={d - FADE:.3f}:d={FADE}")
    run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{a:.3f}", "-i", "raw.webm", "-t", f"{d:.3f}",
         "-vf", vf, "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "18", clip.name])
    clips.append(clip)
    scene_len.append(d)

if "--skip-cut" not in sys.argv:
  (V / "concat.txt").write_text("".join(f"file '{c.name}'\n" for c in clips))
  run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", "video.mp4"])


# 2. narration on one timeline, and subtitle cues from the exact sentence timings
def read(p):
    with wave.open(str(p)) as w:
        return w.getparams(), w.readframes(w.getnframes())


params, _ = read(V / "tts" / f"{script[0]['id']}_0.wav")
rate, width, ch = params.framerate, params.sampwidth, params.nchannels
total = sum(scene_len)
buf = bytearray(int(total * rate + rate) * width * ch)


def _split_balanced(text, n, bonus=1.0):
    """Split text into n pieces of similar length, at word boundaries (preferring punctuation)."""
    words = text.split()
    if n <= 1 or len(words) < 2:
        return [text]
    out, rest = [], words
    for k in range(n, 1, -1):
        target = len(" ".join(rest)) / k
        best, best_cost, pos = 1, None, 0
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
    """Subtitle cues of at most two balanced lines each."""
    n = -(-len(text) // per_cue)
    cues = []
    for piece in _split_balanced(text, n):
        cues.append("\n".join(_split_balanced(piece, 2, bonus=0.25)) if len(piece) > per_line else piece)
    return cues


cues = []
t_scene = 0.0
for seg, d in zip(script, scene_len):
    t = t_scene + LEAD
    for i, line in enumerate(seg["lines"]):
        p, frames = read(V / "tts" / f"{seg['id']}_{i}.wav")
        assert (p.framerate, p.sampwidth, p.nchannels) == (rate, width, ch)
        n = len(frames) // (width * ch)
        off = int(t * rate) * width * ch
        buf[off:off + len(frames)] = frames
        dur = n / rate
        pieces = chunks(line)
        weights = [len(x.replace(chr(10), ' ')) for x in pieces]
        s = t
        for piece, wgt in zip(pieces, weights):
            e = s + dur * wgt / sum(weights)
            cues.append((s, e, piece))
            s = e
        t += dur + GAP
    t_scene += d

with wave.open(str(OUT / "narration.wav"), "wb") as w:
    w.setnchannels(ch); w.setsampwidth(width); w.setframerate(rate)
    w.writeframes(bytes(buf[: int(total * rate) * width * ch]))


def ts(x):
    h, r = divmod(x, 3600); m, s = divmod(r, 60)
    return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s - int(s)) * 1000)) % 1000:03d}"


srt = "".join(f"{k}\n{ts(s)} --> {ts(e - 0.02)}\n{text}\n\n" for k, (s, e, text) in enumerate(cues, 1))
(OUT / "TraceHold_demo.srt").write_text(srt, encoding="utf-8")
(V / "subs.srt").write_text(srt, encoding="utf-8")

# 3. final render: burned-in subtitles + narration (AAC), web-friendly MP4
style = ("FontName=Segoe UI,FontSize=17,PrimaryColour=&H00FFFFFF,OutlineColour=&H70000000,"
         "BorderStyle=3,Outline=6,Shadow=0,MarginV=22,Alignment=2")
run(["ffmpeg", "-y", "-loglevel", "error", "-i", "video.mp4", "-i", str(OUT / "narration.wav"),
     "-vf", f"subtitles=subs.srt:force_style='{style}'", "-c:v", "libx264", "-preset", "medium", "-crf", "19",
     "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-af", "loudnorm=I=-16:TP=-1.5",
     "-shortest", "-movflags", "+faststart", str(OUT / "TraceHold_demo.mp4")])
print(f"done: {total / 60:.1f} min, {len(cues)} subtitle cues -> {OUT}")
