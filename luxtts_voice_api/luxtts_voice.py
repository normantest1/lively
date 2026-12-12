# -*- coding: utf-8 -*-
"""
luxtts_voice —— LuxTTS-ONNX 语音克隆 Python 接口（纯 ONNX Runtime，AMD/NVIDIA/Intel GPU）
========================================================================================

用法概览（不需要命令行参数，直接 import 调用）：

    from luxtts_voice import LuxTTSONNX

    tts = LuxTTSONNX()                    # 默认加载 ./models，用 DirectML GPU

    # 1) 编码参考音色：参考音频 + 这段音频对应的文字（必须由用户提供）
    voice = tts.encode_voice("refs/ref_zh.wav",
                             text="大家好，我是人工智能语音助手。今天天气很好，我们一起去公园散步吧。")

    # 2) 用这个音色合成任意文字
    wav = tts.synthesize("你好，这是用 Python 接口调用的语音克隆。", voice)
    tts.synthesize_to_file("你好，这是用 Python 接口调用的语音克隆。", voice, "output/test.wav")

说明：
  * 不做任何 ASR（Whisper 已移除），参考音频的文字由你传入 —— 启动更快、依赖更少、发音更准。
  * 默认 device="dml"（DirectML），AMD RX 9070 XT 等显卡走 GPU；找不到 GPU 会直接报错，不会偷偷退回 CPU。
  * 输出 24kHz 单声道 float32，可用 out_sr=48000 上采样。
  * 支持的文本：中文（jieba + pypinyin 拼音音素）、英文（espeak-ng IPA）、中英混排。

模型文件（放在 models/ 下）：
    text_encoder.onnx     文本编码 + 时长预测
    fm_decoder.onnx       4 步蒸馏 Flow-Matching 解码器
    tokens.txt            音素表
    vocos.onnx            声码器（输出频谱系数，ISTFT 在本文件里用 numpy 完成）
    config.json           模型结构参数（仅备查，运行时可不读）

上游：YatharathS/LuxTTS（Apache-2.0）+ k2-fsa/ZipVoice（Apache-2.0）+ Vocos（MIT）。
"""

from __future__ import annotations

import re
import time
import warnings
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import onnxruntime as ort
import soundfile as sf

warnings.filterwarnings("ignore", category=SyntaxWarning)     # jieba 旧正则告警
warnings.filterwarnings("ignore", category=UserWarning, module="jieba")

__all__ = [
    "LuxTTSONNX", "SAMPLE_RATE", "MAX_SINGLE_FRAMES",
    "load_audio", "save_audio", "resample_audio",
]

# ============================================================================
# 常量
# ============================================================================
SAMPLE_RATE = 24000        # 声学特征 / 声码器采样率
N_FFT = 1024
HOP_LENGTH = 256
N_MELS = 100
FEAT_SCALE = 0.1           # log-mel 乘 0.1 后才喂给 flow 模型
VOCOS_MAG_CLIP = 100.0     # vocos ISTFTHead 里 exp(log_mag) 的上限

# DirectML 单次合成的安全帧数（1 帧 ≈ 10.7ms）。实测 RX 9070 XT 上 3435 帧(36.6s)可以、
# 3543 帧(37.8s)会触发 DML MatMul 报错，这里取 2900 帧(≈31s)留余量，超过自动分段。
MAX_SINGLE_FRAMES = 2900

_UNSET = object()


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ============================================================================
# 音频读写 / 重采样
# ============================================================================
def resample_audio(wav: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    """任意采样率重采样（优先 soxr，高质量）。"""
    wav = np.asarray(wav, dtype=np.float32)
    if sr_in == sr_out:
        return wav
    try:
        import soxr
        return np.asarray(soxr.resample(wav, sr_in, sr_out, quality="HQ"), dtype=np.float32)
    except ImportError:      # 没装 soxr 时退回线性插值
        n_out = int(round(len(wav) * sr_out / sr_in))
        x_old = np.linspace(0.0, 1.0, len(wav), endpoint=False)
        x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
        return np.interp(x_new, x_old, wav).astype(np.float32)


def load_audio(path: Union[str, Path], sr: int = SAMPLE_RATE) -> np.ndarray:
    """读入音频（wav/mp3/flac...），转单声道 float32 并重采样到 sr。"""
    wav, sr_in = sf.read(str(path), dtype="float32", always_2d=True)
    if wav.size == 0:
        raise ValueError(f"音频文件为空: {path}")
    wav = wav.mean(axis=1)
    return np.ascontiguousarray(resample_audio(wav, sr_in, sr), dtype=np.float32)


def save_audio(path: Union[str, Path], wav: np.ndarray, sr: int = SAMPLE_RATE) -> None:
    """保存单声道 wav，自动创建目录。"""
    p = Path(path)
    if p.parent and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(p), np.asarray(wav, dtype=np.float32), int(sr))


def _rms_norm(wav: np.ndarray, target_rms: float) -> Tuple[np.ndarray, float]:
    """与上游一致：只把音量往上抬（不衰减），返回 (处理后的音频, 原始 rms)。"""
    orig = float(np.sqrt(np.mean(np.square(wav)) + 1e-12))
    if orig < target_rms:
        wav = wav * (target_rms / max(orig, 1e-8))
    return wav, orig


# ============================================================================
# log-mel 特征（等价 torchaudio MelSpectrogram(power=1, htk, norm=None)）
# ============================================================================
def _hz_to_mel_htk(f: np.ndarray) -> np.ndarray:
    return 2595.0 * np.log10(1.0 + np.asarray(f, dtype=np.float64) / 700.0)


def _mel_to_hz_htk(m: np.ndarray) -> np.ndarray:
    return 700.0 * (10.0 ** (np.asarray(m, dtype=np.float64) / 2595.0) - 1.0)


def _melscale_fbanks(n_freqs: int = N_FFT // 2 + 1, f_min: float = 0.0,
                     f_max: float = SAMPLE_RATE / 2.0, n_mels: int = N_MELS,
                     sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    all_freqs = np.linspace(0.0, sample_rate / 2.0, n_freqs)
    m_pts = np.linspace(_hz_to_mel_htk(f_min), _hz_to_mel_htk(f_max), n_mels + 2)
    f_pts = _mel_to_hz_htk(m_pts)
    f_diff = f_pts[1:] - f_pts[:-1]
    slopes = f_pts[None, :] - all_freqs[:, None]
    down = -slopes[:, :-2] / f_diff[:-1][None, :]
    up = slopes[:, 2:] / f_diff[1:][None, :]
    fb = np.clip(np.minimum(down, up), 0.0, None)
    return fb.T.astype(np.float32)          # (n_mels, n_freqs)


_MEL_FB: Optional[np.ndarray] = None
_HANN_WINDOW: Optional[np.ndarray] = None


def _mel_fb() -> np.ndarray:
    global _MEL_FB
    if _MEL_FB is None:
        _MEL_FB = _melscale_fbanks()
    return _MEL_FB


def _hann(n: int = N_FFT) -> np.ndarray:
    global _HANN_WINDOW
    if _HANN_WINDOW is None:
        _HANN_WINDOW = 0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(n) / n)
    return _HANN_WINDOW


def log_mel_spectrogram(wav: np.ndarray, center: bool = True) -> np.ndarray:
    """24kHz 单声道音频 -> (帧数, 100) 的 log-mel（未乘 0.1）。"""
    x = np.asarray(wav, dtype=np.float32).reshape(-1)
    if center:
        pad = N_FFT // 2
        x = np.pad(x, (pad, pad), mode="reflect")
    if len(x) < N_FFT:
        raise ValueError("音频太短（至少需要约 0.05 秒）")
    n_frames = 1 + (len(x) - N_FFT) // HOP_LENGTH
    idx = np.arange(N_FFT)[None, :] + HOP_LENGTH * np.arange(n_frames)[:, None]
    frames = x[idx] * _hann()
    spec = np.abs(np.fft.rfft(frames, n=N_FFT, axis=1)).T        # (513, 帧数)
    mel = _mel_fb() @ spec
    logmel = np.log(np.clip(mel, 1e-7, None))
    return np.ascontiguousarray(logmel.T, dtype=np.float32)       # (帧数, 100)


# ============================================================================
# Vocos ISTFT（padding="same"，与 gemelo-ai/Vocos 的 ISTFT 一致）
# ============================================================================
def _vocos_istft(spec_logits: np.ndarray, n_fft: int = N_FFT,
                 hop: int = HOP_LENGTH) -> np.ndarray:
    """(B, T, n_fft+2) 频谱系数 -> (B, T*hop) 波形。"""
    logits = np.asarray(spec_logits, dtype=np.float32)
    B, T, H = logits.shape
    half = n_fft // 2 + 1
    if H != n_fft + 2:
        raise ValueError(f"vocos 输出最后一维应为 {n_fft + 2}，实际 {H}")
    mag = np.exp(np.clip(logits[..., :half], -30.0, 30.0))
    mag = np.clip(mag, None, VOCOS_MAG_CLIP)
    phase = logits[..., half:]
    spec = (mag * (np.cos(phase) + 1j * np.sin(phase))).transpose(0, 2, 1)

    frames = np.fft.irfft(spec, n=n_fft, axis=1)                  # (B, n_fft, T)
    win = _hann(n_fft)
    frames = frames * win[None, :, None]

    pad = (n_fft - hop) // 2
    out_len = (T - 1) * hop + n_fft
    y = np.zeros((B, out_len), dtype=np.float64)
    env = np.zeros(out_len, dtype=np.float64)
    w2 = win.astype(np.float64) ** 2
    for t in range(T):
        s = t * hop
        y[:, s:s + n_fft] += frames[:, :, t]
        env[s:s + n_fft] += w2
    y = y[:, pad:out_len - pad] / np.maximum(env[pad:out_len - pad], 1e-11)
    return y.astype(np.float32)


def _crossover_merge(audio_48k: np.ndarray, audio_24k: np.ndarray,
                     crossover_freq: float = 12000.0,
                     sr_48k: int = 48000, sr_24k: int = 24000) -> np.ndarray:
    """可选：LuxTTS 官方 48kHz 双路声码器的高低频交叉滤波合并。"""
    up = resample_audio(audio_24k, sr_24k, sr_48k)
    n = min(len(audio_48k), len(up))
    a48 = np.asarray(audio_48k[:n], dtype=np.float64)
    a24 = np.asarray(up[:n], dtype=np.float64)
    freqs = np.fft.rfftfreq(n, d=1.0 / sr_48k)
    ratio = np.clip(freqs / crossover_freq, 0.0, 1e6)
    butter_sq = 1.0 / (1.0 + ratio ** 8)
    spec = np.fft.rfft(a24) * np.sqrt(butter_sq) + np.fft.rfft(a48) * np.sqrt(1.0 - butter_sq)
    return np.fft.irfft(spec, n=n).astype(np.float32)


# ============================================================================
# 文本归一化 + 音素化（Emilia tokenizer：中文拼音 / 英文 IPA）
# ============================================================================
class _ChineseNormalizer:
    def __init__(self):
        try:
            import cn2an
            self._cn2an = cn2an
        except ImportError:
            self._cn2an = None

    def normalize(self, text: str) -> str:
        if self._cn2an is None:
            return text
        try:
            return self._cn2an.transform(text, "an2cn")
        except Exception:
            return text


class _EnglishNormalizer:
    _ABBREV = [
        ("mrs", "misess"), ("ms", "miss"), ("mr", "mister"), ("dr", "doctor"),
        ("st", "saint"), ("co", "company"), ("jr", "junior"), ("maj", "major"),
        ("gen", "general"), ("drs", "doctors"), ("rev", "reverend"),
        ("lt", "lieutenant"), ("hon", "honorable"), ("sgt", "sergeant"),
        ("capt", "captain"), ("esq", "esquire"), ("ltd", "limited"),
        ("col", "colonel"), ("ft", "fort"), ("etc", "et cetera"),
        ("btw", "by the way"),
    ]

    def __init__(self):
        try:
            import inflect
            self._inflect = inflect.engine()
        except ImportError:
            self._inflect = None
        self._abbrev = [(re.compile(r"\b%s\b" % a, re.IGNORECASE), b) for a, b in self._ABBREV]
        self._comma_number_re = re.compile(r"([0-9][0-9\,]+[0-9])")
        self._decimal_number_re = re.compile(r"([0-9]+\.[0-9]+)")
        self._percent_number_re = re.compile(r"([0-9\.\,]*[0-9]+%)")
        self._pounds_re = re.compile(r"£([0-9\,]*[0-9]+)")
        self._fraction_re = re.compile(r"([0-9]+)/([0-9]+)")
        self._ordinal_re = re.compile(r"[0-9]+(st|nd|rd|th)")
        self._number_re = re.compile(r"[0-9]+")

    def normalize(self, text: str) -> str:
        for rx, rep in self._abbrev:
            text = re.sub(rx, rep, text)
        if self._inflect is None:
            return text
        try:
            text = re.sub(self._comma_number_re, lambda m: m.group(1).replace(",", ""), text)
            text = re.sub(self._pounds_re, r"\1 pounds", text)
            text = re.sub(self._fraction_re, self._fraction_to_words, text)
            text = re.sub(self._decimal_number_re, lambda m: m.group(1).replace(".", " point "), text)
            text = re.sub(self._percent_number_re, lambda m: m.group(1).replace("%", " percent "), text)
            text = re.sub(self._ordinal_re,
                          lambda m: " " + self._inflect.number_to_words(m.group(0)) + " ", text)
            text = re.sub(self._number_re, self._expand_number, text)
        except Exception:
            pass
        return text

    def _fraction_to_words(self, m):
        num, den = int(m.group(1)), int(m.group(2))
        if num == 1 and den == 2:
            return " one half "
        if num == 1 and den == 4:
            return " one quarter "
        if den == 2:
            return " " + self._inflect.number_to_words(num) + " halves "
        if den == 4:
            return " " + self._inflect.number_to_words(num) + " quarters "
        return (" " + self._inflect.number_to_words(num) + " "
                + self._inflect.ordinal(self._inflect.number_to_words(den)) + " ")

    def _expand_number(self, m):
        return " " + self._inflect.number_to_words(int(m.group(0)), andword="") + " "


def _phonemize_espeak(text: str, lang: str = "en-us") -> List[str]:
    """piper_phonemize（内置 espeak-ng）英文 IPA 音素化。"""
    try:
        from piper_phonemize import phonemize_espeak
    except Exception as exc:      # pragma: no cover
        raise RuntimeError(
            "英文合成需要 piper_phonemize（espeak-ng），请安装：\n"
            "  pip install piper_phonemize -f https://k2-fsa.github.io/icefall/piper_phonemize.html\n"
            f"原始错误: {exc}"
        )
    try:
        sents = phonemize_espeak(text, lang)
    except Exception:
        return []
    out: List[str] = []
    for s in sents:
        out.extend(list(s))
    return out


class EmiliaTokenizer:
    """ZipVoice/LuxTTS 的 "Emilia" 音素 tokenizer（中文拼音 + 英文 IPA）。"""

    def __init__(self, token_file: Union[str, Path]):
        self.token2id: Dict[str, int] = {}
        with open(str(token_file), "r", encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if not line:
                    continue
                parts = line.split("\t")
                if len(parts) < 2:
                    continue
                self.token2id[parts[0]] = int(parts[1])
        self.pad_id = self.token2id["_"]
        self.vocab_size = len(self.token2id)
        self.zh_norm = _ChineseNormalizer()
        self.en_norm = _EnglishNormalizer()

    # ---------- 中文 ----------
    def _separate_pinyin(self, text: str) -> List[str]:
        from pypinyin.contrib.tone_convert import to_finals_tone3, to_initials
        out: List[str] = []
        initial = to_initials(text, strict=False)
        final = to_finals_tone3(text, strict=False, neutral_tone_with_five=True)
        if initial:
            out.append(initial + "0")
        if final:
            out.append(final)
        return out

    def _tokenize_zh(self, text: str) -> List[str]:
        import jieba
        from pypinyin import Style, lazy_pinyin
        jieba.setLogLevel(40)     # ERROR，避免打印分词日志
        segs = list(jieba.cut(self.zh_norm.normalize(text)))
        full = lazy_pinyin(segs, style=Style.TONE3, tone_sandhi=True, neutral_tone_with_five=True)
        phones: List[str] = []
        for x in full:
            if len(x) < 2 or not (x[0:-1].isalpha() and x[-1] in "12345"):
                phones.append(x)
                continue
            phones.extend(self._separate_pinyin(x))
        return phones

    # ---------- 英文 ----------
    def _tokenize_en(self, text: str) -> List[str]:
        chars = _phonemize_espeak(self.en_norm.normalize(text), "en-us")
        phones: List[str] = []
        i = 0
        while i < len(chars):            # 按音素表做最长匹配
            for L in (3, 2, 1):
                cand = "".join(chars[i:i + L])
                if cand in self.token2id:
                    phones.append(cand)
                    i += L
                    break
            else:
                i += 1
        return phones

    # ---------- 语言切分 ----------
    @staticmethod
    def _is_chinese(ch: str) -> bool:
        return "\u4e00" <= ch <= "\u9fa5"

    @staticmethod
    def _is_alpha(ch: str) -> bool:
        return ("a" <= ch <= "z") or ("A" <= ch <= "Z")

    def _split_segments(self, text: str) -> List[Tuple[str, str]]:
        text = (text.replace("，", ",").replace("。", ".").replace("！", "!")
                    .replace("？", "?").replace("；", ";").replace("：", ":")
                    .replace("、", ",").replace("…", ".")
                    .replace("‘", "'").replace("’", "'")
                    .replace("“", '"').replace("”", '"')
                    .replace("···", ".").replace("...", "."))
        segments: List[Tuple[str, str]] = []
        cur, cur_type = "", ""
        for ch in text:
            if self._is_chinese(ch):
                t = "zh"
            elif self._is_alpha(ch):
                t = "en"
            else:
                t = "other"
            if cur and cur_type != "other" and t != "other" and t != cur_type:
                segments.append((cur, cur_type))
                cur = ""
            cur += ch
            cur_type = t if t != "other" else cur_type
        if cur:
            segments.append((cur, cur_type or "other"))
        return segments

    def texts_to_tokens(self, text: str) -> List[str]:
        phones: List[str] = []
        for seg, lang in self._split_segments(text):
            if lang == "zh":
                phones.extend(self._tokenize_zh(seg))
            elif lang == "en":
                phones.extend(self._tokenize_en(seg))
            else:
                phones.extend(ch for ch in seg if ch in self.token2id)
        return phones

    def texts_to_token_ids(self, text: str) -> List[int]:
        ids: List[int] = []
        for t in self.texts_to_tokens(text):
            if t in self.token2id:
                ids.append(self.token2id[t])
        if not ids:
            raise ValueError(f"文本无法转成音素（可能全是符号/不支持的语言）: {text!r}")
        return ids


# ============================================================================
# 长文本切分工具
# ============================================================================
def _split_text_by_punct(text: str, max_chars: int) -> List[str]:
    parts = re.split(r"(?<=[。！？!?；;，,\.\n])", text)
    chunks: List[str] = []
    cur = ""
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if len(cur) + len(p) > max_chars and cur:
            chunks.append(cur)
            cur = p
        else:
            cur += p
    if cur:
        chunks.append(cur)
    return chunks or [text]


def _piece_active_rms(wav: np.ndarray, sr: int, frame_ms: float = 20.0) -> float:
    """计算分段语音的活跃帧 RMS（丢弃静音帧），用于长文本拼接前的片段电平对齐。"""
    if len(wav) == 0:
        return 0.0
    frame = max(1, int(sr * frame_ms / 1000.0))
    n = len(wav) // frame
    if n <= 0:
        return float(np.sqrt(np.mean(np.square(wav))))
    frms = np.sqrt(np.mean(np.square(wav[:n * frame].reshape(n, frame)), axis=1))
    nz = frms[frms > 1e-5]
    if len(nz) == 0:
        return 0.0
    thr = max(1e-4, 0.04 * float(np.percentile(nz, 95)))
    voiced = frms[frms >= thr]
    return float(np.sqrt(np.mean(np.square(voiced)))) if len(voiced) else 0.0


def _cross_fade_concat(pieces: Sequence[np.ndarray], sr: int, fade: float = 0.05) -> np.ndarray:
    if not pieces:
        return np.zeros(0, dtype=np.float32)
    arrays = [np.asarray(p, dtype=np.float32).copy() for p in pieces]
    if len(arrays) > 1:
        rms_list = [_piece_active_rms(p, sr) for p in arrays]
        valid = [r for r in rms_list if r > 1e-5]
        if valid:
            target = float(np.median(valid))
            for idx, (arr, r) in enumerate(zip(arrays, rms_list)):
                if r > 1e-5:
                    gain = float(np.clip(target / r, 0.35, 3.0))
                    scaled = arr * gain
                    peak = float(np.max(np.abs(scaled))) if len(scaled) else 0.0
                    if peak > 0.98:
                        scaled = scaled * (0.98 / peak)
                    arrays[idx] = scaled.astype(np.float32)
    n_fade = max(1, int(fade * sr))
    out = arrays[0]
    for nxt in arrays[1:]:
        k = min(n_fade, len(out), len(nxt))
        if k <= 1:
            out = np.concatenate([out, nxt])
            continue
        out[-k:] = out[-k:] * np.linspace(1.0, 0.0, k, dtype=np.float32) \
            + nxt[:k] * np.linspace(0.0, 1.0, k, dtype=np.float32)
        out = np.concatenate([out, nxt[k:]])
    return out


# ============================================================================
# ONNX Runtime
# ============================================================================
def _available_providers() -> List[str]:
    return list(ort.get_available_providers())


def _make_session(path: str, providers: list, threads: int = 0) -> ort.InferenceSession:
    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    so.log_severity_level = 3
    if threads and threads > 0:
        so.intra_op_num_threads = int(threads)
        so.inter_op_num_threads = 1
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    return ort.InferenceSession(str(path), so, providers=providers)


def _dml_providers(device_id: int) -> list:
    return [("DmlExecutionProvider", {"device_id": int(device_id)}), "CPUExecutionProvider"]


def _pick_dml_device(text_encoder_path: str, threads: int = 0, verbose: bool = True) -> int:
    """自动挑选最快的 DirectML 显卡（多显卡时独显不一定是 device_id=0）。"""
    tokens = np.arange(3, 33, dtype=np.int64)[None, :]
    prompt_tokens = np.arange(3, 23, dtype=np.int64)[None, :]
    feed = {"tokens": tokens, "prompt_tokens": prompt_tokens,
            "prompt_features_len": np.array(200, np.int64),
            "speed": np.array(1.0, np.float32)}
    best_id, best_t = 0, float("inf")
    for dev in range(2):
        try:
            sess = _make_session(text_encoder_path, _dml_providers(dev), threads)
            if "DmlExecutionProvider" not in sess.get_providers():
                continue
            sess.run(None, feed)
            t0 = time.time()
            for _ in range(3):
                sess.run(None, feed)
            dt = (time.time() - t0) / 3.0
        except Exception:
            continue
        if verbose:
            _log(f"  DirectML device_id={dev}: 文本编码 {dt * 1000:.1f} ms")
        if dt < best_t:
            best_id, best_t = dev, dt
    return best_id


# ============================================================================
# 主类
# ============================================================================
class LuxTTSONNX:
    """LuxTTS 语音克隆（ONNX Runtime，GPU 走 DirectML）。

    Parameters
    ----------
    model_dir : str | Path | None
        模型目录（含 text_encoder.onnx / fm_decoder.onnx / tokens.txt / vocos.onnx）。
        默认 <本文件所在目录>/models。
    device : {"dml", "cpu", "auto", "cuda"}
        "dml"=DirectML GPU（默认）；"cpu"=CPU；"auto"=有 GPU 用 GPU。
    dml_device : int | "auto"
        DirectML 显卡序号，默认自动测速选最快。
    threads : int
        CPU 推理线程数（device="cpu" 时有用），0=自动。
    verbose : bool
        是否打印日志。
    """

    def __init__(
        self,
        model_dir: Union[str, Path, None] = None,
        device: str = "dml",
        dml_device: Union[int, str] = "auto",
        threads: int = 0,
        verbose: bool = True,
    ):
        self.verbose = bool(verbose)
        self.model_dir = Path(model_dir) if model_dir is not None else Path(__file__).resolve().parent / "models"
        if not self.model_dir.is_dir():
            raise FileNotFoundError(f"模型目录不存在: {self.model_dir}")

        self.text_encoder_path = self.model_dir / "text_encoder.onnx"
        self.fm_decoder_path = self.model_dir / "fm_decoder.onnx"
        self.tokens_path = self.model_dir / "tokens.txt"
        self.vocos_path = self._find_vocos()
        for p in (self.text_encoder_path, self.fm_decoder_path, self.tokens_path, self.vocos_path):
            if not Path(p).is_file():
                raise FileNotFoundError(f"缺少模型文件: {p}")

        # ---------------- 设备 / EP ----------------
        avail = _available_providers()
        self.device = device
        if device == "auto":
            self.device = "dml" if "DmlExecutionProvider" in avail else "cpu"
        if self.device == "dml":
            if "DmlExecutionProvider" not in avail:
                raise RuntimeError(
                    "当前 onnxruntime 没有 DirectML（GPU）支持。请安装 GPU 版：\n"
                    "    pip install onnxruntime-directml\n"
                    "（若同时装了 onnxruntime，请先卸载 onnxruntime，两个包会互相覆盖）"
                )
            dev_id = _pick_dml_device(str(self.text_encoder_path), threads, self.verbose) \
                if dml_device == "auto" else int(dml_device)
            self.providers = _dml_providers(dev_id)
            self.dml_device_id = dev_id
        elif self.device == "cpu":
            self.providers = ["CPUExecutionProvider"]
            self.dml_device_id = None
        else:      # cuda 等其它 EP
            cand = [p for p in avail if p.lower().startswith(self.device.lower())]
            if not cand:
                raise RuntimeError(f"没有可用的 EP: {device}，可用: {avail}")
            self.providers = [cand[0], "CPUExecutionProvider"]
            self.dml_device_id = None

        # ---------------- 加载模型 ----------------
        t0 = time.time()
        self.text_encoder = _make_session(str(self.text_encoder_path), self.providers, threads)
        self.fm_decoder = _make_session(str(self.fm_decoder_path), self.providers, threads)
        self.vocos = _make_session(str(self.vocos_path), self.providers, threads)
        self.active_providers = self.fm_decoder.get_providers()
        if self.device == "dml" and "DmlExecutionProvider" not in self.active_providers:
            raise RuntimeError(
                "DirectML 会话创建失败（已回退 CPU）。请检查显卡驱动（需支持 DX12）以及是否装的是 "
                "onnxruntime-directml；也可以手动指定 dml_device=0。"
            )
        self.feat_dim = int(self.fm_decoder.get_modelmeta().custom_metadata_map.get("feat_dim", 100))
        self.vocos_num_outputs = len(self.vocos.get_outputs())
        self.out_sr = 48000 if self.vocos_num_outputs >= 2 else SAMPLE_RATE
        self.tokenizer = EmiliaTokenizer(self.tokens_path)
        if self.verbose:
            ep = self.active_providers[0] if self.active_providers else "?"
            _log(f"模型加载完成 {time.time() - t0:.2f}s | EP={self.active_providers} | "
                 f"输出采样率 {self.out_sr} Hz")

    # ------------------------------------------------------------------
    def _find_vocos(self) -> Path:
        candidates = [
            self.model_dir / "vocos.onnx",
            self.model_dir / "onnx" / "vocos_onnx" / "decoder_model.onnx",
            self.model_dir / "vocos" / "decoder_model.onnx",
            self.model_dir / "decoder_model.onnx",
        ]
        for c in candidates:
            if c.is_file():
                return c
        return candidates[0]

    # ------------------------------------------------------------------
    # 参考音色编码（音频 + 该音频对应的文字，由调用方提供）
    # ------------------------------------------------------------------
    def encode_voice(
        self,
        audio: Union[str, Path, np.ndarray],
        text: str,
        duration: float = 0.0,
        target_rms: float = 0.01,
        sr: Optional[int] = None,
    ) -> Dict:
        """把"参考音频 + 它的文字"编码成音色 prompt。

        Parameters
        ----------
        audio : 参考音频路径，或 numpy 波形（配合 sr 指定采样率）
        text : **参考音频对应的文字**（必填；LuxTTS 的音色克隆需要它作为文本条件）
        duration : 参考音频最多用多少秒，0=整段（超过 20 秒自动截前 20 秒）
        target_rms : 参考音频音量归一化目标

        Returns
        -------
        dict : 音色 prompt（可直接传给 synthesize()，也可 save_voice 存盘）
        """
        if not text or not str(text).strip():
            raise ValueError("必须传入参考音频对应的文字 text（本接口不调用 ASR 自动识别）")

        if isinstance(audio, (str, Path)):
            wav = load_audio(audio)
            ref_path = str(audio)
        else:
            wav = np.asarray(audio, dtype=np.float32).reshape(-1)
            if sr and sr != SAMPLE_RATE:
                wav = resample_audio(wav, sr, SAMPLE_RATE)
            ref_path = "<array>"

        total_sec = len(wav) / SAMPLE_RATE
        max_sec = duration if duration and duration > 0 else 20.0
        if total_sec > max_sec:
            wav = wav[: int(max_sec * SAMPLE_RATE)]
            _log(f"参考音频 {total_sec:.1f}s，只使用前 {max_sec:.1f}s（文字须与截断后的音频对应）")
        if len(wav) < int(1.0 * SAMPLE_RATE):
            _log("警告: 参考音频不足 1 秒，克隆效果可能不稳定（建议 3~15 秒）")

        wav_norm, orig_rms = _rms_norm(wav, target_rms)
        prompt_tokens = self.tokenizer.texts_to_token_ids(str(text))
        features = log_mel_spectrogram(wav_norm) * FEAT_SCALE        # (Tp, 100)
        voice = {
            "tokens": prompt_tokens,
            "text": str(text),
            "features": features[None, :, :].astype(np.float32),     # (1, Tp, 100)
            "features_len": int(features.shape[0]),
            "rms": float(orig_rms),
            "src": ref_path,
        }
        if self.verbose:
            _log(f"音色编码完成: {voice['features_len']} 帧 "
                 f"({voice['features_len'] * HOP_LENGTH / SAMPLE_RATE:.2f}s), "
                 f"{len(prompt_tokens)} 个音素, rms={orig_rms:.4f}")
        return voice

    @staticmethod
    def save_voice(voice: Dict, path: Union[str, Path]) -> str:
        """把音色 prompt 存成 .npz，下次 load_voice 直接用（跳过音频编码）。"""
        p = Path(path)
        if p.parent and not p.parent.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
        np.savez(str(p),
                 tokens=np.asarray(voice["tokens"], dtype=np.int64),
                 text=np.asarray(voice["text"]),
                 features=np.asarray(voice["features"], dtype=np.float32),
                 features_len=np.asarray(voice["features_len"], dtype=np.int64),
                 rms=np.asarray(voice["rms"], dtype=np.float32))
        return str(p)

    @staticmethod
    def load_voice(path: Union[str, Path]) -> Dict:
        """读取 save_voice() 存下来的音色。"""
        d = np.load(str(path), allow_pickle=False)
        return {
            "tokens": d["tokens"].astype(np.int64).tolist(),
            "text": str(d["text"]),
            "features": d["features"].astype(np.float32),
            "features_len": int(d["features_len"]),
            "rms": float(d["rms"]),
            "src": str(path),
        }

    # ------------------------------------------------------------------
    # 时长估算（用于长文本分段 / 提前校验）
    # ------------------------------------------------------------------
    def predict_frames(self, text: str, voice: Dict, speed: float = 1.0) -> int:
        """估算一句话会生成多少帧声学特征（1 帧 ≈ 10.7 ms）。"""
        T = len(self.tokenizer.texts_to_token_ids(text))
        Tp = max(len(voice["tokens"]), 1)
        Lp = int(voice["features_len"])
        total = int(np.ceil(Lp * (Tp + T) / Tp / max(float(speed), 1e-6)))
        return max(total - Lp, 1)

    # ------------------------------------------------------------------
    # 合成
    # ------------------------------------------------------------------
    def synthesize(
        self,
        text: str,
        voice: Dict,
        num_steps: int = 4,
        t_shift: float = 0.9,
        guidance_scale: float = 3.0,
        speed: float = 1.0,
        target_rms: float = 0.1,
        seed: Optional[int] = 42,
        out_sr: int = 0,
        verbose: Optional[bool] = None,
    ) -> np.ndarray:
        """合成语音，返回 numpy 波形。

        Parameters
        ----------
        text : 要合成的话
        voice : encode_voice() 或 load_voice() 返回的音色
        num_steps : ODE 采样步数。蒸馏模型 4 步即可；8 步音质略好、慢约 1.9 倍
        t_shift : 时间步偏移，越大音质越好但更容易读错（0.5~0.9）
        guidance_scale : 引导强度，训练配置是 3.0
        speed : 语速，1.0 = 与参考音频一致；>1 更快
        seed : 随机种子，固定后可复现
        out_sr : 输出采样率，0=声码器原生（24kHz）；可传 48000 上采样

        Returns
        -------
        np.ndarray : float32 单声道波形，采样率 = out_sr or self.out_sr
        """
        text = (text or "").strip()
        if not text:
            raise ValueError("要合成的文本为空")

        # 太长的话自动走分段（DirectML 单次长度有限）
        if self.predict_frames(text, voice, speed) > MAX_SINGLE_FRAMES:
            if self.verbose:
                _log("文本较长，超过 DirectML 单次合成上限，自动分段合成 ...")
            wav = self.synthesize_long(text, voice, num_steps=num_steps, t_shift=t_shift,
                                       guidance_scale=guidance_scale, speed=speed,
                                       target_rms=target_rms, seed=seed)
        else:
            wav = self._synthesize_once(text, voice, num_steps=num_steps, t_shift=t_shift,
                                        guidance_scale=guidance_scale, speed=speed,
                                        target_rms=target_rms, seed=seed, verbose=verbose)
        native = self.out_sr
        if out_sr and int(out_sr) != native:
            wav = resample_audio(wav, native, int(out_sr))
        return wav

    def _synthesize_once(self, text: str, voice: Dict, num_steps: int, t_shift: float,
                         guidance_scale: float, speed: float, target_rms: float,
                         seed: Optional[int], verbose: Optional[bool] = None) -> np.ndarray:
        verbose = self.verbose if verbose is None else verbose
        t0 = time.time()

        # 1) 文本条件（含时长预测）
        ids = self.tokenizer.texts_to_token_ids(text)
        text_condition = self.text_encoder.run(
            None,
            {
                "tokens": np.asarray([ids], dtype=np.int64),
                "prompt_tokens": np.asarray([voice["tokens"]], dtype=np.int64),
                "prompt_features_len": np.asarray(voice["features_len"], dtype=np.int64),
                "speed": np.asarray(speed, dtype=np.float32),
            },
        )[0]
        t1 = time.time()

        # 2) ODE 采样（anchor Euler）
        feats = self._sample_features(text_condition, voice, num_steps, t_shift,
                                      guidance_scale, seed)
        t2 = time.time()

        # 3) 声码器 + ISTFT
        wav = self._features_to_audio(feats)
        t3 = time.time()

        # 4) 音量对齐（与上游一致：参考音量偏小时按比例衰减输出）
        prompt_rms = float(voice.get("rms", 1.0))
        if prompt_rms < target_rms:
            wav = wav * (prompt_rms / target_rms)

        if verbose:
            dur = len(wav) / self.out_sr
            total = time.time() - t0
            _log(f"合成完成: {dur:.2f}s 音频 | 文本编码 {t1 - t0:.2f}s, "
                 f"ODE({num_steps}步) {t2 - t1:.2f}s, 声码器 {t3 - t2:.2f}s, "
                 f"总 {total:.2f}s, RTF={total / max(dur, 1e-9):.4f} "
                 f"({dur / max(total, 1e-9):.1f} 倍实时)")
        return wav.astype(np.float32)

    def _sample_features(self, text_condition: np.ndarray, voice: Dict, num_steps: int,
                         t_shift: float, guidance_scale: float,
                         seed: Optional[int]) -> np.ndarray:
        rng = np.random.default_rng(seed)
        batch, num_frames, dim = text_condition.shape
        prompt_len = int(voice["features_len"])
        min_gen = 16

        # 文本很短、参考很长时，预测总帧数可能比参考还短：边缘填充兜底
        if num_frames < prompt_len + min_gen:
            pad = prompt_len + min_gen - num_frames
            text_condition = np.pad(text_condition, ((0, 0), (0, pad), (0, 0)), mode="edge")
            num_frames = text_condition.shape[1]

        x = rng.standard_normal((batch, num_frames, dim)).astype(np.float32)

        pfeat = voice["features"]
        pfeat_t = pfeat.shape[1]
        if pfeat_t <= num_frames:
            speech_condition = np.pad(pfeat, ((0, 0), (0, num_frames - pfeat_t), (0, 0)),
                                      mode="constant").astype(np.float32)
        else:
            speech_condition = pfeat[:, :num_frames, :].astype(np.float32)

        ts = np.linspace(0.0, 1.0, num_steps + 1).astype(np.float32)
        ts = (t_shift * ts / (1.0 + (t_shift - 1.0) * ts)).astype(np.float32)
        guidance = np.asarray(guidance_scale, dtype=np.float32)

        for step in range(num_steps):
            t_cur, t_next = float(ts[step]), float(ts[step + 1])
            v = self.fm_decoder.run(
                None,
                {
                    "t": np.asarray(t_cur, dtype=np.float32),
                    "x": x,
                    "text_condition": text_condition,
                    "speech_condition": speech_condition,
                    "guidance_scale": guidance,
                },
            )[0]
            x1_pred = x + (1.0 - t_cur) * v
            x0_pred = x - t_cur * v
            x = x1_pred if step == num_steps - 1 else \
                (1.0 - t_next) * x0_pred + t_next * x1_pred

        prompt_len = min(prompt_len, x.shape[1] - 1)
        return x[:, prompt_len:, :]

    def _features_to_audio(self, feats: np.ndarray) -> np.ndarray:
        vocos_in = (feats.transpose(0, 2, 1) / FEAT_SCALE).astype(np.float32)
        outs = self.vocos.run(None, {"input_features": vocos_in})
        if len(outs) >= 2:          # 48kHz 双路声码器（可选）
            return np.clip(_crossover_merge(outs[0][0], outs[1][0]), -1.0, 1.0)
        return np.clip(_vocos_istft(outs[0])[0], -1.0, 1.0)

    def synthesize_to_file(
        self,
        text: str,
        voice: Dict,
        out_path: Union[str, Path],
        out_sr: int = 0,
        **kwargs,
    ) -> str:
        """合成并保存 wav，返回文件路径。参数同 synthesize()。"""
        wav = self.synthesize(text, voice, out_sr=out_sr, **kwargs)
        sr = int(out_sr) if out_sr else self.out_sr
        save_audio(out_path, wav, sr)
        if self.verbose:
            _log(f"已保存: {out_path}（{len(wav) / sr:.2f}s, {sr} Hz）")
        return str(out_path)

    # ------------------------------------------------------------------
    # 长文本
    # ------------------------------------------------------------------
    def synthesize_long(
        self,
        text: str,
        voice: Dict,
        max_chars: int = 0,
        cross_fade: float = 0.05,
        out_sr: int = 0,
        **kwargs,
    ) -> np.ndarray:
        """长文本合成：默认自动（单次撑得下就整段，超过上限自动按标点分段再交叉淡化拼接）。

        max_chars > 0 时强制每段不超过该字数。
        """
        text = (text or "").strip()
        speed = float(kwargs.get("speed", 1.0))
        est = self.predict_frames(text, voice, speed)

        if max_chars <= 0:
            if est <= MAX_SINGLE_FRAMES:
                wav = self._generate_with_fallback(text, voice, **kwargs)
                return resample_audio(wav, self.out_sr, int(out_sr)) if out_sr else wav
            chunks = self._split_by_frames(text, voice, speed)
        elif len(text) <= max_chars and est <= MAX_SINGLE_FRAMES:
            wav = self._generate_with_fallback(text, voice, **kwargs)
            return resample_audio(wav, self.out_sr, int(out_sr)) if out_sr else wav
        else:
            chunks = [c for ch in _split_text_by_punct(text, max_chars)
                      for c in self._split_by_frames(ch, voice, speed)]

        if len(chunks) > 1 and self.verbose:
            _log(f"长文本切成 {len(chunks)} 段合成")
        pieces: List[np.ndarray] = []
        for i, chunk in enumerate(chunks):
            if self.verbose:
                _log(f"  [{i + 1}/{len(chunks)}] {chunk[:40]}{'…' if len(chunk) > 40 else ''}")
            pieces.append(self._generate_with_fallback(chunk, voice, **kwargs))
        wav = _cross_fade_concat(pieces, self.out_sr, cross_fade)
        return resample_audio(wav, self.out_sr, int(out_sr)) if out_sr else wav

    def _split_by_frames(self, text: str, voice: Dict, speed: float) -> List[str]:
        if self.predict_frames(text, voice, speed) <= MAX_SINGLE_FRAMES:
            return [text]
        chunks: List[str] = []
        for part in _split_text_by_punct(text, 10 ** 9):
            if self.predict_frames(part, voice, speed) <= MAX_SINGLE_FRAMES:
                chunks.append(part)
            else:
                mid = max(1, len(part) // 2)
                chunks.extend(self._split_by_frames(part[:mid], voice, speed))
                chunks.extend(self._split_by_frames(part[mid:], voice, speed))
        merged: List[str] = []
        for c in chunks:
            if merged and self.predict_frames(merged[-1] + c, voice, speed) <= MAX_SINGLE_FRAMES:
                merged[-1] += c
            else:
                merged.append(c)
        return merged

    def _generate_with_fallback(self, text: str, voice: Dict, depth: int = 0,
                                **kwargs) -> np.ndarray:
        try:
            return self._synthesize_once(text, voice, **kwargs)
        except Exception as exc:
            if len(text) <= 8 or depth >= 3:
                raise
            _log(f"单次合成失败（{type(exc).__name__}），文本对半切开重试 ...")
            mid = len(text) // 2
            left = self._generate_with_fallback(text[:mid], voice, depth + 1, **kwargs)
            right = self._generate_with_fallback(text[mid:], voice, depth + 1, **kwargs)
            return _cross_fade_concat([left, right], self.out_sr, 0.05)

    # ------------------------------------------------------------------
    def clone_to_file(
        self,
        ref_audio: Union[str, Path, np.ndarray],
        ref_text: str,
        text: str,
        out_path: Union[str, Path],
        ref_sr: Optional[int] = None,
        **kwargs,
    ) -> str:
        """一步到位：参考音频 + 参考文字 + 目标文本 -> 合成并保存。

        等价于 encode_voice(...) + synthesize_to_file(...)，适合快速调用。
        kwargs 透传给 synthesize_to_file（num_steps / t_shift / guidance_scale / speed / seed / out_sr）。
        """
        voice = self.encode_voice(ref_audio, text=ref_text, sr=ref_sr)
        return self.synthesize_to_file(text, voice, out_path, **kwargs)

    def __repr__(self) -> str:
        return (f"LuxTTSONNX(model_dir={self.model_dir!s}, device={self.device!r}, "
                f"EP={self.active_providers}, out_sr={self.out_sr})")
