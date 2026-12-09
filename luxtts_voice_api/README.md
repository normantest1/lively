# luxtts_voice —— LuxTTS-ONNX 语音克隆 Python 接口包

**零样本语音克隆**：给一段参考音频 + 这段音频的文字 + 想说的话，就能用参考音频的音色说出任意中文/英文。
纯 `onnxruntime + numpy` 推理，**不需要 PyTorch / CUDA**；N 卡 A 卡 I 卡在 Windows 上都走 **DirectML GPU**。

> 本包是**纯 Python 接口**（没有命令行），也**不做 ASR 自动识别**：
> 参考音频对应的文字由你传入 —— 启动更快、依赖更少、发音更准。
> 实测（AMD RX 9070 XT，DirectML）：**8 步采样合成 26 秒语音约 1.03 秒，RTF≈0.04（约 25 倍实时）**。

---

## 1. 快速开始

```powershell
# 1) 安装依赖（Windows，Python 3.10~3.12）
pip install -r requirements.txt
# 英文合成需要 espeak-ng（中文不用装）：
pip install piper_phonemize -f https://k2-fsa.github.io/icefall/piper_phonemize.html
```

```python
from luxtts_voice import LuxTTSONNX

# 加载模型（默认 ./models，device="dml" 走 DirectML GPU）
tts = LuxTTSONNX()

# 参考音频 + 这段音频对应的文字（必须传）
voice = tts.encode_voice(
    "refs/ref_zh.wav",
    text="大家好，我是人工智能语音助手。今天天气很好，我们一起去公园散步吧。",
)

# 合成并保存（4 步采样，快）
tts.synthesize_to_file("你好，这是用 Python 接口调用的语音克隆。", voice, "output/demo.wav")

# 也可以直接拿 numpy 波形（24kHz float32）
wav = tts.synthesize("今天的天气真不错。", voice, num_steps=8)
```

也可以一条调用搞定：

```python
tts.clone_to_file(
    "refs/ref_zh.wav",
    ref_text="大家好，我是人工智能语音助手。今天天气很好，我们一起去公园散步吧。",
    text="这句话会用参考音频的音色说出来。",
    out_path="output/hello.wav",
)
```

完整示例见 `example.py`，速度测试见 `benchmark.py`（都是直接 `python xxx.py` 运行，不需要参数）。

---

## 2. 包内容

```
luxtts_voice_api/
├── luxtts_voice.py        # 接口主文件（全部逻辑在这里）
├── example.py             # 使用示例：中文/英文/音色缓存/长文本
├── benchmark.py           # RTF 速度基准
├── requirements.txt
├── README.md
├── models/                # ← 所需模型（与代码一起打包）
│   ├── text_encoder.onnx  #   17 MB  文本编码 + 时长预测
│   ├── fm_decoder.onnx    #  455 MB  4 步蒸馏 Flow-Matching 解码器
│   ├── vocos.onnx         #   52 MB  声码器（输出频谱系数，ISTFT 在 numpy 里做）
│   ├── tokens.txt         #   音素表（拼音 + IPA）
│   └── config.json        #   模型结构参数（备查）
└── refs/                  # 示例参考音频（中文女声 / 英文女声）
    ├── ref_zh.wav
    └── ref_en.wav
```

`models/` 必须和 `luxtts_voice.py` 放在一起（默认路径是脚本同级的 `models/`；
也可以 `LuxTTSONNX(model_dir="你的模型目录")`）。

---

## 3. API 参考

### `LuxTTSONNX(model_dir=None, device="dml", dml_device="auto", threads=0, verbose=True)`

| 参数 | 默认 | 说明 |
|---|---|---|
| `model_dir` | `./models` | 模型目录 |
| `device` | `"dml"` | `"dml"`=DirectML GPU；`"cpu"`=CPU；`"auto"`=有 GPU 用 GPU；`"cuda"`=其他 EP |
| `dml_device` | `"auto"` | DirectML 显卡序号；`auto` 自动测速选最快（多显卡时有用） |
| `threads` | `0` | CPU 线程数（仅 `device="cpu"` 有效），0=自动 |
| `verbose` | `True` | 是否打印日志 |

> 默认就是 GPU：如果 DirectML 不可用会**直接报错**，不会偷偷退回 CPU。

### `encode_voice(audio, text, duration=0.0, target_rms=0.01, sr=None) -> dict`

把"参考音频 + 它的文字"编码成音色 prompt。

| 参数 | 说明 |
|---|---|
| `audio` | 参考音频路径（wav/mp3/flac...）或 numpy 波形（此时用 `sr` 指定采样率） |
| `text` | **参考音频对应的文字（必填）** |
| `duration` | 最多使用参考音频的前多少秒，0=整段（超过 20 秒自动截前 20 秒） |
| `target_rms` | 参考音频音量归一化目标，默认 0.01 |

返回的 `voice` 是个 dict，可直接给 `synthesize`，也可以存盘。

### `synthesize(text, voice, num_steps=4, t_shift=0.9, guidance_scale=3.0, speed=1.0, target_rms=0.1, seed=42, out_sr=0, verbose=None) -> np.ndarray`

| 参数 | 默认 | 说明 |
|---|---|---|
| `text` | — | 要合成的话（中文 / 英文 / 中英混排） |
| `voice` | — | `encode_voice()` 或 `load_voice()` 的返回值 |
| `num_steps` | `4` | ODE 采样步数。蒸馏模型 4 步即可；8 步音质略好、慢约 1.9 倍 |
| `t_shift` | `0.9` | 时间步偏移，越大音质越好但更容易读错（常用 0.5~0.9） |
| `guidance_scale` | `3.0` | 引导强度，3.0 是训练配置 |
| `speed` | `1.0` | 语速，1.0 = 与参考音频一致；>1 更快 |
| `seed` | `42` | 随机种子，固定可复现 |
| `out_sr` | `0` | 0=声码器原生 24kHz；可传 48000 上采样 |

返回 `float32` 单声道 numpy 数组（长度 = 时长 × 采样率）。

### `synthesize_to_file(text, voice, out_path, out_sr=0, **kwargs) -> str`

同上，直接保存 wav，返回文件路径。

### `save_voice(voice, path)` / `load_voice(path)`

把音色存成 `.npz`（几 MB），下次直接 `load_voice` 复用，省掉参考音频编码（约 0.1~0.3 秒）。

### `synthesize_long(text, voice, max_chars=0, cross_fade=0.05, out_sr=0, **kwargs)`

长文本合成。默认 `max_chars=0`=自动：单次撑得下就整段合成，超过 DirectML 单次上限（约 31 秒）
才自动按标点分段、交叉淡化拼接。`max_chars>0` 可强制每段字数。

### `predict_frames(text, voice, speed=1.0) -> int`

预估一句话会生成多少帧声学特征（1 帧 ≈ 10.7 ms），可用来提前估时长/决定是否分段。

### `clone_to_file(ref_audio, ref_text, text, out_path, ref_sr=None, **kwargs) -> str`

`encode_voice` + `synthesize_to_file` 的快捷方式。

### 工具函数

`load_audio(path)` / `save_audio(path, wav, sr)` / `resample_audio(wav, sr_in, sr_out)`。

---

## 4. 性能（AMD RX 9070 XT + Ryzen，Windows 11，DirectML GPU）

`benchmark.py` 实测（预热后取平均，音频 24kHz）：

| 场景 | 音频 | 平均耗时 | RTF | 倍实时 |
|---|---|---|---|---|
| **26 秒语音，8 步，同长度重复** | 25.87 s | **1.03 s** | **0.0397** | **25.2×** |
| 26 秒语音，4 步，同长度重复 | 25.87 s | 0.53 s | 0.0205 | 48.7× |
| 混合长度（5/10/16/26 秒各一句，8 步） | 113.8 s | 10.0 s | 0.0878 | 11.4× |

8 步时各阶段耗时（26 秒音频）：文本编码 0.01 s、**8 步 ODE 0.98 s**、声码器 0.04 s。

不同长度、8 步的吞吐（每次单句、同长度先预热）：

| 音频长度 | 平均耗时 | RTF | 倍实时 |
|---|---|---|---|
| ≈5 s | 1.13 s | 0.22 | 4.5× |
| ≈10 s | 1.20 s | 0.12 | 8.4× |
| ≈16 s | 1.43 s | 0.089 | 11.3× |
| ≈26 s | 1.02 s | 0.040 | 25.3× |

> **为什么短句的 RTF 更高？** 这是 ONNX Runtime + DirectML 的已知特性：
> 会话对每种**新的输入长度**都要重新编译一次算子图，并且只有会话里的"第一个长度"能稳定走快路径；
> 每步固定开销约 0.1 秒，所以两三秒的短句被固定开销拖累，26 秒这种长句反而摊薄了开销。
> 如果业务里句子长度接近，按长度分批连续合成就能接近 25× 实时。
>
> 4 步 vs 8 步：8 步比 4 步慢约 1.9 倍（不是 2 倍，文本编码/声码器是固定开销）。

---

## 5. 使用建议 / 常见问题

* **GPU 必需吗？** 默认 `device="dml"`，需要 `pip install onnxruntime-directml` 和较新的显卡驱动
  （AMD Adrenalin 22.6+）。只有 CPU 时可以 `LuxTTSONNX(device="cpu")`，速度约慢 10 倍。
* **只装 `onnxruntime-directml`，不要同时装 `onnxruntime`**（两个包提供同名模块会互相覆盖，
  装错就没有 `DmlExecutionProvider`，只剩 CPU）。
* **参考音频怎么准备？** 3~15 秒、安静、无背景音乐/人声的单人语音；`text` 要写**这段音频的真实内容**
  （文字准不准直接影响克隆出来的发音）。参考音频可以用 wav/mp3/flac，会自动重采样到 24kHz。
* **输出为什么是 24kHz？** 包里带的声码器是 24kHz 版本（LuxTTS 官方的 48kHz 双路声码器不在这个包里）。
  需要 48kHz 文件可以 `out_sr=48000` 上采样；如果你有官方 48k 双路 vocos ONNX，
  把文件命名为 `vocos.onnx` 放进 `models/` 即可自动启用 48kHz。
* **合成文本多长合适？** 单次 ≤ 约 30 秒（约 110 个汉字）最稳；更长的用 `synthesize_long()`
  或直接 `synthesize()`（会自动分段）。超过 36 秒单次会触发 DirectML 报错，代码已自动规避。
* **中英混排**：支持（如"AMD 显卡""LuxTTS 模型"）。英文需要装 `piper_phonemize`。
* 想复现论文式的 4 步蒸馏效果就保持 `num_steps=4`；想要更干净可以 `num_steps=8`。

---

## 6. 许可与致谢

* 模型权重：[YatharthS/LuxTTS](https://huggingface.co/YatharthS/LuxTTS)（Apache-2.0）
* 架构：[k2-fsa/ZipVoice](https://github.com/k2-fsa/ZipVoice)（Apache-2.0, Xiaomi Corp.）
* 声码器：[Vocos](https://github.com/gemelo-ai/vocos)（MIT）
* 音素化：jieba / pypinyin / piper_phonemize（espeak-ng）
* 推理：ONNX Runtime + DirectML

本包代码仅做推理接线，遵循上述项目的开源许可证。
