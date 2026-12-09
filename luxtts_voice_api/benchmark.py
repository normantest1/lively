# -*- coding: utf-8 -*-
"""
RTF 速度基准（直接运行：python benchmark.py）

测三种情况（默认 8 步 / 4 步对比）：
  A. 固定长度重复合成（同一句话反复说）—— DirectML 形状缓存命中，最快
  B. 混合长度（真实使用场景：每句话长度都不同）—— 每次新长度都要重新编译，稍慢
  C. 不同文本长度明细

RTF = 生成耗时 / 音频时长，越小越快（<1 表示比实时快；0.04 表示约 25 倍实时）。
"""

import json
import statistics
import time

import numpy as np

from luxtts_voice import LuxTTSONNX, SAMPLE_RATE, HOP_LENGTH

REF_TEXT = "大家好，我是人工智能语音助手。今天天气很好，我们一起去公园散步吧。"
POOL = (
    "人工智能的发展速度令人惊叹。从最早的简单规则系统，到今天的大规模深度神经网络，"
    "语音合成技术已经走过了几十年的历程。现在只需要几秒钟的参考音频，"
    "就能克隆出一个人的声音，并且让它说出任何你想要的文字。"
    "这项技术可以用于有声读物、虚拟主播、无障碍辅助等许多领域。"
)


def pick_text(tts, voice, target_sec, start=0):
    """从 POOL 里截一段，使时长预测最接近 target_sec。"""
    target_frames = target_sec * SAMPLE_RATE / HOP_LENGTH
    best, best_err = POOL[start:], float("inf")
    for n in range(max(15, start + 15), len(POOL) + 1):
        cand = POOL[start:n]
        err = abs(tts.predict_frames(cand, voice) - target_frames)
        if err < best_err:
            best, best_err = cand, err
    return best


def bench(fn, repeat=5, warmup=1):
    for _ in range(warmup):
        fn()
    times = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        out = fn()
        times.append(time.perf_counter() - t0)
    return times, out


def main():
    tts = LuxTTSONNX(verbose=True)
    print(f"\nEP = {tts.active_providers}\n")
    voice = tts.encode_voice("refs/ref_zh.wav", text=REF_TEXT)
    results = []

    # ------------------------------------------------------------------
    print("=" * 84)
    print("A. 固定长度重复：约 26 秒语音，4 步 vs 8 步（5 次重复）")
    print("=" * 84)
    text26 = pick_text(tts, voice, 26.0)
    for steps in (4, 8):
        fn = lambda: tts.synthesize(text26, voice, num_steps=steps, seed=42, verbose=False)
        times, wav = bench(fn)
        dur = len(wav) / tts.out_sr
        mean = statistics.mean(times)
        results.append({"case": f"A_固定26s_{steps}步", "audio_s": round(dur, 2),
                        "mean_s": round(mean, 3), "rtf": round(mean / dur, 4),
                        "speedup": round(dur / mean, 1)})
        print(f"  {steps} 步: 音频 {dur:.2f}s | 平均 {mean:.3f}s (最快 {min(times):.3f}s) | "
              f"RTF={mean / dur:.4f} | {dur / mean:.1f} 倍实时")
        tts.synthesize_to_file(text26, voice, f"output/bench_26s_{steps}steps.wav",
                               num_steps=steps, seed=42, verbose=False)

    print("\n  —— 8 步各阶段耗时 ——")
    tts.synthesize(text26, voice, num_steps=8, seed=42, verbose=True)

    # ------------------------------------------------------------------
    print("\n" + "=" * 84)
    print("B. 混合长度（真实场景：每句话长度都不同，8 步，2 轮循环）")
    print("=" * 84)
    texts = [pick_text(tts, voice, target, start=i * 5)
             for i, target in enumerate((5.0, 10.0, 16.0, 26.0))]
    mixed = []
    for rnd in range(2):
        for i, t in enumerate(texts):
            t0 = time.perf_counter()
            wav = tts.synthesize(t, voice, num_steps=8, seed=42, verbose=False)
            dt = time.perf_counter() - t0
            dur = len(wav) / tts.out_sr
            mixed.append((dt, dur))
            print(f"  第{rnd + 1}轮 [{i + 1}/{len(texts)}]: 音频 {dur:5.2f}s | {dt:.3f}s | "
                  f"RTF={dt / dur:.4f}")
    total_dt = sum(a for a, _ in mixed)
    total_dur = sum(b for _, b in mixed)
    results.append({"case": "B_混合长度_8步", "audio_s": round(total_dur, 2),
                    "mean_s": round(total_dt, 3), "rtf": round(total_dt / total_dur, 4),
                    "speedup": round(total_dur / total_dt, 1)})
    print(f"  合计: {total_dur:.2f}s 音频 / {total_dt:.2f}s | "
          f"RTF={total_dt / total_dur:.4f} | {total_dur / total_dt:.1f} 倍实时")

    # ------------------------------------------------------------------
    print("\n" + "=" * 84)
    print("C. 不同长度明细（8 步，单次整段，同一长度先预热）")
    print("=" * 84)
    for target in (5.0, 10.0, 16.0, 26.0):
        t = pick_text(tts, voice, target)
        fn = lambda: tts.synthesize(t, voice, num_steps=8, seed=42, verbose=False)
        times, wav = bench(fn, repeat=3)
        dur = len(wav) / tts.out_sr
        mean = statistics.mean(times)
        results.append({"case": f"C_约{target:.0f}s_8步", "audio_s": round(dur, 2),
                        "mean_s": round(mean, 3), "rtf": round(mean / dur, 4),
                        "speedup": round(dur / mean, 1)})
        print(f"  目标 {target:4.0f}s -> 实际 {dur:5.2f}s | 平均 {mean:.3f}s | "
              f"RTF={mean / dur:.4f} | {dur / mean:.1f} 倍实时")

    # ------------------------------------------------------------------
    print("\n" + "=" * 84)
    print("汇总（GPU: DirectML）")
    print("=" * 84)
    print(f"{'场景':<22s}{'音频':>8s}{'耗时':>9s}{'RTF':>9s}{'倍实时':>9s}")
    for r in results:
        print(f"{r['case']:<22s}{r['audio_s']:>7.2f}s{r['mean_s']:>8.3f}s"
              f"{r['rtf']:>9.4f}{r['speedup']:>8.1f}x")
    print("\n说明：DirectML 对每种新输入长度需要编译一次算子图（首次约 +0.2~0.4s），"
          "并且 ORT-DML 只有会话里的\"第一个\"长度能走最快路径；因此 B 的混合长度场景比 A 慢。")
    print("如果把文本按长度分批、同类长度连续合成，就能接近 A 的 RTF。")

    with open("output/benchmark_result.json", "w", encoding="utf-8") as f:
        json.dump({"providers": tts.active_providers, "results": results}, f,
                  ensure_ascii=False, indent=2)
    print("结果已保存 output/benchmark_result.json")


if __name__ == "__main__":
    main()
