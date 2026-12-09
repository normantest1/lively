import re
import threading
import os
import gc
from pathlib import Path

from pydub import AudioSegment
from pydub.silence import detect_nonsilent
import numpy as np
import soundfile as sf

from bean.beans import RoleAudio, Role
from utils.config import load_config
from logger import log, log_error
from luxtts_voice_api.luxtts_voice import LuxTTSONNX
config_path = Path(__file__).resolve().parent / "config/lively_config.json"
ROOT_DIR = Path(__file__).resolve().parent

import json
import os
from bean.beans import Novel, NovelName, get_db, Role

import concurrent.futures
from typing import List, Dict, Optional, Callable
import asyncio
import time
import traceback
import queue
remove_silence_lock = threading.Lock()

# ====================== LuxTTS-ONNX（DirectML / AMD 显卡）相关配置 ======================
# 模型目录：默认与本工程一起放在 luxtts_voice_api/models 下
LUXTTS_MODEL_DIR = ROOT_DIR / "luxtts_voice_api" / "models"
# 默认推理设备："dml" = DirectML（AMD RX 9070 XT 等 DX12 显卡）；"cpu" 仅用于兼容
LUXTTS_DEVICE = os.environ.get("LUXTTS_DEVICE", "dml")
# 参考音频最多取前 20 秒（LuxTTS 单次编码上限，超过部分会被自动截断）
REF_AUDIO_DURATION = 20.0
# 参考音频音量归一化目标
REF_TARGET_RMS = 0.01
# 合成输出音量归一化目标（模型把参考音频的音量带到输出上，靠它做第一次对齐）
SYNTH_TARGET_RMS = 0.1
# 每句话输出后的响度归一化目标（“有声帧”的 RMS）：统一旁白/对白/长短句的实际音量
SYNTH_OUTPUT_RMS = 0.10
# 归一化后的峰值上限，避免削波
SYNTH_PEAK_LIMIT = 0.98
# 归一化增益的上下限，避免把气声/杂音放得过大、或把正常句压得过小
SYNTH_GAIN_MIN = 0.5
SYNTH_GAIN_MAX = 2.5
# ONNX Runtime 的 DirectML 会话在多线程下并发推理不安全，这里统一串行化
TTS_INFER_LOCK = threading.RLock()


def create_luxtts_model(model_dir=None, device: Optional[str] = None, verbose: bool = True) -> LuxTTSONNX:
    """创建 LuxTTS-ONNX 模型实例（默认走 DirectML GPU，适配 AMD 显卡）。

    :param model_dir: 模型目录，默认 ./luxtts_voice_api/models
    :param device: 推理设备，默认取环境变量 LUXTTS_DEVICE，未设置时用 "dml"（DirectML GPU）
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
        verbose=verbose,
    )
    log(f"LuxTTS-ONNX 模型已加载 | 模型目录={resolved_dir} | 设备={tts.device} | "
        f"执行后端={tts.active_providers} | 输出采样率={tts.out_sr}Hz")
    return tts


def close_luxtts_model(lux_tts) -> None:
    """释放 LuxTTS-ONNX 模型占用的显存（DirectML 会话靠释放引用回收）。"""
    if lux_tts is None:
        return
    with TTS_INFER_LOCK:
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
    """把一个角色的参考音频编码成 LuxTTS 音色（voice prompt）。"""
    audio_path = resolve_role_audio_path(role_audio)
    if not audio_path or not os.path.isfile(audio_path):
        raise FileNotFoundError(f"角色音频文件不存在: role={getattr(role_audio, 'role_name', '?')}, path={audio_path}")
    prompt_text = get_prompt_text(role_audio)
    if not prompt_text:
        raise ValueError(f"角色参考文本为空，无法编码: role={getattr(role_audio, 'role_name', '?')}")
    with TTS_INFER_LOCK:
        return lux_tts.encode_voice(
            audio_path,
            text=prompt_text,
            duration=duration,
            target_rms=target_rms,
        )


def active_rms(wav: np.ndarray, sr: int = 24000, frame_ms: float = 20.0) -> float:
    """计算“有声部分”的 RMS：先按帧算能量，丢掉静音帧，避免停顿把平均值拉低。"""
    if wav is None or len(wav) == 0:
        return 0.0
    frame = max(1, int(sr * frame_ms / 1000))
    n = len(wav) // frame
    if n <= 0:
        return float(np.sqrt(np.mean(np.square(wav))))
    frame_rms = np.sqrt(np.mean(np.square(wav[: n * frame].reshape(n, frame)), axis=1))
    threshold = max(1e-4, 0.05 * float(frame_rms.max()))
    voiced = frame_rms[frame_rms >= threshold]
    if len(voiced) == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(voiced))))


def normalize_speech_loudness(wav: np.ndarray, sr: int = 24000,
                              target_rms: float = SYNTH_OUTPUT_RMS,
                              peak_limit: float = SYNTH_PEAK_LIMIT,
                              gain_min: float = SYNTH_GAIN_MIN,
                              gain_max: float = SYNTH_GAIN_MAX) -> np.ndarray:
    """把一句话的响度归一到统一目标，并做峰值限制。

    为什么需要：LuxTTS-ONNX 每句话的输出电平会随文本长短/内容浮动，
    参考音频音量也会被带到输出上（模型只在参考音量 < target_rms 时按比例衰减）。
    直接拼接会出现“同一本书里某几句明显小声”，这里按“有声帧 RMS”统一到同一响度。
    """
    if wav is None or len(wav) == 0:
        return wav
    wav = np.asarray(wav, dtype=np.float32).reshape(-1)
    rms = active_rms(wav, sr)
    if rms <= 1e-6:
        return wav
    gain = float(np.clip(target_rms / rms, gain_min, gain_max))
    out = wav * gain
    peak = float(np.max(np.abs(out))) if len(out) else 0.0
    if peak > peak_limit and peak > 0:
        out = out * (peak_limit / peak)
    return out.astype(np.float32)


def synthesize_speech(lux_tts, text: str, voice: Dict, num_steps: int, t_shift: float = 0.9,
                      speed: float = 1.0, guidance_scale: float = 3.0,
                      target_rms: float = SYNTH_TARGET_RMS) -> np.ndarray:
    """调用 LuxTTS-ONNX 合成一句话，返回 24kHz float32 单声道波形。

    DirectML 会话并发推理不安全，这里用全局锁串行化。
    合成后按“有声帧 RMS”统一响度（可在 config 里用 loudness_normalize / output_rms_target 调整）。
    """
    if not text or not str(text).strip():
        return np.zeros(0, dtype=np.float32)
    with TTS_INFER_LOCK:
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

        # 获取对应小说的旁白的声音
        narration_role = Role.select().where(
            (Role.novel_name == novel_name)&
            (Role.role_name == "旁白")
        ).get_or_none()

        # 再次检查是否被取消
        if cancel_event and cancel_event.is_set():
            log(f"⚠️ 章节生成任务被取消 (novel_name={novel_name}, novel_id={novel_id}, 阶段：获取旁白)")
            return False

        log(f"🎬 开始生成章节音频: {novel_name}, {novel_id}, 共 {len(chapter_role_list)} 句")

        narration_role_audio = RoleAudio.select().where(
            RoleAudio.role_name == narration_role.bind_audio_name
        ).get_or_none()
        # 获取旁白音色：参考音频 + 参考音频对应的文字 -> LuxTTS voice prompt
        narration_encode_start = time.time()
        narration_voice = await asyncio.to_thread(encode_role_voice, lux_tts, narration_role_audio)
        narration_encode_seconds = time.time() - narration_encode_start
        log(f"旁白音色已编码：小说角色={narration_role.role_name}，音频角色={narration_role_audio.role_name}，"
            f"用时={narration_encode_seconds:.2f}s")
        chapter_name = "-".join(chapter_role_list[0].get('text').strip().split())

        save_chapter_file_path = save_chapter_audio_path / f"{novel_id}-{chapter_name}.wav"

        generate_chapter_audio_duration = 0
        generate_chapter_audio_time = 0
        t_shift = 0.9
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
            temp_save_wav_file_path = temp_path / f"{chapter_name}-{index}.wav"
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
                wav = synthesize_speech(lux_tts, chapter_text, narration_voice,
                                        num_steps=num_steps, t_shift=t_shift, speed=speed)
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
                if role_voice is None:
                    print(f"找不到音频角色：{role_name}，正在加载音频角色")
                    log(f"找不到音频角色：{role_name}，正在加载音频角色")
                    role_audio_data = RoleAudio.get(role_name=chapter_role.get("bind_role_audio_name"))
                    role_encode_start = time.time()
                    role_voice = await asyncio.to_thread(encode_role_voice, lux_tts, role_audio_data)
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
                        wav = synthesize_speech(lux_tts, result_text, role_voice,
                                                num_steps=num_steps, t_shift=t_shift, speed=speed)
                    else:
                        print("是旁白的语句")
                        wav = synthesize_speech(lux_tts, result_text, narration_voice,
                                                num_steps=num_steps, t_shift=t_shift, speed=speed)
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

