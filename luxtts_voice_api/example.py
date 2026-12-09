# -*- coding: utf-8 -*-
"""
最小使用示例（纯 Python 接口，直接运行：python example.py）

演示：
  1. 加载模型（默认 DirectML GPU）
  2. 用"参考音频 + 参考音频对应的文字"编码音色
  3. 合成短句 / 保存文件 / 拿到 numpy 波形
  4. 音色缓存（下次直接用，不用重新编码）
  5. 英文音色 + 英文合成
  6. 长文本自动分段合成
"""

from luxtts_voice import LuxTTSONNX, SAMPLE_RATE

# ------------------------------------------------------------------
# 1. 加载模型（默认 ./models，device="dml" 走 DirectML GPU）
#    - device="cpu" 可强制 CPU（仅对比用）
#    - verbose=False 可关闭日志
# ------------------------------------------------------------------
tts = LuxTTSONNX(verbose=True)
print(tts)

# ------------------------------------------------------------------
# 2. 编码参考音色：音频 + **这段音频对应的文字**（必填，本接口不做 ASR）
# ------------------------------------------------------------------
REF_ZH_TEXT = "大家好，我是人工智能语音助手。今天天气很好，我们一起去公园散步吧。"
voice = tts.encode_voice("refs/ref_zh.wav", text=REF_ZH_TEXT)

# ------------------------------------------------------------------
# 3. 合成
# ------------------------------------------------------------------
# 3.1 合成并保存 wav（4 步采样，快）
tts.synthesize_to_file(
    "你好，这是用 Python 接口调用的语音克隆。",
    voice,
    "output/demo_zh_4steps.wav",
    num_steps=4,
)

# 3.2 8 步采样（音质略好），直接拿 numpy 波形
wav = tts.synthesize(
    "今天的天气真不错，我们下午一起去公园散步吧。",
    voice,
    num_steps=8,
    seed=42,
)
print(f"返回波形: shape={wav.shape}, dtype={wav.dtype}, "
      f"时长={len(wav) / tts.out_sr:.2f}s, 采样率={tts.out_sr}Hz")

# 3.3 也可以指定输出 48kHz（内部会重采样）
tts.synthesize_to_file("这句话会保存成 48kHz 的 wav。", voice,
                       "output/demo_zh_48k.wav", out_sr=48000)

# ------------------------------------------------------------------
# 4. 音色缓存：同一个音色反复用，不用每次都编码参考音频
# ------------------------------------------------------------------
tts.save_voice(voice, "output/my_zh_voice.npz")
voice_loaded = tts.load_voice("output/my_zh_voice.npz")
tts.synthesize_to_file("音色缓存加载成功，这样可以省掉参考音频编码的时间。",
                       voice_loaded, "output/demo_zh_cache.wav")

# ------------------------------------------------------------------
# 5. 英文音色（参考音频也要给它对应的英文文字）
# ------------------------------------------------------------------
REF_EN_TEXT = "Hello, this is a quick test of the voice cloning system. The weather is really nice today."
voice_en = tts.encode_voice("refs/ref_en.wav", text=REF_EN_TEXT)
tts.synthesize_to_file(
    "Voice cloning is really impressive. You can use your own voice to say anything you want.",
    voice_en,
    "output/demo_en.wav",
    num_steps=4,
)

# ------------------------------------------------------------------
# 6. 长文本（默认自动：能整段就整段，超过单次上限自动按标点分段）
# ------------------------------------------------------------------
LONG_TEXT = (
    "人工智能的发展速度令人惊叹。从最早的简单规则系统，到今天的深度神经网络，"
    "语音合成技术已经走过了几十年的历程。现在，只需要几秒钟的参考音频，"
    "就能克隆出一个人的声音，并且让它说出任何你想要的文字。"
    "这项技术可以用于有声读物、虚拟主播、无障碍辅助等许多领域。"
)
tts.synthesize_to_file(LONG_TEXT, voice, "output/demo_long.wav", num_steps=4)

print("\n全部完成，输出文件在 output/ 目录下。")
