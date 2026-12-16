"""Narration with Kokoro (open-weight neural TTS, runs offline): one WAV per line, plus durations.json.
    python tts_kokoro.py <work dir> <kokoro model dir>
Subtitles show script.json as written; SAY only changes how terms are spoken."""
import json, re, sys
import numpy as np, soundfile as sf
from kokoro_onnx import Kokoro

V, M = sys.argv[1], sys.argv[2]
VOICE, SPEED = "af_heart", 1.04
SAY = {"UPI": "U P I", "RRN": "R R N", "UTR": "U T R", "IFSC": "I F S C", "SHA-256": "shah two fifty-six",
       "Candolim": "Kando leem", "Sakshya": "Saakshya"}
k = Kokoro(f"{M}/kokoro-v1.0.onnx", f"{M}/voices-v1.0.bin")
script = json.load(open(f"{V}/script.json", encoding="utf-8"))
dur = {}
for seg in script:
    dur[seg["id"]] = []
    for i, text in enumerate(seg["lines"]):
        say = text
        for a, b in SAY.items():
            say = re.sub(rf"(?<![\w-]){re.escape(a)}(?![\w-])", b, say)
        audio, sr = k.create(say, voice=VOICE, speed=SPEED, lang="en-us")
        loud = np.flatnonzero(np.abs(audio) > 0.01)               # trim silence the model adds at the ends
        audio = audio[max(0, loud[0] - int(0.03 * sr)): loud[-1] + int(0.08 * sr)]
        sf.write(f"{V}/tts/{seg['id']}_{i}.wav", audio, sr, subtype="PCM_16")
        dur[seg["id"]].append(round(len(audio) / sr, 3))
        print(seg["id"], i, dur[seg["id"]][-1], flush=True)
json.dump(dur, open(f"{V}/durations.json", "w"), indent=1)
print("total", round(sum(map(sum, dur.values())) / 60, 2), "min")
