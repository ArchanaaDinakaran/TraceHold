# Demo video

The narrated demo (`TraceHold_demo.mp4`, about 7 minutes, 1920x1080, burned-in subtitles plus an `.srt`)
is built from the live app, so it can be rebuilt after any change to the UI or the narration.

1. `script.json`: the narration, one sentence per line, grouped by scene.
2. Voice: each sentence is spoken by the offline Windows voice "Microsoft Ravi" (en-IN), one WAV per
   sentence, so subtitle timings come from the real audio length (see `tts` step in the build log).
3. `prep_case.py <repo> <home>`: a fresh app home holding the Goa case (round-1 statements, 40 complaints).
4. Start the app (`TRACEHOLD_HOME=<home> streamlit run app.py --server.port 8599 --client.toolbarMode minimal`)
   and the API in demo mode on port 8600.
5. `record.py <work dir> <repo>`: Playwright drives Microsoft Edge through every scene, timed to the
   narration, and records it. Loading waits fall between scenes.
6. `assemble.py <work dir> <out dir>`: cuts the scenes (waits removed), places the narration on one
   timeline, writes balanced two-line subtitles, and renders the MP4 with ffmpeg.

Everything runs offline; no narration text or screen content is sent to any service.
