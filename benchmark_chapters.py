# -*- coding: utf-8 -*-
"""
三章 RTF 实测脚本 —— 完整走 api.py 的合成链路，输出每章 / 每句的详细 RTF 数据。

用法（在项目根目录，数据库 lively_database.db 所在目录执行）：
    python benchmark_chapters.py --novel "小说名" --chapters 3
    python benchmark_chapters.py --novel "小说名" --chapters 3 --steps 8 --speed 1.0
    python benchmark_chapters.py --list-novels          # 列出可测试的小说（有已解析待合成章节）

产出：
    save/<小说名>/<id>-<章节首句>.wav        # 每章合成好的音频
    benchmark_output/rtf_report_<时间>.json   # 原始数据（含每句明细）
    benchmark_output/rtf_report_<时间>.md     # 可直接查看的表格报告
"""

import argparse
import json
import statistics
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from bean.beans import Novel, Role, RoleAudio, get_db  # noqa: E402
from generate_audio import (  # noqa: E402
    SYNTH_T_SHIFT,
    active_k_rms,
    active_rms,
    close_luxtts_model,
    create_luxtts_model,
    generate_chapter_audio,
    load_role_audio,
)
from logger import close_logger, init_logger, log  # noqa: E402
from parse_text import parse_novel_data_bind_role_audio  # noqa: E402
from utils.config import load_config  # noqa: E402

CONFIG_PATH = PROJECT_ROOT / "config" / "lively_config.json"
REPORT_DIR = PROJECT_ROOT / "benchmark_output"


def quantile(values, q):
    """线性插值分位数（不依赖第三方库）。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (len(ordered) - 1) * q
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return float(ordered[low] + (ordered[high] - ordered[low]) * (pos - low))


def summarize_sentences(sentences):
    """统计每句 RTF 的分布信息。"""
    rtfs = [s["rtf"] for s in sentences if s.get("rtf")]
    audio = [s["audio_seconds"] for s in sentences if s.get("audio_seconds")]
    elapsed = [s["elapsed_seconds"] for s in sentences]
    if not rtfs:
        return {}
    slowest = sorted(sentences, key=lambda s: s["elapsed_seconds"], reverse=True)[:10]
    return {
        "count": len(rtfs),
        "rtf_min": round(min(rtfs), 4),
        "rtf_p10": round(quantile(rtfs, 0.10), 4),
        "rtf_p50": round(quantile(rtfs, 0.50), 4),
        "rtf_p90": round(quantile(rtfs, 0.90), 4),
        "rtf_max": round(max(rtfs), 4),
        "rtf_mean": round(statistics.mean(rtfs), 4),
        "audio_seconds_total": round(sum(audio), 3),
        "audio_seconds_mean": round(statistics.mean(audio), 3) if audio else 0.0,
        "audio_seconds_max": round(max(audio), 3) if audio else 0.0,
        "elapsed_seconds_total": round(sum(elapsed), 3),
        "elapsed_seconds_mean": round(statistics.mean(elapsed), 3) if elapsed else 0.0,
        "slowest_sentences": [
            {
                "index": s["index"],
                "chars": s["chars"],
                "audio_seconds": s["audio_seconds"],
                "elapsed_seconds": s["elapsed_seconds"],
                "rtf": s["rtf"],
            }
            for s in slowest
        ],
    }


def _chapter_block_spread_db(data, sr):
    """统计整章 200ms 活跃语音块的 K 加权响度 p95/p5 极差（衡量句内波动）。"""
    from generate_audio import _fft_filter, _get_loudness_filters
    fr = max(1, int(round(sr * 0.02)))
    blk = 10
    _, kw_h = _get_loudness_filters(sr)
    # 分片滤波避免超长整章一次性大 FFT 内存/耗时过高
    chunk_len = sr * 60
    block_vals = []
    for start in range(0, len(data), chunk_len):
        kw = _fft_filter(data[start:start + chunk_len], kw_h)
        nf = len(kw) // fr
        if nf < blk:
            continue
        frms = np.sqrt(np.mean(kw[:nf * fr].reshape(nf, fr) ** 2, axis=1))
        for i in range(nf // blk):
            sub = frms[i * blk:(i + 1) * blk]
            if np.sum(sub > 0.012) >= 7:
                block_vals.append(float(np.sqrt(np.mean(np.square(sub)))))
    if len(block_vals) < 2:
        return 0.0
    p5, p95 = np.percentile(block_vals, [5, 95])
    return round(20.0 * float(np.log10(max(p95, 1e-9) / max(p5, 1e-9))), 2)


def analyze_loudness(wav_path, sentences):
    """按句子时长切分成品音频，统计音量一致性（含未加权 RMS、K 加权主观响度与句内 200ms 极差）。"""
    if not wav_path or not Path(wav_path).is_file():
        return {}
    data, sr = sf.read(wav_path, dtype="float32")
    if len(data.shape) > 1:
        data = np.mean(data, axis=1)
    pos = 0
    rows = []
    for s in sentences:
        n = int(round(float(s.get("audio_seconds") or 0) * sr))
        seg = data[pos:pos + n]
        pos += n
        rows.append({
            "index": s["index"],
            "voice": s.get("bind_audio_name") or "旁白",
            "duration": s.get("audio_seconds"),
            "rms": active_rms(seg, sr),
            "k_rms": active_k_rms(seg, sr),
        })
    rms_values = [r["rms"] for r in rows if r["rms"] > 0]
    k_values = [r["k_rms"] for r in rows if r["k_rms"] > 0]
    if not rms_values:
        return {}
    median = float(np.median(rms_values))
    k_median = float(np.median(k_values)) if k_values else 0.0
    per_voice = {}
    for r in rows:
        per_voice.setdefault(r["voice"], []).append((r["rms"], r["k_rms"]))
    quietest = sorted([r for r in rows if r["k_rms"] > 0], key=lambda r: r["k_rms"])[:5]
    return {
        "rms_median": round(median, 4),
        "rms_min": round(min(rms_values), 4),
        "rms_max": round(max(rms_values), 4),
        "spread_db": round(20 * float(np.log10(max(rms_values) / max(min(rms_values), 1e-9))), 2),
        "k_rms_median": round(k_median, 4),
        "k_rms_min": round(min(k_values), 4) if k_values else 0.0,
        "k_rms_max": round(max(k_values), 4) if k_values else 0.0,
        "k_spread_db": round(20 * float(np.log10(max(k_values) / max(min(k_values), 1e-9))), 2) if k_values else 0.0,
        "block_200ms_p95_p5_db": _chapter_block_spread_db(data, sr),
        "quiet_sentence_count": sum(1 for v in k_values if v < k_median * 0.6),
        "per_voice": {
            k: {
                "sentences": len(v),
                "rms_mean": round(float(np.mean([x[0] for x in v])), 4),
                "k_rms_mean": round(float(np.mean([x[1] for x in v])), 4),
                "relative_to_median": round(float(np.mean([x[1] for x in v])) / max(k_median, 1e-9), 3),
            }
            for k, v in sorted(per_voice.items(), key=lambda kv: -np.mean([x[1] for x in kv[1]]))
        },
        "quietest_sentences": [
            {"index": r["index"], "voice": r["voice"], "duration": r["duration"],
             "rms": round(r["rms"], 4), "k_rms": round(r["k_rms"], 4)}
            for r in quietest
        ],
    }


def pick_novel_chapters(novel_name, chapter_count, start_index):
    """取出待合成（current_state=2）的章节。"""
    query = (
        Novel.select()
        .where(Novel.novel_name == novel_name, Novel.current_state == 2)
        .order_by(Novel.id)
    )
    chapters = list(query)
    if not chapters:
        raise RuntimeError(f"小说 [{novel_name}] 没有已解析待合成（current_state=2）的章节")
    return chapters[start_index:start_index + chapter_count]


def chapter_title(novel):
    """章节名（chapter_names 是 JSON 数组字符串）。"""
    try:
        names = json.loads(novel.chapter_names)
        if isinstance(names, list) and names:
            return str(names[0]).strip()
    except Exception:
        pass
    return novel.chapter_names or f"章节{novel.id}"


async def run(args):
    init_logger()
    Report = {
        "novel": args.novel,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }

    print("=" * 96)
    print(f"🏁 LuxTTS-ONNX 三章 RTF 实测 | 小说：{args.novel} | 章节数：{args.chapters}")
    print("=" * 96)

    # ---------------- 加载模型 ----------------
    print("\n[1/4] 加载 LuxTTS-ONNX 模型（DirectML GPU）...")
    load_start = time.perf_counter()
    tts = create_luxtts_model(device=args.device, verbose=args.verbose)
    model_load_seconds = time.perf_counter() - load_start
    model_info = {
        "model_dir": str(tts.model_dir),
        "device": tts.device,
        "providers": list(tts.active_providers),
        "dml_device_id": getattr(tts, "dml_device_id", None),
        "out_sr": int(tts.out_sr),
        "feat_dim": int(getattr(tts, "feat_dim", 0)),
        "model_load_seconds": round(model_load_seconds, 3),
        "num_steps": args.steps,
        "t_shift": args.t_shift,
        "speed": args.speed,
    }
    Report["model"] = model_info
    print(f"      模型加载耗时 {model_load_seconds:.2f}s | EP={model_info['providers']} | "
          f"DirectML 设备号={model_info['dml_device_id']} | 输出采样率={model_info['out_sr']}Hz")

    # ---------------- 预加载角色音色 ----------------
    print("\n[2/4] 预加载角色音色（参考音频 -> voice prompt）...")
    preload_start = time.perf_counter()
    role_voice_list = await load_role_audio(args.novel, tts)
    preload_seconds = time.perf_counter() - preload_start
    Report["preload"] = {
        "role_count": len(role_voice_list),
        "seconds": round(preload_seconds, 3),
    }
    print(f"      预加载 {len(role_voice_list)} 个角色音色，用时 {preload_seconds:.2f}s")

    # ---------------- 逐章合成 ----------------
    chapters = pick_novel_chapters(args.novel, args.chapters, args.start)
    print(f"\n[3/4] 开始合成 {len(chapters)} 章 ...")

    chapter_reports = []
    overall_t0 = time.perf_counter()
    for idx, novel in enumerate(chapters, 1):
        title = chapter_title(novel)
        print("\n" + "-" * 96)
        print(f"📖 第 {idx}/{len(chapters)} 章：{title} (novel_id={novel.id})")
        print("-" * 96)

        chapter_role_list = parse_novel_data_bind_role_audio(
            novel.section_data_json,
            novel.after_analysis_data_json,
            novel.novel_name,
        )
        stats = {}
        wall_start = time.perf_counter()
        ok = await generate_chapter_audio(
            chapter_role_list,
            role_voice_list,
            args.novel,
            novel.id,
            tts,
            None,
            stats,
        )
        wall_seconds = time.perf_counter() - wall_start

        sentences = stats.get("sentences", [])
        audio_seconds = float(stats.get("chapter_audio_seconds") or 0.0)
        synth_seconds = float(stats.get("chapter_elapsed_seconds") or 0.0)
        encode_seconds = float(stats.get("encode_seconds") or 0.0)
        row = {
            "index": idx,
            "novel_id": novel.id,
            "chapter_title": title,
            "success": bool(ok),
            "paragraph_count": len(chapter_role_list),
            "sentence_count": len(sentences),
            "audio_seconds": round(audio_seconds, 3),
            "synth_seconds": round(synth_seconds, 3),
            "wall_seconds": round(wall_seconds, 3),
            "rtf_synth": round(synth_seconds / audio_seconds, 4) if audio_seconds else None,
            "rtf_wall": round(wall_seconds / audio_seconds, 4) if audio_seconds else None,
            "speedup_x": round(audio_seconds / synth_seconds, 2) if synth_seconds else None,
            "encode_seconds": round(encode_seconds, 3),
            "output_wav": stats.get("output_path"),
            "output_exists": bool(stats.get("output_path")) and Path(stats["output_path"]).is_file(),
            "summary": summarize_sentences(sentences),
            "loudness": analyze_loudness(stats.get("output_path"), sentences),
            "sentences": sentences,
        }
        chapter_reports.append(row)

        if ok:
            print(f"   ✅ 完成：{row['sentence_count']} 句合成，音频 {audio_seconds:.2f}s "
                  f"（{audio_seconds / 60:.2f} 分钟）")
            print(f"   合成用时 {synth_seconds:.2f}s | 墙钟 {wall_seconds:.2f}s | "
                  f"RTF(合成)={row['rtf_synth']} | RTF(墙钟)={row['rtf_wall']} | {row['speedup_x']}x 实时")
            print(f"   输出：{row['output_wav']}")
        else:
            print("   ❌ 失败，详见日志 logs/ 目录")
            Report.setdefault("failures", []).append({"chapter": title, "novel_id": novel.id})

    overall_seconds = time.perf_counter() - overall_t0

    # ---------------- 汇总 ----------------
    total_audio = sum(c["audio_seconds"] for c in chapter_reports)
    total_synth = sum(c["synth_seconds"] for c in chapter_reports)
    ok_chapters = [c for c in chapter_reports if c["success"]]
    Report["chapters"] = chapter_reports
    Report["overall"] = {
        "chapters_requested": len(chapters),
        "chapters_succeeded": len(ok_chapters),
        "audio_seconds": round(total_audio, 3),
        "synth_seconds": round(total_synth, 3),
        "wall_seconds": round(overall_seconds, 3),
        "rtf_synth": round(total_synth / total_audio, 4) if total_audio else None,
        "rtf_wall": round(overall_seconds / total_audio, 4) if total_audio else None,
        "speedup_x": round(total_audio / total_synth, 2) if total_synth else None,
        "sentence_count": sum(c["sentence_count"] for c in ok_chapters),
        "paragraph_count": sum(c["paragraph_count"] for c in ok_chapters),
    }

    print("\n" + "=" * 96)
    print("[4/4] 汇总")
    print("=" * 96)
    print(f"{'章节':<28}{'音频时长':>10}{'合成用时':>10}{'RTF':>9}{'RTF(墙钟)':>11}{'实时倍数':>10}")
    for c in chapter_reports:
        print(f"{c['chapter_title'][:26]:<28}{c['audio_seconds']:>9.2f}s"
              f"{c['synth_seconds']:>9.2f}s{c['rtf_synth'] or 0:>9.4f}"
              f"{c['rtf_wall'] or 0:>11.4f}{c['speedup_x'] or 0:>9.1f}x")
    o = Report["overall"]
    print("-" * 96)
    print(f"{'合计':<28}{o['audio_seconds']:>9.2f}s{o['synth_seconds']:>9.2f}s"
          f"{o['rtf_synth'] or 0:>9.4f}{o['rtf_wall'] or 0:>11.4f}{o['speedup_x'] or 0:>9.1f}x")
    print(f"\n总音频 {o['audio_seconds']:.2f}s（{o['audio_seconds'] / 60:.2f} 分钟）| "
          f"总合成 {o['synth_seconds']:.2f}s | 整体 RTF {o['rtf_synth']} | {o['speedup_x']}x 实时")

    # ---------------- 写报告 ----------------
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    json_path = REPORT_DIR / f"rtf_report_{stamp}.json"
    md_path = REPORT_DIR / f"rtf_report_{stamp}.md"
    json_path.write_text(json.dumps(Report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(build_markdown(Report), encoding="utf-8")
    print(f"\n📝 详细报告：\n   {json_path}\n   {md_path}")

    close_luxtts_model(tts)
    close_logger()
    return Report


def build_markdown(report):
    """把统计结果渲染成 Markdown 表格。"""
    m = report["model"]
    lines = [
        f"# LuxTTS-ONNX 三章 RTF 实测报告",
        "",
        f"- 小说：**{report['novel']}**",
        f"- 生成时间：{report['generated_at']}",
        f"- 推理后端：`{m['providers']}`（DirectML 设备号 {m['dml_device_id']}，device={m['device']}）",
        f"- 采样步数：{m['num_steps']} | t_shift：{m['t_shift']} | 语速：{m['speed']} | 输出采样率：{m['out_sr']} Hz",
        f"- 模型加载：{m['model_load_seconds']}s | 角色音色预加载：{report['preload']['role_count']} 个 / "
        f"{report['preload']['seconds']}s",
        "",
        "## 章节总览",
        "",
        "| 章节 | 输入段落 | 合成句 | 音频时长 | 合成用时 | RTF(合成) | RTF(墙钟) | 实时倍数 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c in report["chapters"]:
        lines.append(
            f"| {c['chapter_title']} | {c['paragraph_count']} | {c['sentence_count']} | "
            f"{c['audio_seconds']:.2f}s | {c['synth_seconds']:.2f}s | {c['rtf_synth']} | "
            f"{c['rtf_wall']} | {c['speedup_x']}x |"
        )
    o = report["overall"]
    lines += [
        f"| **合计** | **{o['paragraph_count']}** | **{o['sentence_count']}** | "
        f"**{o['audio_seconds']:.2f}s** | **{o['synth_seconds']:.2f}s** | **{o['rtf_synth']}** | "
        f"**{o['rtf_wall']}** | **{o['speedup_x']}x** |",
        "",
        "## 每句 RTF 分布",
        "",
        "| 章节 | 句数 | 平均 | P10 | 中位数 | P90 | 最大 | 平均句长(音频) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c in report["chapters"]:
        s = c.get("summary") or {}
        if not s:
            continue
        lines.append(
            f"| {c['chapter_title']} | {s['count']} | {s['rtf_mean']} | {s['rtf_p10']} | {s['rtf_p50']} | "
            f"{s['rtf_p90']} | {s['rtf_max']} | {s['audio_seconds_mean']}s |"
        )
    lines += ["", "## 音量一致性（K 加权主观响度 / 有声帧 RMS）", "",
              "| 章节 | K-RMS 中位数 | K-RMS 极差(dB) | 句内 200ms P95/P5(dB) | 原始 RMS 极差(dB) | 偏小声句数(<60%中位数) |",
              "|---|---:|---:|---:|---:|---:|"]
    for c in report["chapters"]:
        l = c.get("loudness") or {}
        if not l:
            continue
        lines.append(
            f"| {c['chapter_title']} | {l.get('k_rms_median', l['rms_median'])} | "
            f"{l.get('k_spread_db', l['spread_db'])} | {l.get('block_200ms_p95_p5_db', '-')} | "
            f"{l['spread_db']} | {l['quiet_sentence_count']} |"
        )
    lines += ["", "| 章节 | 音色 | 句数 | 平均 K-RMS | 平均 RMS | 相对中位数 |", "|---|---|---:|---:|---:|---:|"]
    for c in report["chapters"]:
        l = c.get("loudness") or {}
        for voice, v in (l.get("per_voice") or {}).items():
            lines.append(
                f"| {c['chapter_title']} | {voice} | {v['sentences']} | {v.get('k_rms_mean', v['rms_mean'])} | "
                f"{v['rms_mean']} | {v['relative_to_median']:.2f}x |"
            )
    lines += ["", "## 每章最慢的 10 句", ""]
    for c in report["chapters"]:
        s = c.get("summary") or {}
        if not s:
            continue
        lines.append(f"### {c['chapter_title']}")
        lines.append("")
        lines.append("| 句序 | 字数 | 音频 | 用时 | RTF |")
        lines.append("|---:|---:|---:|---:|---:|")
        for item in s["slowest_sentences"]:
            lines.append(
                f"| {item['index']} | {item['chars']} | {item['audio_seconds']}s | "
                f"{item['elapsed_seconds']}s | {item['rtf']} |"
            )
        lines.append("")
    lines += ["## 输出音频", ""]
    for c in report["chapters"]:
        lines.append(f"- {c['chapter_title']}：`{c['output_wav']}`")
    lines.append("")
    return "\n".join(lines)


def list_novels():
    """列出可以测试的小说（按已解析待合成章节数排序）。"""
    from peewee import fn
    query = (
        Novel.select(Novel.novel_name, fn.COUNT(Novel.id).alias("cnt"))
        .where(Novel.current_state == 2)
        .group_by(Novel.novel_name)
        .order_by(fn.COUNT(Novel.id).desc())
    )
    print(f"{'小说名':<40}{'待合成章节数':>12}")
    print("-" * 54)
    for row in query:
        print(f"{row.novel_name:<40}{row.cnt:>12}")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="LuxTTS-ONNX 三章 RTF 实测")
    parser.add_argument("--novel", help="小说名（数据库 novels.novel_name）")
    parser.add_argument("--chapters", type=int, default=3, help="测试章节数（默认 3）")
    parser.add_argument("--start", type=int, default=0, help="从第几章开始（0 表示第一章）")
    parser.add_argument("--steps", type=int, default=None,
                        help="ODE 采样步数，默认取 config 的 inference_steps")
    parser.add_argument("--t-shift", dest="t_shift", type=float, default=None,
                        help=f"t_shift（默认取 config 的 tts_t_shift 或 {SYNTH_T_SHIFT}）")
    parser.add_argument("--speed", type=float, default=None,
                        help="语速，默认取 config 的 speech_speed")
    parser.add_argument("--device", default=None, help="推理设备，默认取 config 的 tts_device（dml）")
    parser.add_argument("--verbose", action="store_true", help="打印 LuxTTS 内部日志")
    parser.add_argument("--list-novels", action="store_true", help="列出可测试的小说后退出")
    args = parser.parse_args(argv)

    if args.steps is None:
        args.steps = int(load_config(CONFIG_PATH, "inference_steps") or 4)
    if args.t_shift is None:
        t_shift_cfg = load_config(CONFIG_PATH, "tts_t_shift")
        args.t_shift = float(t_shift_cfg) if t_shift_cfg is not None else SYNTH_T_SHIFT
    if args.speed is None:
        args.speed = float(load_config(CONFIG_PATH, "speech_speed") or 0.9)
    return args


def main(argv=None):
    args = parse_args(argv)
    if args.list_novels:
        list_novels()
        return 0
    if not args.novel:
        print("请用 --novel 指定小说名，或 --list-novels 查看可测试的小说")
        return 2
    try:
        import asyncio
        asyncio.run(run(args))
        return 0
    except Exception as exc:
        print(f"\n❌ 实测失败：{exc}")
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
