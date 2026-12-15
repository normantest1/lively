import re
import sys
import ctypes
import threading
import multiprocessing
import subprocess
import os
import gc
from functools import lru_cache
from pathlib import Path

from pydub import AudioSegment
from pydub.silence import detect_nonsilent
import numpy as np
import soundfile as sf

from bean.beans import RoleAudio, Role
from utils.config import load_config
from logger import log as _raw_log, log_error as _raw_log_error
from luxtts_voice_api.luxtts_voice import LuxTTSONNX, SAMPLE_RATE as LUXTTS_SAMPLE_RATE, load_audio
config_path = Path(__file__).resolve().parent / "config/lively_config.json"
ROOT_DIR = Path(__file__).resolve().parent

import json
from bean.beans import Novel, NovelName, get_db

import concurrent.futures
from typing import Any, Awaitable, Callable, Dict, List, Optional
import asyncio
import time
import traceback
import queue
remove_silence_lock = threading.Lock()

# 子进程工作模式日志回调：设置后本模块 log/log_error 通过队列回传给主进程统一落盘和推送前端
_worker_log_sink: Optional[Callable[[str, str], None]] = None


def log(message) -> None:
    if _worker_log_sink is not None:
        _worker_log_sink("info", str(message))
    else:
        _raw_log(message)


def log_error(message: Optional[str] = None) -> None:
    if _worker_log_sink is not None:
        detail = str(message or "")
        tb = traceback.format_exc()
        if tb and "NoneType: None" not in tb:
            detail = f"{detail}\n{tb}" if detail else tb
        _worker_log_sink("error", detail)
    else:
        _raw_log_error(message)

# ====================== LuxTTS-ONNX（DirectML / AMD 显卡）相关配置 ======================
# 模型目录：默认与本工程一起放在 luxtts_voice_api/models 下
LUXTTS_MODEL_DIR = ROOT_DIR / "luxtts_voice_api" / "models"
# 默认推理设备："dml" = DirectML（AMD RX 9070 XT 等 DX12 显卡）；"cpu" 仅用于兼容
LUXTTS_DEVICE = os.environ.get("LUXTTS_DEVICE", "dml")
# 参考音频最多取前 20 秒（LuxTTS 单次编码上限，超过部分会被自动截断）
REF_AUDIO_DURATION = 20.0
# 参考音频音量归一化目标（传给 encode_voice 的兜底值；编码前已按 K 加权有声响度对齐）
REF_TARGET_RMS = 0.01
# 参考音频编码前的目标有声响度（避免过轻参考音频被二次衰减、过响参考音频触发声码器削波）
REF_ENCODE_ACTIVE_RMS = 0.10
# 合成阶段传给 LuxTTS 的 target_rms：设为 0.01 以避免参考音频停顿占比不同导致额外衰减
SYNTH_TARGET_RMS = 0.01
# 4 步流匹配默认时间步偏移（0.5~0.9；0.5 可显著避免句首/分句能量塌陷且不损失速度）
SYNTH_T_SHIFT = 0.5
# 每句话输出后的响度归一化目标（对应约 -20 LUFS 的 K 加权有声响度）
SYNTH_OUTPUT_RMS = 0.10
# K 加权响度相对未加权有声 RMS 的等效换算系数（维持整体主观听感一致）
K_RMS_SCALE = 1.10
# 软限幅峰值上限（仅平滑压缩瞬态尖峰，避免整句被单个尖峰拉低）
SYNTH_PEAK_LIMIT = 0.96
# 局部与全局响度均衡增益上下限（足够覆盖偏轻/偏响参考音色与句内塌陷分句）
SYNTH_GAIN_MIN = 0.2
SYNTH_GAIN_MAX = 8.0
# 单模型实例锁兜底（每个 LuxTTSONNX 实例会在 create_luxtts_model 中绑定独立锁；
# 多模型真正并发通过独立进程隔离 DirectML 上下文，避免同进程并发触发 887A0005）
TTS_INFER_LOCK = threading.RLock()

# GPU / 系统内存实测基准（基于 LuxTTS-ONNX + DirectML：单模型约 1950MB 专用显存、约 3550MB 虚拟内存提交）
PER_MODEL_VRAM_MB = 1950.0
DEFAULT_SYSTEM_BASE_VRAM_MB = 2350.0
PER_MODEL_COMMIT_MB = 3550.0
CPU_PER_MODEL_COMMIT_MB = 1200.0
OS_COMMIT_RESERVE_MB = 600.0
GPU_UTIL_BY_THREADS = {1: 67, 2: 82, 3: 96, 4: 98}
_GPU_MEM_CACHE: Dict[str, Any] = {"ts": 0.0, "dedicated_mb": None}


def _get_infer_lock(lux_tts) -> threading.RLock:
    """获取模型实例专属推理锁，确保不同实例互不阻塞。"""
    lock = getattr(lux_tts, "_infer_lock", None)
    return lock if lock is not None else TTS_INFER_LOCK


def create_luxtts_model(
    model_dir=None,
    device: Optional[str] = None,
    dml_device: Optional[int] = None,
    verbose: bool = True,
) -> LuxTTSONNX:
    """创建 LuxTTS-ONNX 模型实例（默认走 DirectML GPU，适配 AMD 显卡）。

    :param model_dir: 模型目录，默认 ./luxtts_voice_api/models
    :param device: 推理设备，默认取环境变量 LUXTTS_DEVICE，未设置时用 "dml"（DirectML GPU）
    :param dml_device: DirectML 显卡设备序号（可选，传入后跳过重复测速选卡）
    :param verbose: 是否打印模型日志
    """
    resolved_dir = Path(model_dir) if model_dir else LUXTTS_MODEL_DIR
    if not resolved_dir.is_dir():
        raise FileNotFoundError(
            f"LuxTTS 模型目录不存在: {resolved_dir}\n"
            f"请把 luxtts_voice_api.zip 里的 models 目录放到 {LUXTTS_MODEL_DIR}"
        )
    # 设备优先级：显式参数 > 环境变量 LUXTTS_DEVICE > 配置文件 tts_device > 默认 dml
    resolved_device = device or os.environ.get("LUXTTS_DEVICE") \
        or load_config(config_path, "tts_device") or LUXTTS_DEVICE
    tts = LuxTTSONNX(
        model_dir=resolved_dir,
        device=resolved_device,
        dml_device=dml_device if dml_device is not None else "auto",
        verbose=verbose,
    )
    tts._infer_lock = threading.RLock()
    log(f"LuxTTS-ONNX 模型已加载 | 模型目录={resolved_dir} | 设备={tts.device} | "
        f"执行后端={tts.active_providers} | 输出采样率={tts.out_sr}Hz")
    return tts


def close_luxtts_model(lux_tts) -> None:
    """释放 LuxTTS-ONNX 模型占用的显存（DirectML 会话靠释放引用回收）。"""
    if lux_tts is None:
        return
    with _get_infer_lock(lux_tts):
        for attr in ("text_encoder", "fm_decoder", "vocos", "tokenizer"):
            try:
                setattr(lux_tts, attr, None)
            except Exception:
                pass
    gc.collect()
    log("LuxTTS-ONNX 模型已释放")


def resolve_role_audio_path(role_audio: RoleAudio) -> str:
    """解析角色参考音频路径，兼容工程目录迁移后数据库里失效的绝对路径。"""
    raw_path = Path(role_audio.audio_path) if role_audio.audio_path else None
    if raw_path and raw_path.is_file():
        return str(raw_path)
    audio_uri = getattr(role_audio, "audio_uri", None)
    if audio_uri:
        candidate = ROOT_DIR / "audios" / audio_uri
        if candidate.is_file():
            return str(candidate)
    role_name = getattr(role_audio, "role_name", None)
    if role_name:
        candidate = ROOT_DIR / "audios" / role_name / "audio.wav"
        if candidate.is_file():
            return str(candidate)
    return str(raw_path) if raw_path else ""


def get_prompt_text(role_audio: RoleAudio) -> str:
    """获取参考音频对应的文字（LuxTTS 需要它作为音色条件，中文标点会由分词器正常处理）。"""
    raw_text = (role_audio.audio_text or "").strip()
    if raw_text:
        return raw_text
    return extract_chinese(role_audio.audio_text or "").strip()


def encode_role_voice(lux_tts, role_audio: RoleAudio, duration: float = REF_AUDIO_DURATION,
                      target_rms: float = REF_TARGET_RMS) -> Dict:
    """把一个角色的参考音频编码成 LuxTTS 音色（voice prompt）。

    编码前先做去直流/次低频与 K 加权有声响度预对齐，确保不同底噪、不同录制电平的
    参考音频在相同声学电平下进入编码器，避免安静音色被二次衰减或高电平音色削波。
    """
    audio_path = resolve_role_audio_path(role_audio)
    if not audio_path or not os.path.isfile(audio_path):
        raise FileNotFoundError(f"角色音频文件不存在: role={getattr(role_audio, 'role_name', '?')}, path={audio_path}")
    prompt_text = get_prompt_text(role_audio)
    if not prompt_text:
        raise ValueError(f"角色参考文本为空，无法编码: role={getattr(role_audio, 'role_name', '?')}")
    wav_ref = load_audio(audio_path, sr=LUXTTS_SAMPLE_RATE)
    max_sec = duration if duration and duration > 0 else REF_AUDIO_DURATION
    max_samples = int(max_sec * LUXTTS_SAMPLE_RATE)
    if len(wav_ref) > max_samples:
        wav_ref = wav_ref[:max_samples]
    hp_h, _ = _get_loudness_filters(LUXTTS_SAMPLE_RATE)
    wav_ref = _fft_filter(wav_ref, hp_h)
    ref_k_rms = active_k_rms(wav_ref, LUXTTS_SAMPLE_RATE)
    if ref_k_rms > 1e-6:
        gain = float(np.clip((REF_ENCODE_ACTIVE_RMS * K_RMS_SCALE) / ref_k_rms, 0.2, 5.0))
        wav_ref = _soft_limit_peaks(wav_ref * gain, knee=0.80, limit=0.95)
    with _get_infer_lock(lux_tts):
        return lux_tts.encode_voice(
            wav_ref,
            text=prompt_text,
            duration=duration,
            target_rms=target_rms,
            sr=LUXTTS_SAMPLE_RATE,
        )


def _biquad_impulse(b, a, n_imp: int = 2048) -> np.ndarray:
    """计算二阶 IIR 滤波器的截断脉冲响应（Direct Form II 转置）。"""
    h = np.zeros(n_imp, dtype=np.float64)
    z1 = z2 = 0.0
    b0, b1, b2 = b
    a1, a2 = a[1], a[2]
    for i in range(n_imp):
        x = 1.0 if i == 0 else 0.0
        y = b0 * x + z1
        z1 = b1 * x - a1 * y + z2
        z2 = b2 * x - a2 * y
        h[i] = y
    return h


@lru_cache(maxsize=16)
def _get_loudness_filters(sr: int, n_imp: int = 2048):
    """按采样率缓存 70Hz 高通滤波器与 ITU-R BS.1770 K 加权滤波器的脉冲响应。"""
    w0 = 2.0 * np.pi * 70.0 / sr
    cos_w0 = np.cos(w0)
    alpha = np.sin(w0) / np.sqrt(2.0)
    a0 = 1.0 + alpha
    hp_h = _biquad_impulse(
        [((1.0 + cos_w0) / 2.0) / a0, (-(1.0 + cos_w0)) / a0, ((1.0 + cos_w0) / 2.0) / a0],
        [1.0, (-2.0 * cos_w0) / a0, (1.0 - alpha) / a0],
        n_imp,
    )
    # ITU-R BS.1770 Stage 1: 高频搁架（>1.6kHz 约 +4dB）
    f0_s1, gain_db, q_s1 = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    k1 = np.tan(np.pi * f0_s1 / sr)
    vh = 10.0 ** (gain_db / 20.0)
    vb = vh ** 0.4996667741545416
    a0_s1 = 1.0 + k1 / q_s1 + k1 * k1
    h1 = _biquad_impulse(
        [(vh + vb * k1 / q_s1 + k1 * k1) / a0_s1, 2.0 * (k1 * k1 - vh) / a0_s1, (vh - vb * k1 / q_s1 + k1 * k1) / a0_s1],
        [1.0, 2.0 * (k1 * k1 - 1.0) / a0_s1, (1.0 - k1 / q_s1 + k1 * k1) / a0_s1],
        n_imp,
    )
    # ITU-R BS.1770 Stage 2: RLB 高通（约 38Hz）
    f0_s2, q_s2 = 38.13547087602444, 0.5003270373238773
    k2 = np.tan(np.pi * f0_s2 / sr)
    a0_s2 = 1.0 + k2 / q_s2 + k2 * k2
    h2 = _biquad_impulse(
        [1.0 / a0_s2, -2.0 / a0_s2, 1.0 / a0_s2],
        [1.0, 2.0 * (k2 * k2 - 1.0) / a0_s2, (1.0 - k2 / q_s2 + k2 * k2) / a0_s2],
        n_imp,
    )
    kw_h = np.convolve(h1, h2)[:n_imp]
    return hp_h, kw_h


def _fft_filter(wav: np.ndarray, impulse: np.ndarray) -> np.ndarray:
    """用 FFT 线性卷积施加因果滤波器，无需外部 scipy 依赖。"""
    if wav is None or len(wav) == 0:
        return wav
    n_fft = 1 << int(np.ceil(np.log2(len(wav) + len(impulse) - 1)))
    y = np.fft.irfft(
        np.fft.rfft(np.asarray(wav, dtype=np.float64), n=n_fft) * np.fft.rfft(impulse, n=n_fft),
        n=n_fft,
    )
    return y[:len(wav)].astype(np.float32)


def _soft_limit_peaks(wav: np.ndarray, knee: float = 0.80, limit: float = SYNTH_PEAK_LIMIT) -> np.ndarray:
    """C1 连续软膝限幅器：knee 以内完全无损，超过 knee 的瞬态尖峰平滑压限到 limit 以内。"""
    if wav is None or len(wav) == 0:
        return wav
    ax = np.abs(wav)
    mask = ax > knee
    if not np.any(mask):
        return wav
    out = wav.copy()
    headroom = max(limit - knee, 1e-4)
    out[mask] = np.sign(wav[mask]) * (knee + headroom * np.tanh((ax[mask] - knee) / headroom))
    return out


def _convolve_centered(arr: np.ndarray, kern: np.ndarray) -> np.ndarray:
    """保持输出长度与 arr 严格一致的中心卷积（兼容比卷积核更短的语音岛）。"""
    offset = len(kern) // 2
    return np.convolve(arr, kern, mode="full")[offset: offset + len(arr)]


def active_rms(wav: np.ndarray, sr: int = 24000, frame_ms: float = 20.0) -> float:
    """计算“有声部分”的 RMS：先按帧算能量，丢掉静音帧，避免停顿或单帧毛刺把结果拉偏。"""
    if wav is None or len(wav) == 0:
        return 0.0
    frame = max(1, int(sr * frame_ms / 1000))
    n = len(wav) // frame
    if n <= 0:
        return float(np.sqrt(np.mean(np.square(wav))))
    frame_rms = np.sqrt(np.mean(np.square(wav[: n * frame].reshape(n, frame)), axis=1))
    nz = frame_rms[frame_rms > 1e-5]
    if len(nz) == 0:
        return 0.0
    threshold = max(1e-4, 0.04 * float(np.percentile(nz, 95)))
    voiced = frame_rms[frame_rms >= threshold]
    if len(voiced) == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(voiced))))


def active_k_rms(wav: np.ndarray, sr: int = 24000, frame_ms: float = 20.0) -> float:
    """计算 ITU-R BS.1770 K 加权后的有声部分 RMS（更贴近人耳主观响度）。"""
    if wav is None or len(wav) == 0:
        return 0.0
    _, kw_h = _get_loudness_filters(sr)
    kw = _fft_filter(np.asarray(wav, dtype=np.float32).reshape(-1), kw_h)
    frame = max(1, int(round(sr * frame_ms / 1000.0)))
    n = len(kw) // frame
    if n <= 0:
        return float(np.sqrt(np.mean(np.square(kw))))
    frame_rms = np.sqrt(np.mean(np.square(kw[: n * frame].reshape(n, frame)), axis=1))
    nz = frame_rms[frame_rms > 1e-5]
    if len(nz) == 0:
        return 0.0
    threshold = max(0.004, 0.04 * float(np.percentile(nz, 95)))
    voiced = frame_rms[frame_rms >= threshold]
    if len(voiced) == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(voiced))))


def normalize_speech_loudness(wav: np.ndarray, sr: int = 24000,
                              target_rms: float = SYNTH_OUTPUT_RMS,
                              peak_limit: float = SYNTH_PEAK_LIMIT,
                              gain_min: float = SYNTH_GAIN_MIN,
                              gain_max: float = SYNTH_GAIN_MAX) -> np.ndarray:
    """基于 K 加权主观响度与语音岛隔离的平滑音量均衡 + 软膝峰值限幅。

    为什么需要：
    1. LuxTTS-ONNX 在 4 步流匹配下，同一句话内不同分句也会出现 10~18dB 能量塌陷；
    2. 不同音色/频谱倾斜会导致相同未加权 RMS 听起来仍忽大忽小；
    3. 直接按整句最大峰值衰减会把有单点尖峰的句子整句拉低。
    """
    if wav is None or len(wav) == 0:
        return wav
    wav = np.asarray(wav, dtype=np.float32).reshape(-1)
    sr = max(8000, int(sr))
    hp_h, kw_h = _get_loudness_filters(sr)
    wav_hp = _fft_filter(wav, hp_h)
    kw = _fft_filter(wav_hp, kw_h)

    target_k_rms = float(target_rms) * K_RMS_SCALE
    knee = min(0.80, float(peak_limit) * 0.83)

    frame_ms = 20.0
    frame_len = max(1, int(round(sr * frame_ms / 1000.0)))
    n_frames = len(kw) // frame_len
    if n_frames < 3:
        kr = float(np.sqrt(np.mean(np.square(kw))))
        if kr <= 1e-6:
            return wav_hp
        g = float(np.clip(target_k_rms / kr, gain_min, gain_max))
        return _soft_limit_peaks(wav_hp * g, knee=knee, limit=peak_limit).astype(np.float32)

    k_frames = kw[: n_frames * frame_len].reshape(n_frames, frame_len)
    k_rms_f = np.sqrt(np.mean(np.square(k_frames), axis=1))
    nz = k_rms_f[k_rms_f > 1e-5]
    if len(nz) == 0:
        return wav_hp

    ref_p95 = float(np.percentile(nz, 95))
    speech_thr = max(0.004, 0.035 * ref_p95)
    is_speech = k_rms_f >= speech_thr
    if not np.any(is_speech):
        return wav_hp

    # 桥接 <=140ms 的辅音/词间短停顿，形成独立的语意/分句语音岛，避免跨停顿串扰增益
    bridge_frames = max(1, int(round(140.0 / frame_ms)))
    islands_mask = is_speech.copy()
    i = 0
    while i < n_frames:
        if not islands_mask[i]:
            j = i
            while j < n_frames and not islands_mask[j]:
                j += 1
            if i > 0 and j < n_frames and (j - i) <= bridge_frames:
                islands_mask[i:j] = True
            i = j
        else:
            i += 1

    global_k_rms = float(np.sqrt(np.mean(np.square(k_rms_f[is_speech]))))
    frame_gain = np.ones(n_frames, dtype=np.float64)

    half_w = max(2, int(round(0.25 / (frame_ms / 1000.0))))
    kern = np.hanning(2 * half_w + 3)[1:-1]
    kern /= kern.sum()

    i = 0
    while i < n_frames:
        if islands_mask[i]:
            j = i
            while j < n_frames and islands_mask[j]:
                j += 1
            isl_speech = is_speech[i:j].astype(np.float64)
            isl_ms = (k_rms_f[i:j].astype(np.float64) ** 2) * isl_speech
            num = _convolve_centered(isl_ms, kern)
            den = _convolve_centered(isl_speech, kern)
            isl_voiced = k_rms_f[i:j][is_speech[i:j]]
            isl_rms = float(np.sqrt(np.mean(np.square(isl_voiced)))) if len(isl_voiced) else global_k_rms
            local_rms = np.where(den > 1e-6, np.sqrt(np.maximum(num / np.maximum(den, 1e-9), 0.0)), isl_rms)
            # 防止极弱底噪/气声被过度放大
            eff_rms = np.maximum(local_rms, 0.007)
            raw_gain = target_k_rms / eff_rms
            if isl_rms < 0.008 and isl_rms < 0.12 * ref_p95:
                raw_gain = np.minimum(raw_gain, 1.2)
            frame_gain[i:j] = np.clip(raw_gain, gain_min, gain_max)
            i = j
        else:
            i += 1

    # 静音间隙内线性平滑插值增益，保证过渡无爆音且静音不被抬升
    speech_idx = np.flatnonzero(is_speech)
    gain_interp = np.interp(np.arange(n_frames), speech_idx, frame_gain[speech_idx])
    sm_len = max(3, int(round(0.08 / (frame_ms / 1000.0)))) | 1
    sm_k = np.hanning(sm_len + 2)[1:-1]
    sm_k /= sm_k.sum()
    gain_smooth = np.convolve(np.pad(gain_interp, sm_len // 2, mode="edge"), sm_k, mode="valid")[:n_frames]

    frame_centers = (np.arange(n_frames) + 0.5) * frame_len
    sample_gain = np.interp(np.arange(len(wav_hp), dtype=np.float64), frame_centers, gain_smooth).astype(np.float32)

    out = _soft_limit_peaks(wav_hp * sample_gain, knee=knee, limit=peak_limit)

    # 末级全局 K 加权响度校准，确保整句输出精确落在目标电平
    kw2 = _fft_filter(out, kw_h)
    k2_frames = kw2[: n_frames * frame_len].reshape(n_frames, frame_len)
    k2_rms_f = np.sqrt(np.mean(np.square(k2_frames), axis=1))
    nz2 = k2_rms_f[k2_rms_f > 1e-5]
    if len(nz2) > 0:
        thr2 = max(0.005, 0.05 * float(np.percentile(nz2, 95)))
        act2 = k2_rms_f[k2_rms_f >= thr2]
        if len(act2) > 0:
            final_k_rms = float(np.sqrt(np.mean(np.square(act2))))
            if final_k_rms > 1e-6:
                adj = float(np.clip(target_k_rms / final_k_rms, 0.4, 2.5))
                out = _soft_limit_peaks(out * adj, knee=knee, limit=peak_limit)
    return out.astype(np.float32)


def synthesize_speech(lux_tts, text: str, voice: Dict, num_steps: int, t_shift: float = SYNTH_T_SHIFT,
                      speed: float = 1.0, guidance_scale: float = 3.0,
                      target_rms: float = SYNTH_TARGET_RMS) -> np.ndarray:
    """调用 LuxTTS-ONNX 合成一句话，返回 24kHz float32 单声道波形。

    DirectML 会话并发推理不安全，这里用全局锁串行化。
    合成后按“有声帧 RMS”统一响度（可在 config 里用 loudness_normalize / output_rms_target 调整）。
    """
    if not text or not str(text).strip():
        return np.zeros(0, dtype=np.float32)
    with _get_infer_lock(lux_tts):
        wav = lux_tts.synthesize(
            text,
            voice,
            num_steps=num_steps,
            t_shift=t_shift,
            guidance_scale=guidance_scale,
            speed=speed,
            target_rms=target_rms,
        )
    wav = np.asarray(wav, dtype=np.float32).reshape(-1)
    normalize_enabled = load_config(config_path, "loudness_normalize")
    if normalize_enabled is None:
        normalize_enabled = True
    if normalize_enabled:
        output_rms = load_config(config_path, "output_rms_target") or SYNTH_OUTPUT_RMS
        wav = normalize_speech_loudness(wav, int(getattr(lux_tts, "out_sr", 24000)), float(output_rms))
    return wav

def remove_silence_from_audio(
    input_path: str,
    output_path: str,
    silence_thresh: int = -40,
    min_silence_len: int = 3000,
    keep_short_silence: int = 500
) -> dict:
    """
    删除音频中的长静音部分，保留短停顿
    
    支持多线程并发调用，每个调用使用独立的资源

    参数:
        input_path (str): 输入音频文件路径（支持 .wav, .mp3, .ogg, .flac, .m4a 等格式）
        output_path (str): 输出音频文件路径
        silence_thresh (int): 静音阈值，单位为dBFS，默认为-40（低于此值的被认为是静音）
        min_silence_len (int): 最小静音持续时间，单位为毫秒，默认为3000ms（3秒）
                            只有超过此值的静音才会被删除
        keep_short_silence (int): 保留的短静音长度，单位为毫秒，默认为500ms
                                长静音会被压缩到此长度

    返回:
        dict: 包含处理信息的字典
            - success (bool): 处理是否成功
            - original_duration (float): 原始音频时长（秒）
            - processed_duration (float): 处理后音频时长（秒）
            - removed_duration (float): 删除的静音总时长（秒）
            - removed_count (int): 删除的静音段数量
            - message (str): 处理信息或错误信息
    """
    with remove_silence_lock:
        try:
            # 检查输入文件是否存在
            if not os.path.exists(input_path):
                return {
                    "success": False,
                    "original_duration": 0,
                    "processed_duration": 0,
                    "removed_duration": 0,
                    "removed_count": 0,
                    "message": f"输入文件不存在: {input_path}"
                }

            # 获取文件扩展名
            file_ext = os.path.splitext(input_path)[1].lower()

            # 加载音频
            audio = AudioSegment.from_file(input_path)

            # 记录原始时长
            original_duration = len(audio) / 1000.0

            # 检测非静音部分
            nonsilent_ranges = detect_nonsilent(
                audio,
                min_silence_len=100,  # 使用较小的值检测所有可能的静音
                silence_thresh=silence_thresh
            )

            # 如果没有检测到非静音部分，直接返回原始音频
            if not nonsilent_ranges:
                audio.export(output_path, format=file_ext[1:] if file_ext else 'wav')
                return {
                    "success": True,
                    "original_duration": original_duration,
                    "processed_duration": original_duration,
                    "removed_duration": 0,
                    "removed_count": 0,
                    "message": "未检测到非静音部分，保持原始音频"
                }

            # 构建处理后的音频
            processed_audio = AudioSegment.empty()
            removed_count = 0
            total_removed_duration = 0

            for i, (start_ms, end_ms) in enumerate(nonsilent_ranges):
                # 添加当前非静音片段
                chunk = audio[start_ms:end_ms]
                processed_audio += chunk

                # 计算下一个非静音片段之前的静音长度
                if i < len(nonsilent_ranges) - 1:
                    next_start_ms = nonsilent_ranges[i + 1][0]
                    silence_duration = next_start_ms - end_ms

                    # 判断是否为长静音
                    if silence_duration >= min_silence_len:
                        # 长静音：压缩到保留的短静音长度
                        if keep_short_silence > 0:
                            silence = AudioSegment.silent(duration=keep_short_silence)
                            processed_audio += silence
                            removed_duration = (silence_duration - keep_short_silence) / 1000.0
                        else:
                            removed_duration = silence_duration / 1000.0

                        total_removed_duration += removed_duration
                        removed_count += 1
                    else:
                        # 短静音：保留原样
                        silence = AudioSegment.silent(duration=silence_duration)
                        processed_audio += silence

            # 确保输出目录存在
            output_dir = os.path.dirname(output_path)
            if output_dir and not os.path.exists(output_dir):
                os.makedirs(output_dir, exist_ok=True)

            # 导出处理后的音频
            export_format = file_ext[1:] if file_ext else 'wav'
            processed_audio.export(output_path, format=export_format)

            # 计算统计信息
            processed_duration = len(processed_audio) / 1000.0

            return {
                "success": True,
                "original_duration": original_duration,
                "processed_duration": processed_duration,
                "removed_duration": total_removed_duration,
                "removed_count": removed_count,
                "message": f"成功处理，删除了 {removed_count} 处长静音（共 {total_removed_duration:.2f} 秒），保留了短停顿"
            }

        except Exception as e:
            log_error(f"remove_silence_from_audio 处理音频时出错 (input_path={input_path}, output_path={output_path}): {str(e)}")
            traceback.print_exc()
            return {
                "success": False,
                "original_duration": 0,
                "processed_duration": 0,
                "removed_duration": 0,
                "removed_count": 0,
                "message": f"处理音频时出错: {str(e)}"
            }


def batch_remove_silence(
    input_dir: str,
    output_dir: str,
    silence_thresh: int = -40,
    min_silence_len: int = 3000,
    keep_short_silence: int = 500,
    file_pattern: str = "*.wav"
) -> list:
    """
    批量处理目录中的音频文件，删除长静音部分，保留短停顿

    参数:
        input_dir (str): 输入目录路径
        output_dir (str): 输出目录路径
        silence_thresh (int): 静音阈值（dBFS）
        min_silence_len (int): 最小静音持续时间（毫秒），超过此值的静音会被处理
        keep_short_silence (int): 保留的短静音长度（毫秒）
        file_pattern (str): 文件匹配模式，如 "*.wav", "*.mp3", "*.wav"

    返回:
        list: 每个文件的处理结果列表
    """
    import glob

    # 确保输出目录存在
    if not os.path.exists(output_dir):
        os.makedirs(output_dir, exist_ok=True)

    # 获取所有匹配的文件
    pattern = os.path.join(input_dir, file_pattern)
    files = glob.glob(pattern)

    results = []

    for input_file in files:
        filename = os.path.basename(input_file)
        output_file = os.path.join(output_dir, filename)

        print(f"正在处理: {filename}")
        log(f"正在处理: {filename}")
        result = remove_silence_from_audio(
            input_path=input_file,
            output_path=output_file,
            silence_thresh=silence_thresh,
            min_silence_len=min_silence_len,
            keep_short_silence=keep_short_silence
        )

        result["input_file"] = input_file
        result["output_file"] = output_file
        results.append(result)

        if result["success"]:
            print(f"  ✓ 成功: {result['message']}")
            log(f"  ✓ 成功: {result['message']}")
        else:
            print(f"  ✗ 失败: {result['message']}")
            log(f"  ✗ 失败: {result['message']}")

    return results



def merge_wav_files_without_resampling(file_list, output_file, target_sr):
    """
    合并多个WAV文件，但不重新采样

    Args:
        file_list: WAV文件路径列表
        output_file: 输出文件路径
        target_sr: 输出文件的目标采样率

    Note:
        此函数假设所有输入文件的采样率已经是target_sr
        如果不一致，会跳过该文件并给出警告
    """
    audio_segments = []
    skipped_files = []

    for i, wav_file in enumerate(file_list):
        print(f"处理文件 {i + 1}/{len(file_list)}: {os.path.basename(wav_file)}")
        log(f"处理文件 {i + 1}/{len(file_list)}: {os.path.basename(wav_file)}")

        # 读取WAV文件
        audio, sr = sf.read(wav_file)

        # 检查采样率
        if sr != target_sr:
            print(f"  ⚠️ 警告: 采样率不匹配 (文件: {sr}Hz, 目标: {target_sr}Hz) - 跳过此文件")
            log(f"  ⚠️ 警告: 采样率不匹配 (文件: {sr}Hz, 目标: {target_sr}Hz) - 跳过此文件")
            skipped_files.append((wav_file, sr))
            continue

        # 如果是立体声，转换为单声道
        if len(audio.shape) > 1:
            audio = np.mean(audio, axis=1)
            print(f"  - 立体声转换为单声道")
            log(f"  - 立体声转换为单声道")

        audio_segments.append(audio)
        print(f"  ✓ 已添加，长度: {len(audio)} 样本")
        log(f"  ✓ 已添加，长度: {len(audio)} 样本")

    if not audio_segments:
        print("错误：没有有效的音频文件可以合并")
        log("错误：没有有效的音频文件可以合并")
        return None, None

    # 合并所有音频段
    print(f"\n正在合并 {len(audio_segments)} 个音频段...")
    log(f"\n正在合并 {len(audio_segments)} 个音频段...")
    merged_audio = np.concatenate(audio_segments)

    # 计算总时长
    total_duration = len(merged_audio) / target_sr
    print(f"合并完成！总时长: {total_duration:.2f}秒")
    log(f"合并完成！总时长: {total_duration:.2f}秒")

    # 保存合并后的文件
    sf.write(output_file, merged_audio, target_sr)
    print(f"文件已保存: {output_file}")
    log(f"文件已保存: {output_file}")

    if skipped_files:
        print(f"\n跳过的文件 ({len(skipped_files)}个):")
        log(f"\n跳过的文件 ({len(skipped_files)}个):")
        for f, sr in skipped_files:
            print(f"  - {os.path.basename(f)} (采样率: {sr}Hz)")
            log(f"  - {os.path.basename(f)} (采样率: {sr}Hz)")
    for file in file_list:
        os.remove(file)
    # result = remove_silence_from_audio(
    #     input_path=output_file,
    #     output_path=output_file,
    #     silence_thresh=-40,  # -40 dBFS
    #     min_silence_len=3000,  # 3秒以上的静音才处理
    #     keep_short_silence=500  # 短停顿保留500ms
    # )
    # print("\n静音处理结果:")
    # log("\n静音处理结果:")
    # print(f"  原始时长: {result['original_duration']:.2f} 秒")
    # log(f"  原始时长: {result['original_duration']:.2f} 秒")
    # print(f"  处理后时长: {result['processed_duration']:.2f} 秒")
    # log(f"  处理后时长: {result['processed_duration']:.2f} 秒")
    # print(f"  删除静音: {result['removed_duration']:.2f} 秒")
    # log(f"  删除静音: {result['removed_duration']:.2f} 秒")
    # print(f"  删除段数: {result['removed_count']}")
    # log(f"  删除段数: {result['removed_count']}")
    # print(f"  状态: {'成功' if result['success'] else '失败'}")
    # log(f"  状态: {'成功' if result['success'] else '失败'}")
    # print(f"  信息: {result['message']}")
    # log(f"  信息: {result['message']}")
    return merged_audio, target_sr
async def load_role_audio(novel_name,lux_tts):
    """
    新版
    加载所有音频角色到内存中，提高音频生成速度
    :param novel_name: 这个已经不需要了，但为了不修改其它代码，所以不删需要加载角色的小说名字
    :param lux_tts: LuxTTS-ONNX（DirectML GPU）模型对象
    :return: [{"audio_role_name": 音频角色名, "prompt_id": 音色(voice)}]
    """
    try:
        # 加载配置信息
        load_role_count = load_config(config_path,"preload_role_count") or 5
        print(f"正在预加载配置中的 {load_role_count} 个音频角色")
        log(f"正在预加载配置中的 {load_role_count} 个音频角色")
        audio_role_list = list(RoleAudio.select().limit(load_role_count))
        load_role_list = []
        for audio_role in audio_role_list:
            try:
                # LuxTTS-ONNX：参考音频 + 参考音频对应的文字 -> 音色(voice)
                voice = await asyncio.to_thread(encode_role_voice, lux_tts, audio_role)
            except Exception as role_error:
                log_error(f"预加载角色音频跳过 (role_name={audio_role.role_name}): {role_error}")
                continue
            tmep_role = {
                "audio_role_name": audio_role.role_name,
                "prompt_id": voice
            }
            load_role_list.append(tmep_role)
        log(f"音频角色预加载完成，共 {len(load_role_list)}/{len(audio_role_list)} 个")
        return load_role_list
    except Exception as e:
        log_error(f"load_role_audio 加载角色音频失败 (novel_name={novel_name}): {str(e)}")
        traceback.print_exc()
        return []
async def load_role_audio_old(novel_name,lux_tts):
    """
    旧版
    加载前x个主要角色到内存中，提高音频生成速度
    :param novel_name: 需要加载角色的小说名字
    :param lux_tts: LuxTTS-ONNX（DirectML GPU）模型对象
    :return:
    """
    try:
        # 加载配置信息
        load_role_count = load_config(config_path,"preload_role_count") or 5
        #查询当前解析的最大章节数
        role_chapter_max = Role.select().where(
            Role.novel_name == novel_name
        ).order_by(Role.create_time.asc()).first()
        #将常用的几个角色信息加载出来
        text_role_lsit = Role.select().order_by(
            -(
                Role.role_count / role_chapter_max.chapter_count
            )
        ).limit(load_role_count)
        audio_role_name_list = []
        for role in text_role_lsit:
            if role.bind_audio_name != "":
                audio_role_name_list.append(role.bind_audio_name)
        audio_role_list = RoleAudio.select().where(RoleAudio.role_name.in_(audio_role_name_list))
        load_role_list = []
        for audio_role in audio_role_list:
            try:
                voice = await asyncio.to_thread(encode_role_voice, lux_tts, audio_role)
            except Exception as role_error:
                log_error(f"预加载角色音频跳过 (role_name={audio_role.role_name}): {role_error}")
                continue
            tmep_role = {
                "audio_role_name": audio_role.role_name,
                "prompt_id": voice
            }
            load_role_list.append(tmep_role)
        return load_role_list
    except Exception as e:
        log_error(f"load_role_audio_old 加载角色音频失败 (novel_name={novel_name}): {str(e)}")
        traceback.print_exc()
        return []

def get_folders(path):
    """
    根据传入的路径，生成路径下的文件夹列表
    :param path: 路径
    :return:
    """
    folders = [entry.name for entry in os.scandir(path) if entry.is_dir()]
    return folders

def update_audio_role():
    """
    加载./audios文件夹下的角色音频信息到数据库
    :return:
    """
    try:
        folder_path = './audios'
        role_name_list = get_folders(folder_path)
        for role_name in role_name_list:
            with open(f"{folder_path}/{role_name}/gender.txt", "r",encoding="utf-8") as f:
                role_gender = f.read()
            with open(f"{folder_path}/{role_name}/text.txt", "r",encoding="utf-8") as f:
                audio_text = f.read()
            audio_path = ROOT_DIR / f"audios/{role_name}/audio.wav"
            audio_uri = f"{role_name}/audio.wav"
            old_role = RoleAudio.get_or_none(RoleAudio.role_name == role_name)
            # 如果角色不存在，则添加角色
            if old_role is None:
                RoleAudio.create(
                    role_name=role_name,
                    gender=role_gender,
                    audio_text=audio_text,
                    audio_path=audio_path,
                    citation_count = 0,
                    audio_uri=audio_uri
                )
    except Exception as e:
        log_error(f"update_audio_role 更新角色音频信息失败: {str(e)}")
        traceback.print_exc()
def extract_chinese(text):
    # 只保留中文字符
    res = re.findall(r'[\u4e00-\u9fff]', text)
    return ''.join(res)


def extract_dialogue_and_narration(text: str) -> list:
    """
    提取文本中的角色台词（「」、"" 内）和旁白（符号外），按原文顺序返回
    :param text: 输入的原始文本
    :return: 按顺序排列的台词+旁白列表
    """
    # 定义对话符号对：开始符号 → 结束符号
    quote_pairs = {
        '「': '」',
        '"': '"',
        '“':'”'
    }
    result = []
    start = 0
    n = len(text)

    while start < n:
        # 查找下一个对话开始符号的位置
        next_quote_pos = -1
        quote_char = None

        # 遍历所有对话开头符号，找到最近的一个
        for q_start in quote_pairs:
            pos = text.find(q_start, start)
            if pos != -1 and (next_quote_pos == -1 or pos < next_quote_pos):
                next_quote_pos = pos
                quote_char = q_start

        # 没有找到任何对话符号，剩余全部是旁白
        if next_quote_pos == -1:
            narration = text[start:].strip()
            if narration:
                result.append(narration)
            break

        # 提取对话符号之前的旁白
        narration = text[start:next_quote_pos].strip()
        if narration:
            result.append(narration)

        # 找到对应的结束符号
        end_quote = quote_pairs[quote_char]
        end_pos = text.find(end_quote, next_quote_pos + 1)

        # 没有匹配的结束符号，把剩下的全部当作台词
        if end_pos == -1:
            dialogue = text[next_quote_pos:].strip()
            if dialogue:
                result.append(dialogue)
            start = n
            continue

        # 提取完整对话
        dialogue = text[next_quote_pos:end_pos + 1].strip()
        if dialogue:
            result.append(dialogue)

        # 移动指针继续处理
        start = end_pos + 1

    return result


def number_to_chinese(num_str):
    """把数字字符串转为正确的中文数字（支持多位数）"""
    digit_map = {
        '0': '零', '1': '一', '2': '二', '3': '三', '4': '四',
        '5': '五', '6': '六', '7': '七', '8': '八', '9': '九'
    }
    unit_map = ['', '十', '百', '千', '万', '十万', '百万', '千万', '亿']

    num_str = num_str.strip()
    if not num_str.isdigit():
        return num_str

    num_len = len(num_str)
    chinese = ''
    zero_flag = False

    for i, n in enumerate(num_str):
        pos = num_len - i - 1
        if n != '0':
            if zero_flag:
                chinese += '零'
            chinese += digit_map[n] + unit_map[pos]
            zero_flag = False
        else:
            zero_flag = True

    chinese = chinese.replace('一十', '十')
    chinese = chinese.rstrip('零')
    return chinese if chinese else '零'


def convert_text(text):
    # 1. 替换运算符
    op_map = {'+': '加', '-': '减', '*': '乘', '/': '除以', '=': '等于'}
    for k, v in op_map.items():
        text = text.replace(k, v)

    # 2. 处理百分号 %
    import re
    text = re.sub(r'(\d+)%', lambda m: f'百分之{number_to_chinese(m.group(1))}', text)

    # 3. 剩余数字转中文
    text = re.sub(r'(\d+)', lambda m: number_to_chinese(m.group(1)), text)

    # ====================== 修复点：保留所有中文 + 你指定的符号 ======================
    def is_allowed_char(c):
        # 允许：所有中文字符 + 大小写英文字母 + 你指定的标点符号
        allowed_punct = '“”：，。！？《》%（）,.()\'\'""?!「」'
        return (
                '\u4e00' <= c <= '\u9fff'  # 所有中文
                or c.isalpha()  # 所有英文
                or c in allowed_punct  # 你指定的符号
        )

    # 过滤非法字符
    text = ''.join([c for c in text if is_allowed_char(c)])
    text = text.replace("%","")
    return text
def _is_fatal_worker_error(exc: BaseException) -> bool:
    """判断异常是否为内存/系统资源/DirectML设备崩溃等不可继续重试的致命错误。"""
    if isinstance(exc, (MemoryError, UnicodeDecodeError)):
        return True
    msg = str(exc).lower()
    fatal_markers = (
        "bad allocation",
        "unable to allocate",
        "can't start new thread",
        "disk i/o error",
        "winerror 1450",
        "887a0005",
        "887a0006",
        "device_removed",
        "out of memory",
    )
    return any(marker in msg for marker in fatal_markers)


async def generate_chapter_audio(chapter_role_list,role_audio_id,novel_name,novel_id,lux_tts,cancel_event=None,stats=None):
    """
    生成章节音频（LuxTTS-ONNX + DirectML GPU 后端）

    参数:
        chapter_role_list: 章节角色列表
        role_audio_id: 角色音频ID列表
        novel_name: 小说名
        novel_id: 小说ID
        lux_tts: LuxTTS-ONNX 模型实例
        cancel_event: 取消事件，用于支持任务取消（可选）
        stats: 可选，传入 dict 时记录每句话的耗时、音频时长、RTF 等明细
    """
    try:
        wav_file_path_list = []
        temp_path = ROOT_DIR / "temp"
        save_chapter_audio_path = ROOT_DIR / f"save/{novel_name}"
        if not os.path.exists(save_chapter_audio_path):
            os.makedirs(save_chapter_audio_path, exist_ok=True)
        if not os.path.exists(temp_path):
            os.makedirs(temp_path, exist_ok=True)

        # 🔍 诊断日志：检查 cancel_event 的状态
        log(f"🔍 [诊断] generate_chapter_audio 收到 cancel_event: {cancel_event is not None}, is_set: {cancel_event.is_set() if cancel_event else 'N/A'}")

        # 检查是否被取消
        if cancel_event and cancel_event.is_set():
            log(f"⚠️ 章节生成任务被取消 (novel_name={novel_name}, novel_id={novel_id}, 阶段：初始化)")
            return False

        if not chapter_role_list:
            log(f"⚠️ 章节解析数据为空，无法生成音频 (novel_name={novel_name}, novel_id={novel_id})")
            return False

        # 获取对应小说的旁白的声音
        narration_role = Role.select().where(
            (Role.novel_name == novel_name)&
            (Role.role_name == "旁白")
        ).get_or_none()

        # 再次检查是否被取消
        if cancel_event and cancel_event.is_set():
            log(f"⚠️ 章节生成任务被取消 (novel_name={novel_name}, novel_id={novel_id}, 阶段：获取旁白)")
            return False

        if narration_role is None or not (narration_role.bind_audio_name or "").strip():
            err_msg = f"小说《{novel_name}》的“旁白”角色未绑定参考音频，请先在角色管理中绑定旁白音频"
            log_error(err_msg)
            if stats is not None:
                stats["fatal_error"] = err_msg
            return False

        log(f"🎬 开始生成章节音频: {novel_name}, {novel_id}, 共 {len(chapter_role_list)} 句")

        narration_role_audio = RoleAudio.select().where(
            RoleAudio.role_name == narration_role.bind_audio_name
        ).get_or_none()
        if narration_role_audio is None:
            err_msg = f"找不到小说《{novel_name}》旁白绑定的音频角色: {narration_role.bind_audio_name}"
            log_error(err_msg)
            if stats is not None:
                stats["fatal_error"] = err_msg
            return False

        # 获取旁白音色：优先复用预加载/已缓存音色，否则按需编码并缓存
        narration_encode_start = time.time()
        narration_voice = None
        if isinstance(role_audio_id, list):
            for prompt_id in role_audio_id:
                if narration_role_audio.role_name == prompt_id.get("audio_role_name"):
                    narration_voice = prompt_id.get("prompt_id")
                    break
        if narration_voice is None:
            narration_voice = await asyncio.to_thread(encode_role_voice, lux_tts, narration_role_audio)
            if isinstance(role_audio_id, list):
                role_audio_id.append({
                    "audio_role_name": narration_role_audio.role_name,
                    "prompt_id": narration_voice,
                })
        narration_encode_seconds = time.time() - narration_encode_start
        log(f"旁白音色已就绪：小说角色={narration_role.role_name}，音频角色={narration_role_audio.role_name}，"
            f"用时={narration_encode_seconds:.2f}s")
        first_text = str((chapter_role_list[0] or {}).get("text") or "").strip()
        chapter_name = "-".join(first_text.split()) if first_text else f"chapter-{novel_id}"
        chapter_name = re.sub(r'[\\/:*?"<>|]+', '_', chapter_name)[:80] or f"chapter-{novel_id}"

        save_chapter_file_path = save_chapter_audio_path / f"{novel_id}-{chapter_name}.wav"

        generate_chapter_audio_duration = 0
        generate_chapter_audio_time = 0
        t_shift_cfg = load_config(config_path, "tts_t_shift")
        t_shift = float(t_shift_cfg) if t_shift_cfg is not None else SYNTH_T_SHIFT
        # 从配置文件加载生成步数和语音速度（LuxTTS 蒸馏模型推荐 4 步，8 步音质更好但慢约 1.9 倍）
        num_steps = int(load_config(config_path, "inference_steps") or 4)
        speed = load_config(config_path, "speech_speed") or 0.9
        # LuxTTS-ONNX 自带 24kHz 声码器，输出采样率以模型为准
        sample_rate = int(lux_tts.out_sr)
        if stats is not None:
            stats.setdefault("sentences", [])
            stats["num_steps"] = num_steps
            stats["t_shift"] = t_shift
            stats["speed"] = speed
            stats["sample_rate"] = sample_rate
            stats["encode_seconds"] = stats.get("encode_seconds", 0.0) + narration_encode_seconds
        extra_role_voices: Dict[str, Dict] = {}
        for (index,chapter_role) in enumerate(chapter_role_list):
            # 每次循环都检查是否被取消
            if cancel_event and cancel_event.is_set():
                log(f"⚠️ 章节生成任务在第 {index+1}/{len(chapter_role_list)} 句前被取消 (novel_name={novel_name}, novel_id={novel_id})")
                # 清理已生成的临时文件
                for temp_file in wav_file_path_list:
                    try:
                        if os.path.exists(temp_file):
                            os.remove(temp_file)
                    except:
                        pass
                return False
            
            # log(f"🎬 [{novel_name}] 开始生成第 {index+1}/{len(chapter_role_list)} 句")
            
            # print(chapter_role_list)
            # break
            start_time = time.time()
            wav_duration = 0
            duration_before = generate_chapter_audio_duration
            temp_save_wav_file_path = temp_path / f"{novel_id}-{chapter_name}-{index}.wav"
            # chapter_text = chapter_role.get("text").replace("…","").replace("·","").replace("(","").replace(")","").replace("[","").replace("]","").replace("{","").replace("}","").replace("<","").replace(">","").replace("-","").replace("_","").replace("@","").replace("#","").replace("*","").replace("\\","").replace("|","").replace("~","").replace("`","").replace(".","").replace("　","").replace("　","").replace("—","")
            chapter_text = convert_text(chapter_role.get("text"))
            if chapter_text == "":
                continue
            buf = []
            print(f"小说文本：{chapter_text}")
            log(f"小说文本：{chapter_text}")
            #生成旁白声音
            if chapter_role.get("type") == "narration":
                chapter_text = chapter_text.replace("「", "").replace("」", "").replace("”", "").replace("”", "").replace("？", "").replace("?","").replace("!", "").replace("！", "")
                if chapter_text == "":
                    continue
                wav = await asyncio.to_thread(
                    synthesize_speech, lux_tts, chapter_text, narration_voice,
                    num_steps=num_steps, t_shift=t_shift, speed=speed
                )
                sf.write(temp_save_wav_file_path, wav, sample_rate)
                wav_file_path_list.append(temp_save_wav_file_path)
                wav_duration = len(wav) / sample_rate
                generate_chapter_audio_duration += wav_duration
            #生成角色声音
            elif chapter_role.get("type") == "role":
                role_name = chapter_role.get("bind_role_audio_name")
                role_voice = None
                for prompt_id in role_audio_id:
                    #如果生成的角色声音在预加载的角色声音列表里面，则加载角色音色
                    if role_name == prompt_id.get("audio_role_name"):
                        print(f"找到音频角色：{role_name}，为它预先绑定音频")
                        log(f"找到音频角色：{role_name}，为它预先绑定音频")
                        role_voice = prompt_id.get("prompt_id")
                        break
                    #如果不存在角色预加载音频里面，则从根据角色名数据库预加载
                    """
                    这里假设传入的chapter_role_list列表是[{
                    "role_name": "张三",
                    "type": "narration或role",
                    "bind_role_audio_name": "素琴",
                    "text":"小说内容"
                    }]
                    """
                if role_voice is None and role_name in extra_role_voices:
                    role_voice = extra_role_voices[role_name]
                if role_voice is None:
                    print(f"找不到音频角色：{role_name}，正在加载音频角色")
                    log(f"找不到音频角色：{role_name}，正在加载音频角色")
                    role_audio_data = RoleAudio.get(role_name=chapter_role.get("bind_role_audio_name"))
                    role_encode_start = time.time()
                    role_voice = await asyncio.to_thread(encode_role_voice, lux_tts, role_audio_data)
                    extra_role_voices[role_name] = role_voice
                    if isinstance(role_audio_id, list):
                        role_audio_id.append({
                            "audio_role_name": role_name,
                            "prompt_id": role_voice,
                        })
                    if stats is not None:
                        stats["encode_seconds"] = stats.get("encode_seconds", 0.0) + (time.time() - role_encode_start)
                result_list = extract_dialogue_and_narration(chapter_text)
                for result_index,result_text in enumerate(result_list):
                    print(f"分割的文本：{result_text}")
                    #该文本为角色朗读的语句
                    if len(result_list) == 1 or result_text.__contains__("“") or result_text.__contains__('"') or result_text.__contains__('「') :
                        print("是角色的语句")
                        result_text = result_text.replace("「", "").replace("」", "").replace("”", "").replace("”","").replace(
                            "？", "").replace("?", "").replace("!", "").replace("！", "")
                        if result_text == "":
                            continue
                        wav = await asyncio.to_thread(
                            synthesize_speech, lux_tts, result_text, role_voice,
                            num_steps=num_steps, t_shift=t_shift, speed=speed
                        )
                    else:
                        print("是旁白的语句")
                        wav = await asyncio.to_thread(
                            synthesize_speech, lux_tts, result_text, narration_voice,
                            num_steps=num_steps, t_shift=t_shift, speed=speed
                        )
                    # temp_save_wav_file_path = temp_path / f"{chapter_name}-{index}.wav"
                    temp_save_wav_file_path = str(temp_save_wav_file_path).replace(".wav","")+f"-{result_index}.wav"
                    sf.write(temp_save_wav_file_path, wav, sample_rate)
                    wav_file_path_list.append(temp_save_wav_file_path)
                    wav_duration = len(wav) / sample_rate
                    generate_chapter_audio_duration += wav_duration

            paragraph_duration = generate_chapter_audio_duration - duration_before
            wav_duration = wav_duration if wav_duration > 0 else 0.1
            end_time = time.time() -start_time
            generate_chapter_audio_time += end_time
            print(f"给 {novel_name} 的 {chapter_role.get("role_name")} 分配 {chapter_role.get("bind_role_audio_name")}")
            log(f"给 {novel_name} 的 {chapter_role.get("role_name")} 分配 {chapter_role.get("bind_role_audio_name")}")
            print(f"生成音频的时长：{str(wav_duration)}，用时：{str(end_time)}，RTF：{str( end_time / wav_duration)}，当前进度：{str(index+1)}/{str(len(chapter_role_list))}")
            log(f"生成音频的时长：{str(wav_duration)}，用时：{str(end_time)}，RTF：{str( end_time / wav_duration)}，当前进度：{str(index+1)}/{str(len(chapter_role_list))}")
            if stats is not None:
                stats["sentences"].append({
                    "index": index + 1,
                    "type": chapter_role.get("type"),
                    "role_name": chapter_role.get("role_name"),
                    "bind_audio_name": chapter_role.get("bind_role_audio_name"),
                    "chars": len(chapter_text),
                    "audio_seconds": round(paragraph_duration, 3),
                    "elapsed_seconds": round(end_time, 3),
                    "rtf": round(end_time / paragraph_duration, 4) if paragraph_duration > 0 else None,
                })
            
            # 让出控制权，允许取消事件被处理
            await asyncio.sleep(0)
            
            # 再次检查是否被取消（在生成一句后立即检查）
            if cancel_event and cancel_event.is_set():
                log(f"⚠️ ⚠️ 章节生成任务在第 {index+1}/{len(chapter_role_list)} 句生成后被取消 (novel_name={novel_name}, novel_id={novel_id})")
                # 清理已生成的临时文件
                for temp_file in wav_file_path_list:
                    try:
                        if os.path.exists(temp_file):
                            os.remove(temp_file)
                    except:
                        pass
                return False
            
            log(f"✅ [{novel_name}] 完成生成第 {index+1}/{len(chapter_role_list)} 句")
        
        # 检查是否在合并前被取消
        if cancel_event and cancel_event.is_set():
            log(f"⚠️ 章节生成任务在合并前被取消 (novel_name={novel_name}, novel_id={novel_id})")
            # 清理已生成的临时文件
            for temp_file in wav_file_path_list:
                try:
                    if os.path.exists(temp_file):
                        os.remove(temp_file)
                except:
                    pass
            return False
        
        # 根据分片列表合并wav文件
        merge_wav_files_without_resampling(wav_file_path_list,save_chapter_file_path,sample_rate)
        chapter_rtf = (generate_chapter_audio_time / generate_chapter_audio_duration) if generate_chapter_audio_duration else 0.0
        print(f"生成章节的时长：{str(generate_chapter_audio_duration)}，总用时：{str(generate_chapter_audio_time)}，RTF：{str(chapter_rtf)}")
        log(f"生成章节的时长：{str(generate_chapter_audio_duration)}，总用时：{str(generate_chapter_audio_time)}，RTF：{str(chapter_rtf)}")
        if stats is not None:
            stats["chapter_audio_seconds"] = round(generate_chapter_audio_duration, 3)
            stats["chapter_elapsed_seconds"] = round(generate_chapter_audio_time, 3)
            stats["chapter_rtf"] = round(chapter_rtf, 4)
            stats["output_path"] = str(save_chapter_file_path)
        print("*"*88)
        log("*"*88)
        return True
    except Exception as e:
        log_error(f"generate_chapter_audio 生成章节音频失败 (novel_name={novel_name}, novel_id={novel_id}): {str(e)}")
        traceback.print_exc()
        if stats is not None and _is_fatal_worker_error(e):
            stats["fatal_error"] = str(e)
        return False

async def generate_chapter_audio_test(chapter_role_list,role_audio_id,novel_name,server):
    try:
        temp_path = ROOT_DIR / "temp"
        save_chapter_audio_path = ROOT_DIR / f"save/{novel_name}"
        if not os.path.exists(save_chapter_audio_path):
            os.mkdir(save_chapter_audio_path)


        # 获取对应小说的旁白的声音
        narration_role = Role.select().where(
            (Role.novel_name == novel_name)&
            (Role.role_name == "旁白")
        ).get_or_none()
        print(f"获取旁白声音成功生成旁白声音成功：{narration_role.role_name}-绑定的声音：{narration_role.bind_audio_name}")
        log(f"获取旁白声音成功生成旁白声音成功：{narration_role.role_name}-绑定的声音：{narration_role.bind_audio_name}")
        narration_role_audio = RoleAudio.select().where(
            RoleAudio.role_name == narration_role.bind_audio_name
        ).get_or_none()
        print("获取旁白角色音频成功")
        log("获取旁白角色音频成功")
        with open(narration_role_audio.audio_path, "rb") as f:
            narration_wav_bytes = f.read()

        print("读取角色音频文件成功")
        log("读取角色音频文件成功")
        # narration_prompt_id = await server.add_prompt(
        #     wav=narration_wav_bytes,
        #     wav_format="wav",  # 指定格式
        #     prompt_text=narration_role_audio.audio_text
        # )
        # model_info = await server.get_model_info()
        # sample_rate = int(model_info["sample_rate"])
        wav_file_path_list = []
        for (index,chapter_role) in enumerate(chapter_role_list):
            role_prompt_id = ""
            buf = []
            #生成旁白声音
            if chapter_role.get("type") == "narration":
                # async for data in tqdm(
                #         server.generate(
                #             target_text=chapter_role.get("text"),
                #             cfg_value=2,
                #             prompt_id=narration_prompt_id,
                #         )
                # ):
                #     buf.append(data)
                # wav = np.concatenate(buf, axis=0)
                save_wav_file_path = temp_path / f"{chapter_role_list[0]}-index.wav"
                # sf.write(save_wav_file_path, wav, sample_rate)
                wav_file_path_list.append(save_wav_file_path)
                print(f"这时旁白的声音：{chapter_role.get('text')}")
                log(f"这时旁白的声音：{chapter_role.get('text')}")
                continue
            #生成角色声音
            elif chapter_role.get("type") == "role":
                role_name = chapter_role.get("role_name")
                role_prompt_id = ""
                for prompt_id in role_audio_id:
                    #如果生成的角色声音在预加载的角色声音列表里面，则加载角色音频id
                    if role_name == prompt_id.get("audio_role_name"):
                        role_prompt_id = prompt_id.get("prompt_id")
                        break
                    #如果不存在角色预加载音频里面，则从根据角色名数据库预加载
                    """
                    这里假设传入的chapter_role_list列表是[{
                    "role_name": "张三",
                    "type": "narration或role",
                    "bind_role_audio_name": "素琴",
                    "text":"小说内容"
                    }]
                    """
                if role_prompt_id == "":
                    role_audio_data = RoleAudio.get(role_name=chapter_role.get("bind_role_audio_name"))
                    with open(role_audio_data.audio_path, "rb") as f:
                        role_wav_bytes = f.read()
                    print(f"该句的类型是角色：{chapter_role.get('text')}")
                    log(f"该句的类型是角色：{chapter_role.get('text')}")
                    # role_prompt_id = await server.add_prompt(
                    #     wav=role_wav_bytes,
                    #     wav_format="wav",  # 指定格式
                    #     prompt_text=role_audio_data.audio_text
                    # )
                # async for data in tqdm(
                #         server.generate(
                #             target_text=chapter_role.get("text"),
                #             cfg_value=2,
                #             prompt_id=role_prompt_id,
                #         )
                # ):
                #     buf.append(data)
                # wav = np.concatenate(buf, axis=0)
                save_wav_file_path = temp_path / f"{chapter_role_list[0]}-index.wav"
                # sf.write(save_wav_file_path, wav, sample_rate)
                wav_file_path_list.append(save_wav_file_path)
        # 根据分片列表合并wav文件
        # merge_wav_files_without_resampling(wav_file_path_list,save_wav_file_path /f"{novel_name}.wav",sample_rate)
        print("句子判断完毕")
        log("句子判断完毕")
        print(wav_file_path_list)
        log(str(wav_file_path_list))
        print("*"*80)
        log("*"*80)
        return True
    except Exception as e:
        log_error(f"generate_chapter_audio_test 生成章节音频测试失败 (novel_name={novel_name}): {str(e)}")
        traceback.print_exc()
        return False


# ====================== 真正多模型并发合成池 & GPU 资源评估 ======================

def _detect_gpu_hardware() -> tuple[str, float]:
    """检测当前主机主独立显卡名称与总显存（MB），非 Windows 或失败时安全降级。"""
    if sys.platform != "win32":
        return "GPU (DirectML/非Windows)", 0.0
    try:
        import winreg
        base = r"SYSTEM\ControlSet001\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        best_name = ""
        best_mb = 0.0
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root:
            idx = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, idx)
                    idx += 1
                except OSError:
                    break
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(root, sub) as key:
                        desc, _ = winreg.QueryValueEx(key, "DriverDesc")
                        raw_vram, _ = winreg.QueryValueEx(key, "HardwareInformation.qwMemorySize")
                        if isinstance(raw_vram, bytes):
                            raw_vram = int.from_bytes(raw_vram, "little")
                        vram_mb = round(float(raw_vram) / (1024.0 * 1024.0), 1)
                        if vram_mb > best_mb:
                            best_mb = vram_mb
                            best_name = str(desc)
                except OSError:
                    continue
        if best_name:
            return best_name, best_mb
    except Exception:
        pass
    return "DirectML GPU", 0.0


def _query_current_dedicated_vram_mb(cache_ttl: float = 10.0) -> Optional[float]:
    """查询系统当前已占用专用显存（MB），带短期缓存，避免高频阻塞接口。"""
    if sys.platform != "win32":
        return None
    now = time.time()
    if now - float(_GPU_MEM_CACHE.get("ts") or 0.0) < cache_ttl and _GPU_MEM_CACHE.get("dedicated_mb") is not None:
        return _GPU_MEM_CACHE["dedicated_mb"]
    try:
        ps = (
            "(Get-Counter '\\GPU Adapter Memory(*)\\Dedicated Usage' -ErrorAction SilentlyContinue).CounterSamples "
            "| Measure-Object -Property CookedValue -Sum | Select-Object -ExpandProperty Sum"
        )
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            text=True,
            timeout=2.0,
        ).strip()
        mb = round(float(out) / (1024.0 * 1024.0), 1) if out else None
        _GPU_MEM_CACHE["ts"] = now
        _GPU_MEM_CACHE["dedicated_mb"] = mb
        return mb
    except Exception:
        return _GPU_MEM_CACHE.get("dedicated_mb")


def _query_system_memory_mb() -> Optional[Dict[str, float]]:
    """查询主机物理内存与虚拟内存（提交上限）使用情况（MB）。"""
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX(dwLength=ctypes.sizeof(MEMORYSTATUSEX))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return None
        to_mb = 1024.0 * 1024.0
        total_commit = round(stat.ullTotalPageFile / to_mb, 1)
        avail_commit = round(stat.ullAvailPageFile / to_mb, 1)
        return {
            "total_phys_mb": round(stat.ullTotalPhys / to_mb, 1),
            "avail_phys_mb": round(stat.ullAvailPhys / to_mb, 1),
            "total_commit_mb": total_commit,
            "avail_commit_mb": avail_commit,
            "used_commit_mb": round(max(0.0, total_commit - avail_commit), 1),
        }
    except Exception:
        return None


def _query_current_process_commit_mb() -> Optional[float]:
    """查询当前 Python 进程的已提交私有内存（PrivateUsage，MB）。"""
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.K32GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
            wintypes.DWORD,
        ]
        k32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
        pmc = PROCESS_MEMORY_COUNTERS_EX(cb=ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX))
        if not k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return None
        return round(pmc.PrivateUsage / (1024.0 * 1024.0), 1)
    except Exception:
        return None


def _compute_commit_budget(
    req_models: int,
    has_base: bool,
    device: Optional[str] = None,
) -> tuple[int, Optional[Dict[str, Any]]]:
    """根据当前系统可用虚拟内存（提交上限）计算安全的最大并发模型数。"""
    sys_mem = _query_system_memory_mb()
    if sys_mem is None:
        return req_models, None

    resolved_device = (
        device or os.environ.get("LUXTTS_DEVICE") or load_config(config_path, "tts_device") or LUXTTS_DEVICE
    )
    per_model_commit = CPU_PER_MODEL_COMMIT_MB if str(resolved_device).lower() == "cpu" else PER_MODEL_COMMIT_MB
    avail_commit = float(sys_mem["avail_commit_mb"])
    proc_priv = _query_current_process_commit_mb() or 0.0

    if has_base:
        # 主进程已经加载了一个模型；若尚未执行过推理，首次合成还会额外提交最多 ~1.7GB
        main_headroom = max(0.0, per_model_commit - min(proc_priv, per_model_commit)) if proc_priv > 0 else 1700.0
        budget_for_children = avail_commit - OS_COMMIT_RESERVE_MB - main_headroom
        max_extra_children = max(0, int(budget_for_children // per_model_commit))
        max_safe_models = 1 + max_extra_children
    else:
        main_headroom = 0.0
        budget = avail_commit - OS_COMMIT_RESERVE_MB
        max_safe_models = max(1, int(budget // per_model_commit))

    safe_models = min(max(1, req_models), max(1, max_safe_models))
    return safe_models, {
        **sys_mem,
        "per_model_commit_mb": per_model_commit,
        "main_process_commit_mb": proc_priv,
        "main_headroom_mb": round(main_headroom, 1),
        "max_safe_models_by_mem": max(1, max_safe_models),
    }


def get_gpu_resource_profile(model_loaded: bool = False, device: Optional[str] = None) -> Dict[str, Any]:
    """返回当前 GPU 硬件与 LuxTTS 单模型显存/算力/系统内存基准信息，供前端实时预估。"""
    resolved_device = (
        device or os.environ.get("LUXTTS_DEVICE") or load_config(config_path, "tts_device") or LUXTTS_DEVICE
    )
    sys_mem = _query_system_memory_mb() or {}
    proc_priv = _query_current_process_commit_mb() if model_loaded else 0.0
    per_model_commit = CPU_PER_MODEL_COMMIT_MB if str(resolved_device).lower() == "cpu" else PER_MODEL_COMMIT_MB
    main_headroom = (
        max(0.0, per_model_commit - min(proc_priv or 0.0, per_model_commit))
        if model_loaded and (proc_priv or 0.0) > 0
        else (1700.0 if model_loaded else 0.0)
    )

    if str(resolved_device).lower() == "cpu":
        return {
            "device": "cpu",
            "gpu_name": "CPU 模式（未使用 GPU）",
            "total_vram_mb": 0.0,
            "current_vram_mb": 0.0,
            "system_base_vram_mb": 0.0,
            "per_model_vram_mb": 0.0,
            "model_loaded": bool(model_loaded),
            "gpu_util_by_threads": {},
            "per_model_commit_mb": per_model_commit,
            "main_process_commit_mb": proc_priv or 0.0,
            "main_headroom_commit_mb": round(main_headroom, 1),
            **sys_mem,
        }

    gpu_name, total_vram_mb = _detect_gpu_hardware()
    current_vram_mb = _query_current_dedicated_vram_mb()
    if current_vram_mb is not None:
        system_base_mb = max(0.0, round(current_vram_mb - (PER_MODEL_VRAM_MB if model_loaded else 0.0), 1))
    else:
        system_base_mb = DEFAULT_SYSTEM_BASE_VRAM_MB
        current_vram_mb = system_base_mb + (PER_MODEL_VRAM_MB if model_loaded else 0.0)

    return {
        "device": str(resolved_device),
        "gpu_name": gpu_name,
        "total_vram_mb": total_vram_mb,
        "current_vram_mb": current_vram_mb,
        "system_base_vram_mb": system_base_mb,
        "per_model_vram_mb": PER_MODEL_VRAM_MB,
        "model_loaded": bool(model_loaded),
        "gpu_util_by_threads": {str(k): v for k, v in GPU_UTIL_BY_THREADS.items()},
        "per_model_commit_mb": per_model_commit,
        "main_process_commit_mb": proc_priv or 0.0,
        "main_headroom_commit_mb": round(main_headroom, 1),
        **sys_mem,
    }


def estimate_gpu_resources(
    thread_count: int,
    chapter_count: Optional[int] = None,
    model_loaded: bool = False,
    device: Optional[str] = None,
) -> Dict[str, Any]:
    """根据线程数（并发模型实例数）估算 GPU 显存、系统提交内存占用与 GPU 使用率。"""
    profile = get_gpu_resource_profile(model_loaded=model_loaded, device=device)
    req_threads = max(1, int(thread_count or 1))
    effective_models = min(req_threads, max(1, int(chapter_count))) if chapter_count and chapter_count > 0 else req_threads

    safe_by_mem, mem_budget = _compute_commit_budget(effective_models, bool(model_loaded), profile["device"])
    rec_by_mem = mem_budget["max_safe_models_by_mem"] if mem_budget else effective_models
    per_commit = float(profile.get("per_model_commit_mb") or PER_MODEL_COMMIT_MB)
    main_headroom = float(profile.get("main_headroom_commit_mb") or 0.0)
    additional_commit_mb = round(
        (max(0, effective_models - 1) * per_commit + main_headroom)
        if model_loaded
        else (effective_models * per_commit),
        1,
    )

    if profile["device"] == "cpu":
        return {
            **profile,
            "requested_threads": req_threads,
            "effective_models": effective_models,
            "models_vram_mb": 0.0,
            "total_estimated_vram_mb": 0.0,
            "vram_usage_percent": 0.0,
            "estimated_gpu_util_percent": 0,
            "additional_commit_mb": additional_commit_mb,
            "recommended_max_threads_by_mem": rec_by_mem,
            "recommended_max_threads": rec_by_mem,
            "memory_exceeded": bool(mem_budget and effective_models > rec_by_mem),
        }

    per_model = float(profile["per_model_vram_mb"])
    sys_base = float(profile["system_base_vram_mb"])
    total_vram = float(profile["total_vram_mb"])
    models_vram_mb = round(effective_models * per_model, 1)
    total_estimated_vram_mb = round(sys_base + models_vram_mb, 1)
    vram_pct = round(min(100.0, (total_estimated_vram_mb / total_vram) * 100.0), 1) if total_vram > 0 else 0.0

    if effective_models in GPU_UTIL_BY_THREADS:
        util_pct = GPU_UTIL_BY_THREADS[effective_models]
    else:
        util_pct = 99

    rec_vram = int(max(1, (total_vram * 0.90 - sys_base) // per_model)) if total_vram > 0 else 4
    rec_max = min(max(1, rec_vram), max(1, rec_by_mem))
    return {
        **profile,
        "requested_threads": req_threads,
        "effective_models": effective_models,
        "models_vram_mb": models_vram_mb,
        "total_estimated_vram_mb": total_estimated_vram_mb,
        "vram_usage_percent": vram_pct,
        "estimated_gpu_util_percent": util_pct,
        "additional_commit_mb": additional_commit_mb,
        "recommended_max_threads_by_vram": max(1, rec_vram),
        "recommended_max_threads_by_mem": max(1, rec_by_mem),
        "recommended_max_threads": max(1, rec_max),
        "memory_exceeded": bool(mem_budget and effective_models > rec_by_mem),
    }


def _tts_worker_process_main(
    worker_id: int,
    novel_name: str,
    req_queue,
    resp_queue,
    log_queue,
    mp_cancel_event,
    dml_device_id: Optional[int] = None,
) -> None:
    """独立工作进程：加载专属 LuxTTS-ONNX 实例，真正并发合成章节音频。

    每个子进程拥有完全隔离的 DirectML D3D12 设备上下文，彻底规避同进程多线程
    调用 DmlExecutionProvider 触发的 887A0005 设备移除错误。
    """
    global _worker_log_sink

    def _sink(level: str, msg: str) -> None:
        try:
            log_queue.put((worker_id, level, msg))
        except Exception:
            pass

    _worker_log_sink = _sink
    model = None
    role_list: List[Dict[str, Any]] = []
    try:
        model = create_luxtts_model(dml_device=dml_device_id, verbose=False)
        log("独立工作进程就绪（按需编码并缓存角色音色）")
        resp_queue.put(("ready", True, None))
    except Exception as exc:
        log_error(f"模型加载失败: {exc}")
        resp_queue.put(("ready", False, str(exc)))
        close_luxtts_model(model)
        return

    try:
        while not mp_cancel_event.is_set():
            try:
                item = req_queue.get(timeout=0.3)
            except queue.Empty:
                continue
            if item is None:
                break

            chapter_index, total_chapters, novel_id, item_novel_name, chapter_name, parsed_list = item
            if mp_cancel_event.is_set():
                resp_queue.put((
                    "done",
                    {
                        "success": False,
                        "chapter_index": chapter_index,
                        "chapter": chapter_name,
                        "novel_id": novel_id,
                        "thread_id": worker_id,
                        "cancelled": True,
                    },
                ))
                break

            try:
                ch_stats: Dict[str, Any] = {}
                ok = asyncio.run(
                    generate_chapter_audio(
                        parsed_list,
                        role_list,
                        item_novel_name,
                        novel_id,
                        model,
                        cancel_event=mp_cancel_event,
                        stats=ch_stats,
                    )
                )
                fatal_err = ch_stats.get("fatal_error")
                resp_queue.put((
                    "done",
                    {
                        "success": bool(ok),
                        "chapter_index": chapter_index,
                        "chapter": chapter_name,
                        "novel_id": novel_id,
                        "thread_id": worker_id,
                        "cancelled": bool(mp_cancel_event.is_set()),
                        "fatal": bool(fatal_err),
                        "error": fatal_err,
                    },
                ))
                if fatal_err:
                    log_error(f"检测到不可恢复错误，独立工作进程安全退出: {fatal_err}")
                    break
            except Exception as exc:
                fatal_flag = _is_fatal_worker_error(exc)
                log_error(f"章节合成异常 (novel_id={novel_id}): {exc}")
                resp_queue.put((
                    "done",
                    {
                        "success": False,
                        "chapter_index": chapter_index,
                        "chapter": chapter_name,
                        "novel_id": novel_id,
                        "thread_id": worker_id,
                        "error": str(exc),
                        "cancelled": bool(mp_cancel_event.is_set()),
                        "fatal": fatal_flag,
                    },
                ))
                if fatal_flag:
                    break
    finally:
        close_luxtts_model(model)
        _worker_log_sink = None


def _wait_queue_item(q, cancel_event=None, proc=None, timeout_step: float = 0.25):
    """在线程中轮询队列，同时响应取消事件与子进程意外退出，避免永久阻塞。"""
    while True:
        if cancel_event is not None and cancel_event.is_set():
            try:
                return q.get_nowait()
            except queue.Empty:
                return None
        try:
            return q.get(timeout=timeout_step)
        except queue.Empty:
            if proc is not None and not proc.is_alive():
                try:
                    return q.get_nowait()
                except queue.Empty:
                    return ("crashed", f"工作进程异常退出 (exitcode={proc.exitcode})")


async def run_multithread_chapters(
    novel_items: List[Dict[str, Any]],
    novel_name: str,
    thread_count: int,
    base_server=None,
    base_role_list: Optional[List[Dict[str, Any]]] = None,
    cancel_event=None,
    parse_chapter_fn: Optional[Callable[[Any], List[Dict[str, Any]]]] = None,
    on_log: Optional[Callable[[str], Awaitable[None]]] = None,
    on_chapter_done: Optional[Callable[[Dict[str, Any], Any], Awaitable[None]]] = None,
) -> Dict[str, Any]:
    """真正的多模型并发章节合成调度器（几个有效线程就运行几个独立 LuxTTS 模型）。

    - thread_count == 1 且已有 base_server 时：复用主进程模型，零额外显存开销；
    - thread_count > 1 时：槽位 1 复用主进程 base_server（如有），其余槽位各自启动独立子进程
      并加载专属 LuxTTS-ONNX 实例，从而在 DirectML GPU 上实现真正并行推理。
    - 文本解析/角色自动绑定（含写库）与章节状态更新均在主进程加锁串行完成，防止 SQLite 写冲突。
    """
    total_count = len(novel_items)
    if total_count == 0:
        return {"success_count": 0, "fail_count": 0, "completed_chapters": [], "active_models": 0, "aborted": False}

    req_threads = max(1, int(thread_count or 1))
    active_models = min(req_threads, total_count)

    async def _emit(msg: str) -> None:
        print(msg)
        log(msg)
        if on_log is not None:
            await on_log(msg)

    has_base = base_server is not None and base_server != ""
    safe_models, mem_info = _compute_commit_budget(active_models, has_base)
    if safe_models < active_models:
        avail_gb = float(mem_info["avail_commit_mb"]) / 1024.0
        per_gb = float(mem_info["per_model_commit_mb"]) / 1024.0
        await _emit(
            f"⚠️ 系统可用虚拟内存仅 {avail_gb:.2f} GB，不足以同时运行 {active_models} 个模型进程"
            f"（单模型进程约需 {per_gb:.2f} GB 虚拟内存），已自动调整为 {safe_models} 并发防止内存溢出崩溃；"
            f"如需更高并发，请关闭占内存程序或增大 Windows 虚拟内存页面文件"
        )
        active_models = safe_models

    main_slot_id = 1 if has_base else None
    child_slot_ids = list(range(2, active_models + 1)) if has_base else list(range(1, active_models + 1))
    dml_device_id = getattr(base_server, "dml_device_id", None) if has_base else None

    if has_base and base_role_list is None:
        base_role_list = await load_role_audio(novel_name, base_server)

    await _emit(
        f"🚀 并发引擎配置：请求线程数={req_threads}，待合成章节={total_count}，实际并发模型数={active_models}"
        + (f"（主进程模型×1 + 独立子进程模型×{len(child_slot_ids)}）" if child_slot_ids else "（单模型复用主进程）")
    )

    task_queue: queue.Queue = queue.Queue()
    for item in novel_items:
        task_queue.put(item)

    parse_lock = asyncio.Lock()
    done_lock = asyncio.Lock()
    completed_chapters: List[Dict[str, Any]] = []
    success_count = 0
    fail_count = 0

    ctx = multiprocessing.get_context("spawn") if child_slot_ids else None
    mp_cancel_event = ctx.Event() if ctx is not None else None
    mp_log_queue = ctx.Queue() if ctx is not None else None
    children: Dict[int, Dict[str, Any]] = {}
    stop_drainer = asyncio.Event()

    async def _forward_child_logs() -> None:
        while not stop_drainer.is_set() or (mp_log_queue is not None and not mp_log_queue.empty()):
            if mp_cancel_event is not None and cancel_event is not None and cancel_event.is_set():
                mp_cancel_event.set()
            drained = 0
            while mp_log_queue is not None and drained < 64:
                try:
                    wid, level, msg = mp_log_queue.get_nowait()
                except queue.Empty:
                    break
                drained += 1
                formatted = f"[线程-{wid}] {msg}"
                print(formatted)
                if level == "error":
                    _raw_log_error(formatted)
                else:
                    _raw_log(formatted)
                if on_log is not None:
                    await on_log(formatted)
            if stop_drainer.is_set():
                break
            await asyncio.sleep(0.05)

    for wid in child_slot_ids:
        req_q = ctx.Queue()
        resp_q = ctx.Queue()
        proc = ctx.Process(
            target=_tts_worker_process_main,
            args=(wid, novel_name, req_q, resp_q, mp_log_queue, mp_cancel_event, dml_device_id),
            daemon=True,
        )
        proc.start()
        children[wid] = {"proc": proc, "req_q": req_q, "resp_q": resp_q}

    drainer_task = asyncio.create_task(_forward_child_logs()) if child_slot_ids else None

    async def _prepare_chapter(novel_obj):
        if parse_chapter_fn is not None:
            async with parse_lock:
                return parse_chapter_fn(novel_obj)
        from parse_text import parse_novel_data_bind_role_audio
        async with parse_lock:
            return parse_novel_data_bind_role_audio(
                novel_obj.section_data_json,
                novel_obj.after_analysis_data_json,
                novel_obj.novel_name,
            )

    async def _handle_result(res: Dict[str, Any], novel_obj) -> None:
        nonlocal success_count, fail_count
        async with done_lock:
            completed_chapters.append(res)
            if res.get("success"):
                success_count += 1
            else:
                fail_count += 1
            if on_chapter_done is not None:
                await on_chapter_done(res, novel_obj)
            progress = f"进度: {len(completed_chapters)}/{total_count} ({len(completed_chapters) * 100 // total_count}%)"
            remaining = task_queue.qsize()
            await _emit(f"📈 任务进度更新: {progress}, 剩余待执行: {remaining} 个任务")

    async def _main_slot_worker(thread_id: int) -> None:
        await _emit(f"[线程-{thread_id}] 🟢 启动主进程模型工作线程-{thread_id}")
        while not (cancel_event is not None and cancel_event.is_set()):
            try:
                item = task_queue.get_nowait()
            except queue.Empty:
                await _emit(f"[线程-{thread_id}] 🔚 队列为空，线程退出")
                break
            novel = item["novel"]
            ch_idx = item["index"]
            ch_total = item["total"]
            item_novel_name = (getattr(novel, "novel_name", None) or novel_name or "").strip()
            ch_name = novel.chapter_names if novel.chapter_names else f"章节{novel.id}"
            await _emit(f"[线程-{thread_id}] 📋 领取任务: 第 {ch_idx}/{ch_total} 章 - [{item_novel_name}] {ch_name}")
            fatal_stop = False
            try:
                parsed = await _prepare_chapter(novel)
                if cancel_event is not None and cancel_event.is_set():
                    res = {
                        "success": False, "chapter_index": ch_idx, "chapter": ch_name,
                        "novel_id": novel.id, "thread_id": thread_id, "cancelled": True,
                    }
                    await _handle_result(res, novel)
                    break
                await _emit(f"[线程-{thread_id}] 🔊 正在生成音频: 第 {ch_idx}/{ch_total} 章 - [{item_novel_name}] {ch_name}")
                ch_stats: Dict[str, Any] = {}
                flag = await generate_chapter_audio(
                    parsed, base_role_list, item_novel_name, novel.id, base_server,
                    cancel_event=cancel_event, stats=ch_stats,
                )
                cancelled = bool(cancel_event is not None and cancel_event.is_set())
                fatal_err = ch_stats.get("fatal_error")
                if fatal_err:
                    fatal_stop = True
                if flag and not cancelled:
                    await _emit(f"[线程-{thread_id}] ✅ 完成: 第 {ch_idx}/{ch_total} 章 - {ch_name}")
                elif cancelled:
                    await _emit(f"[线程-{thread_id}] ⏹️ 已取消: 第 {ch_idx}/{ch_total} 章 - {ch_name}")
                else:
                    await _emit(f"[线程-{thread_id}] ❌ 失败: 第 {ch_idx}/{ch_total} 章 - {ch_name}")
                res = {
                    "success": bool(flag and not cancelled),
                    "chapter_index": ch_idx,
                    "chapter": ch_name,
                    "novel_id": novel.id,
                    "thread_id": thread_id,
                    "cancelled": cancelled,
                    "fatal": fatal_stop,
                    "error": fatal_err,
                }
            except Exception as exc:
                fatal_stop = _is_fatal_worker_error(exc)
                await _emit(f"[线程-{thread_id}] ❌ 出错: 第 {ch_idx}/{ch_total} 章 - {ch_name}, 错误: {exc}")
                log_error(f"[线程-{thread_id}] 出错: {exc}")
                res = {
                    "success": False,
                    "chapter_index": ch_idx,
                    "chapter": ch_name,
                    "novel_id": novel.id,
                    "thread_id": thread_id,
                    "fatal": fatal_stop,
                    "error": str(exc),
                }
            finally:
                task_queue.task_done()
            await _handle_result(res, novel)
            if fatal_stop:
                await _emit(f"[线程-{thread_id}] 🛑 检测到不可恢复错误，停止主进程工作线程以避免后续章节无效失败")
                break

    async def _child_slot_worker(thread_id: int) -> None:
        state = children[thread_id]
        proc = state["proc"]
        req_q = state["req_q"]
        resp_q = state["resp_q"]
        await _emit(f"[线程-{thread_id}] 🟢 正在加载独立 LuxTTS-ONNX 模型进程...")
        ready_msg = await asyncio.to_thread(_wait_queue_item, resp_q, cancel_event, proc)
        if not ready_msg or ready_msg[0] != "ready" or not ready_msg[1]:
            err = ready_msg[2] if ready_msg and len(ready_msg) > 2 else str(ready_msg)
            await _emit(f"[线程-{thread_id}] ❌ 独立模型进程初始化失败，线程退出: {err}")
            return
        await _emit(f"[线程-{thread_id}] ✅ 独立模型进程就绪，开始领取章节任务")

        while not (cancel_event is not None and cancel_event.is_set()):
            if not proc.is_alive():
                await _emit(f"[线程-{thread_id}] 🛑 独立模型进程已退出 (exitcode={proc.exitcode})，线程退出")
                break
            try:
                item = task_queue.get_nowait()
            except queue.Empty:
                await _emit(f"[线程-{thread_id}] 🔚 队列为空，线程退出")
                break
            novel = item["novel"]
            ch_idx = item["index"]
            ch_total = item["total"]
            item_novel_name = (getattr(novel, "novel_name", None) or novel_name or "").strip()
            ch_name = novel.chapter_names if novel.chapter_names else f"章节{novel.id}"
            await _emit(f"[线程-{thread_id}] 📋 领取任务: 第 {ch_idx}/{ch_total} 章 - [{item_novel_name}] {ch_name}")
            worker_broken = False
            try:
                parsed = await _prepare_chapter(novel)
                if cancel_event is not None and cancel_event.is_set():
                    res = {
                        "success": False, "chapter_index": ch_idx, "chapter": ch_name,
                        "novel_id": novel.id, "thread_id": thread_id, "cancelled": True,
                    }
                    await _handle_result(res, novel)
                    break
                await _emit(f"[线程-{thread_id}] 🔊 正在生成音频: 第 {ch_idx}/{ch_total} 章 - [{item_novel_name}] {ch_name}")
                req_q.put((ch_idx, ch_total, novel.id, item_novel_name, ch_name, parsed))
                done_msg = await asyncio.to_thread(_wait_queue_item, resp_q, cancel_event, proc)
                if done_msg is None:
                    res = {
                        "success": False, "chapter_index": ch_idx, "chapter": ch_name,
                        "novel_id": novel.id, "thread_id": thread_id, "cancelled": True,
                    }
                elif done_msg[0] == "done":
                    res = done_msg[1]
                    if res.get("fatal"):
                        worker_broken = True
                    if res.get("success"):
                        await _emit(f"[线程-{thread_id}] ✅ 完成: 第 {ch_idx}/{ch_total} 章 - {ch_name}")
                    elif res.get("cancelled"):
                        await _emit(f"[线程-{thread_id}] ⏹️ 已取消: 第 {ch_idx}/{ch_total} 章 - {ch_name}")
                    else:
                        await _emit(f"[线程-{thread_id}] ❌ 失败: 第 {ch_idx}/{ch_total} 章 - {ch_name}")
                else:
                    err = done_msg[1] if len(done_msg) > 1 else "未知进程错误"
                    worker_broken = True
                    await _emit(f"[线程-{thread_id}] ❌ 子进程异常: {err}")
                    res = {
                        "success": False, "chapter_index": ch_idx, "chapter": ch_name,
                        "novel_id": novel.id, "thread_id": thread_id, "error": err, "fatal": True,
                    }
            except Exception as exc:
                worker_broken = _is_fatal_worker_error(exc)
                await _emit(f"[线程-{thread_id}] ❌ 出错: 第 {ch_idx}/{ch_total} 章 - {ch_name}, 错误: {exc}")
                res = {
                    "success": False, "chapter_index": ch_idx, "chapter": ch_name,
                    "novel_id": novel.id, "thread_id": thread_id, "error": str(exc), "fatal": worker_broken,
                }
            finally:
                task_queue.task_done()
            await _handle_result(res, novel)
            if worker_broken or not proc.is_alive():
                await _emit(f"[线程-{thread_id}] 🛑 独立模型进程已停止，退出工作线程（剩余章节交由其他存活线程处理）")
                break

    try:
        workers = []
        if main_slot_id is not None:
            workers.append(_main_slot_worker(main_slot_id))
        for wid in child_slot_ids:
            workers.append(_child_slot_worker(wid))
        await asyncio.gather(*workers)
    finally:
        if mp_cancel_event is not None and cancel_event is not None and cancel_event.is_set():
            mp_cancel_event.set()
        for state in children.values():
            try:
                state["req_q"].put_nowait(None)
            except Exception:
                pass
        for state in children.values():
            proc = state["proc"]
            await asyncio.to_thread(proc.join, 8.0)
            if proc.is_alive():
                proc.terminate()
                await asyncio.to_thread(proc.join, 2.0)
        if drainer_task is not None:
            stop_drainer.set()
            await drainer_task

    unprocessed = task_queue.qsize()
    aborted = bool(unprocessed > 0 and not (cancel_event is not None and cancel_event.is_set()))
    if aborted:
        await _emit(f"❌ 所有并发工作线程已提前退出，剩余 {unprocessed} 个章节保留为待生成状态")

    return {
        "success_count": success_count,
        "fail_count": fail_count,
        "completed_chapters": completed_chapters,
        "active_models": active_models,
        "aborted": aborted,
    }


if __name__ == '__main__':
    # folder_path = './audios'
    # role_name_list = get_folders(folder_path)
    # for role_name in role_name_list:
    #     with open(f"{folder_path}/{role_name}/gender.txt", "r", encoding="utf-8") as f:
    #         role_gender = f.read()
    #     with open(f"{folder_path}/{role_name}/text.txt", "r", encoding="utf-8") as f:
    #         audio_text = f.read()
    #     audio_path = ROOT_DIR / f"audios/{role_name}/audio.wav"
    #     audio_uri = f"{role_name}/audio.wav"
    #     old_role = RoleAudio.get_or_none(RoleAudio.role_name == role_name)
    #     # 如果角色不存在，则添加角色
    #     if old_role is None:
    #         print(f"扫描到当前角色名 {role_name} 不在数据表中，添加数据：")
    result = extract_dialogue_and_narration("“去东山游玩？”孟川眉头一凝，说道，“东山太远了，去一趟怕是要在东山过夜了，等明日才能回来。”")
    print(result)
    # text = '359%，5+3=8，9/2=4，7*6=42，100%，abc123#@…《测试》__~$3333%^&*()_<>/\{}·`！盛元瑶：「」'
    # print(convert_text(text))
    pass

