# lively-luxtts-amd

　　这是一个小说音频生成软件。它能分解 txt 小说的章节，根据不同的角色，生成不同音色的音频。

　　本分支（`lively-luxtts-amd`）把 TTS 后端整体替换成 **LuxTTS-ONNX（`luxtts_voice_api`）**：
纯 `onnxruntime + numpy` 推理，**不需要 PyTorch / CUDA**，AMD / NVIDIA / Intel 显卡在 Windows 上统一走
**DirectML GPU**。实测显卡为 **AMD RX 9070 XT**，8 步采样合成 26 秒语音约 1.03 秒，RTF≈0.04（约 25 倍实时）。

![管理界面](https://github.com/normantest1/lively/blob/325c914f2b0886e672b94f76964871015d601389/asset/lively%E6%BC%94%E7%A4%BA.gif)

# 如何使用它

本项目可以在 linux/windows 下运行

> python >= 3.10（推荐 3.12）
>
> onnxruntime-directml >= 1.20（**不要**同时安装 `onnxruntime`，两个包会互相覆盖）
>
> 显卡：支持 DX12 的 AMD / NVIDIA / Intel 显卡（AMD RX 9070 XT 已实测）

1. 克隆项目

```shell
#克隆本项目
git clone https://github.com/normantest1/lively.git
#进入目录
cd lively
```

2. 创建虚拟环境并安装依赖

```shell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
# 英文合成需要 espeak-ng 音素化（纯中文不需要装）
pip install piper_phonemize -f https://k2-fsa.github.io/icefall/piper_phonemize.html
```

3. 确认模型文件

　　本分支的 TTS 模型（`luxtts_voice_api/models/`，约 550MB）随代码包分发，**不进 git**。
　　如果目录里没有模型，把 `luxtts_voice_api.zip` 里的 `models/` 解压到项目根目录即可，最终结构：

```
luxtts_voice_api/
├── luxtts_voice.py        # 接口主文件
├── __init__.py
├── models/
│   ├── text_encoder.onnx  #  17 MB  文本编码 + 时长预测
│   ├── fm_decoder.onnx    #  455 MB 4 步蒸馏 Flow-Matching 解码器
│   ├── vocos.onnx         #  52 MB  24kHz 声码器
│   ├── tokens.txt         #  音素表
│   └── config.json        #  模型结构参数
├── refs/                  # 示例参考音频
├── example.py             # 使用示例
└── benchmark.py           # RTF 速度基准
```

　　默认推理设备是 DirectML GPU（`device="dml"`），可用环境变量 `LUXTTS_DEVICE` 或
`config/lively_config.json` 里的 `tts_device` 覆盖（`cpu` 仅用于兼容，速度约慢 10 倍）。

4. 运行

```shell
python api.py
```

5. 访问

之后访问 http://127.0.0.1:6888

##### 访问后台管理系统后

1. 软件得使用支持 OpenAI API 的 AI 分析文本，所以在设置页面添加大模型的 api_key、model_name 和 base_url
2. 上传小说
3. 在角色音频管理点击刷新
4. 在角色管理为旁白绑定角色音频
5. 使用定时任务解析小说文本
6. 使用定时任务根据解析文本生成音频

##### 自定义角色音频

1. 在 audios 下新添加角色名称的文件夹
2. 将 wav 音频命名成 audio.wav（3~15 秒、安静、单人语音效果最好）
3. 将角色音频的性别写入到 gender.txt 文件内
4. 将角色音频的文本写入到 text.txt 文件内（**必须和音频内容一致**，LuxTTS 用它做音色条件）
5. 后台角色音频管理刷新角色

##### 速度基准（AMD RX 9070 XT + DirectML）

```shell
# benchmark.py / example.py 里用的是相对路径，需要在包目录里运行
cd luxtts_voice_api
python benchmark.py
cd ..
```

##### 生成三章音频的 RTF 详细报告

```shell
python benchmark_chapters.py --list-novels                        # 先看有哪些小说可以测
python benchmark_chapters.py --novel "沧元图" --chapters 3
```

##### 配置项说明（config/lively_config.json）

| 配置项 | 说明 |
|---|---|
| `inference_steps` | ODE 采样步数。LuxTTS 是 4 步蒸馏模型，推荐 `4`；`8` 音质更好但慢约 1.9 倍 |
| `speech_speed` | 语速，`1.0` 与参考音频一致，`>1` 更快 |
| `preload_role_count` | 启动时预加载多少个角色音色 |
| `tts_device` | 推理设备，`dml`（DirectML GPU，默认）/ `cpu` |
| `loudness_normalize` | 是否对每句话做响度归一化（默认 `true`，避免旁白/对白/长短句忽大忽小） |
| `output_rms_target` | 响度归一化目标（“有声帧” RMS，默认 `0.1`，越小整体越轻） |
| `rtf_threshold` | RTF 超过该阈值时触发看门狗重启模型 |
