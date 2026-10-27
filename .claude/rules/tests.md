---
paths:
  - "tests/**"
  - "conftest.py"
---
# Test rules

- Tests run with no audio device, window manager, COM or network: fake those layers and never touch `logs/` (use `tmp_path`). In `main()`-driven fixtures also fake `morning_briefing` (real win32/COM) and the output-monitor/echo-canceller `start`/`stop`.
- Two files load real local models: `tests/test_intent_matcher.py` (the BGE model in `models/bge-small-en-v1.5-onnx-q/`; reuse its module-scoped `matcher` fixture, a fresh `IntentMatcher()` costs ~7s) and `tests/test_vad.py` (the Silero ONNX in openwakeword's `resources/models/` folder).
- State-machine tests use the `live` fixture in `tests/test_state_machine.py`, which captures `main()`'s locals from a frame. Renaming those locals breaks the fixture loudly. A `main.<name>` patch only affects code that reads `main.<name>` (moved helpers live in `transcript_gates.py` / `status_format.py`).
- Some tests scan source text: `test_phrases.py` (literal `phrases.pick("key")` call sites in actions/main/tts/timers), `test_hud.py` (literal `hud.line(..., "kind")`), `test_state_machine.py` (`inspect.getsource(main.main)`). Keep those call sites literal and greppable.
- Comments: one or two lines saying what regression is guarded; the test name carries the story and incident history goes in `docs/decisions/<area>.md`.
- Run the full suite before finishing: `.venv/Scripts/python.exe -m pytest`.
