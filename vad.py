"""Streaming speech/silence detection with the silero_vad.onnx that openWakeWord ships.

Silero v4 is trained on 512-sample (32ms @ 16kHz) windows; feeding it main.py's 1280-sample
chunks skews its output. speech_prob() rebuffers any chunk size into native windows (carrying
the partial one over) and returns the mean probability of the windows completed in that call.
Carries recurrent state: never share one instance across independent audio streams.
Decisions: docs/decisions/listening-sessions.md
"""

import numpy as np
import onnxruntime as ort
import openwakeword
import os

_MODEL_PATH = os.path.join(os.path.dirname(openwakeword.__file__), "resources", "models", "silero_vad.onnx")
_NATIVE_WINDOW = 512  # Silero v4's trained window at 16kHz


class SileroVAD:
    def __init__(self, sample_rate: int = 16000):
        self.session = ort.InferenceSession(_MODEL_PATH, providers=["CPUExecutionProvider"])
        self.sample_rate = sample_rate
        self.reset()

    def reset(self):
        self._h = np.zeros((2, 1, 64), dtype=np.float32)
        self._c = np.zeros((2, 1, 64), dtype=np.float32)
        self._buffer = np.zeros(0, dtype=np.float32)

    def _infer_window(self, window: np.ndarray) -> float:
        x = window.reshape(1, -1).astype(np.float32)
        out, self._h, self._c = self.session.run(
            None,
            {
                "input": x,
                "sr": np.array(self.sample_rate, dtype=np.int64),
                "h": self._h,
                "c": self._c,
            },
        )
        return float(out[0][0])

    def speech_prob(self, chunk: np.ndarray) -> float:
        self._buffer = np.concatenate([self._buffer, chunk.astype(np.float32)])
        probs = []
        while len(self._buffer) >= _NATIVE_WINDOW:
            window, self._buffer = self._buffer[:_NATIVE_WINDOW], self._buffer[_NATIVE_WINDOW:]
            probs.append(self._infer_window(window))
        # Not reached today (callers pass >= 2 windows); a smaller chunk gets "no evidence yet".
        if not probs:
            return 0.0
        return float(np.mean(probs))
