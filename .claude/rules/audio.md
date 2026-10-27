---
paths:
  - "main.py"
  - "transcript_gates.py"
  - "tts.py"
  - "loopback.py"
  - "echo_canceller.py"
  - "output_monitor.py"
  - "vad.py"
  - "earcons.py"
  - "audio_endpoint.py"
---
# Audio and listener rules

Read the matching `docs/decisions/` file (audio-reliability, system-output-aec, push-to-talk, listening-sessions) before changing behaviour.

- **Never let an exception escape a `sounddevice` callback.** PortAudio then returns `paAbort` and the stream is dead for the life of the process. Wrap the whole callback body in try/except that logs and returns. Guarded by `tests/test_audio_callbacks.py`.
- **Open audio streams once at startup and keep them open.** A freshly opened Windows audio device glitches its first chunks.
- **A running stream is not a working one.** `INPUT_WATCHDOG_SECONDS` catches stopped callbacks; `INPUT_SILENCE_SECONDS` catches constant digital silence. Never infer "audio is arriving" from "callbacks are arriving". Input health is judged on the raw signal, before echo cancellation.
- **Every touch of main's shared `stream` holds `_stream_lock`** (written from the listener and control threads). Never use `_processing_lock` for it: an LLM call can hold that 30s.
- **Containment starts at the mode-dispatch `try:`.** Anything between `audio_q.get()` and that `try:` needs its own try/except or it can silently kill the listener thread while `jarvis status` reports healthy.
- **Fail closed on system output.** The output gate holds wake detection and dispatch while output plays and `echo_canceller.coverage()` isn't `covering`; any doubt keeps it closed. Keep the loopback queue shallow (16 frames of slack made AEC3 useless). A session frame at or below `INPUT_SILENCE_FLOOR` is never speech; reset acoustic models on every playback stop. Push-to-talk stays raw and exempt.
- **Don't add closures to `main()`.** New logic goes in module-level functions or other modules.
