# Demo video

The narrated demo (`TraceHold_demo.mp4`, about 8 minutes, 1920x1080 at 50 fps, burned-in subtitles plus an `.srt`)
is built from the live app, so it can be rebuilt after any change to the UI or the narration.

1. `script.json`: the narration, one sentence per line, grouped by scene.
2. Voice: each sentence is spoken by the offline Windows voice "Microsoft Heera" (en-IN, female), one WAV per
   sentence. Subtitle timings and on-screen actions both come from the real audio length (`durations.json`).
3. `prep_case.py <repo> <home>`: a fresh app home holding the Goa case (round-1 statements, 40 complaints).
4. Start the app (`TRACEHOLD_HOME=<home> streamlit run app.py --server.port 8599 --client.toolbarMode minimal`)
   and the API in demo mode on port 8600.
5. `record.py <work dir> <repo>`: Playwright drives Microsoft Edge through every scene, timed line by line to
   the narration. Inside the page it draws spotlight highlights with callout labels, an animated architecture
   diagram, and animated title and results cards. It writes `raw.webm`, `marks.json` (scene times) and
   `focus.json` (what was highlighted, where and when).
   `rec_api.py <work dir> <repo>` re-records only the API scene into its own file if needed.
6. `assemble.py <work dir> <out dir> [--only scene,scene]`: cuts each scene, zooms smoothly into every
   highlighted area (smootherstep easing, never during a transition), joins scenes with dissolves and slides,
   adds sliding chapter titles and balanced two-line subtitles, lays the narration on one timeline and renders
   the MP4 with ffmpeg. The recording is a steady 25 fps and the output is 50 fps, so every source frame is shown
   exactly twice while zooms and transitions move on every frame.

Everything runs offline; no narration text or screen content is sent to any service.
