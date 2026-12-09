# -*- coding: utf-8 -*-
"""LuxTTS-ONNX 语音克隆接口包（纯 ONNX Runtime，GPU 走 DirectML）。

对外只暴露 luxtts_voice 里的核心接口，方便 `from luxtts_voice_api import LuxTTSONNX` 使用。
"""

from .luxtts_voice import (  # noqa: F401
    HOP_LENGTH,
    MAX_SINGLE_FRAMES,
    SAMPLE_RATE,
    LuxTTSONNX,
    load_audio,
    resample_audio,
    save_audio,
)

__all__ = [
    "LuxTTSONNX",
    "SAMPLE_RATE",
    "HOP_LENGTH",
    "MAX_SINGLE_FRAMES",
    "load_audio",
    "save_audio",
    "resample_audio",
]
