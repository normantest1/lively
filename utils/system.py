"""系统电源控制工具"""
import math
import platform
import subprocess
import threading
import time
import uuid
from typing import Dict, List, Optional

from logger import log, log_error

_shutdown_lock = threading.Lock()
_shutdown_state: Dict = {
    "pending": False,
    "shutdown_id": None,
    "reason": "",
    "delay_seconds": 60,
    "scheduled_at": None,
    "deadline_monotonic": None,
}


def _decode_process_output(data: bytes) -> str:
    """安全解码子进程输出，兼容 Windows GBK 与 UTF-8 控制台编码。"""
    if not data:
        return ""
    for enc in ("utf-8", "gbk", "cp936"):
        try:
            return data.decode(enc).strip()
        except Exception:
            continue
    return data.decode("utf-8", errors="replace").strip()


def _reset_shutdown_state_locked() -> None:
    _shutdown_state.update({
        "pending": False,
        "shutdown_id": None,
        "reason": "",
        "delay_seconds": 60,
        "scheduled_at": None,
        "deadline_monotonic": None,
    })


def build_shutdown_command(delay_seconds: int = 60, reason: str = "") -> List[str]:
    """构建跨平台系统关机命令列表。"""
    delay = max(0, int(delay_seconds))
    system_name = platform.system().lower()
    if system_name == "windows":
        cmd = ["shutdown", "/s", "/t", str(delay)]
        if reason:
            cmd.extend(["/c", str(reason)[:128]])
        return cmd

    minutes = max(1, (delay + 59) // 60) if delay > 0 else 0
    return ["shutdown", "-h", f"+{minutes}" if minutes > 0 else "now"]


def build_abort_shutdown_command() -> List[str]:
    """构建跨平台取消关机命令列表。"""
    if platform.system().lower() == "windows":
        return ["shutdown", "/a"]
    return ["shutdown", "-c"]


def get_shutdown_status() -> Dict:
    """获取当前待确认/倒计时中的自动关机状态。"""
    with _shutdown_lock:
        if not _shutdown_state["pending"] or _shutdown_state["deadline_monotonic"] is None:
            return {
                "pending": False,
                "shutdown_id": None,
                "reason": "",
                "delay_seconds": 60,
                "remaining_seconds": 0,
                "scheduled_at": None,
            }

        remaining_raw = _shutdown_state["deadline_monotonic"] - time.monotonic()
        if remaining_raw <= -5.0:
            _reset_shutdown_state_locked()
            return {
                "pending": False,
                "shutdown_id": None,
                "reason": "",
                "delay_seconds": 60,
                "remaining_seconds": 0,
                "scheduled_at": None,
            }

        return {
            "pending": True,
            "shutdown_id": _shutdown_state["shutdown_id"],
            "reason": _shutdown_state["reason"],
            "delay_seconds": _shutdown_state["delay_seconds"],
            "remaining_seconds": max(0, int(math.ceil(remaining_raw))),
            "scheduled_at": _shutdown_state["scheduled_at"],
        }


def schedule_system_shutdown(delay_seconds: int = 60, reason: str = "") -> Dict:
    """触发延迟系统关机，为前端弹窗确认、日志刷盘和数据库收尾预留缓冲时间。"""
    delay = max(0, int(delay_seconds))
    now_mono = time.monotonic()

    with _shutdown_lock:
        if (
            _shutdown_state["pending"]
            and _shutdown_state["deadline_monotonic"] is not None
            and _shutdown_state["deadline_monotonic"] > now_mono
        ):
            if reason:
                _shutdown_state["reason"] = reason
            remaining = max(0, int(math.ceil(_shutdown_state["deadline_monotonic"] - now_mono)))
            return {
                "triggered": True,
                "already_pending": True,
                "shutdown_id": _shutdown_state["shutdown_id"],
                "delay_seconds": _shutdown_state["delay_seconds"],
                "remaining_seconds": remaining,
                "message": f"已有自动关机倒计时正在进行（剩余约 {remaining} 秒）",
            }

    cmd = build_shutdown_command(delay_seconds=delay, reason=reason)
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=10)
        if res.returncode == 0:
            shutdown_id = uuid.uuid4().hex
            now_wall = time.time()
            now_mono = time.monotonic()
            with _shutdown_lock:
                _shutdown_state.update({
                    "pending": True,
                    "shutdown_id": shutdown_id,
                    "reason": reason or f"任务已完成，系统将在 {delay} 秒后自动关机",
                    "delay_seconds": delay,
                    "scheduled_at": now_wall,
                    "deadline_monotonic": now_mono + delay,
                })
            msg = f"🔌 已触发系统自动关机指令（约 {delay} 秒后关机，如需取消可点击弹窗取消或运行 shutdown /a）"
            print(msg)
            log(msg)
            return {
                "triggered": True,
                "command": cmd,
                "shutdown_id": shutdown_id,
                "delay_seconds": delay,
                "message": msg,
            }

        err_detail = _decode_process_output(res.stderr) or _decode_process_output(res.stdout) or f"exit={res.returncode}"
        msg = f"⚠️ 执行系统关机命令返回非零状态 ({res.returncode}): {err_detail}"
        print(msg)
        log_error(msg)
        return {
            "triggered": False,
            "command": cmd,
            "delay_seconds": delay,
            "message": msg,
        }
    except Exception as exc:
        msg = f"❌ 执行系统关机命令失败: {exc}"
        print(msg)
        log_error(msg)
        return {
            "triggered": False,
            "command": cmd,
            "delay_seconds": delay,
            "message": msg,
        }


def cancel_system_shutdown() -> Dict:
    """取消已计划的延迟自动关机。"""
    cmd = build_abort_shutdown_command()
    is_windows = platform.system().lower() == "windows"
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=10)
        with _shutdown_lock:
            _reset_shutdown_state_locked()

        # Windows 1116 表示系统当前没有进行中的关机计划，同样清理前端倒计时状态
        if res.returncode == 0 or (is_windows and res.returncode == 1116):
            msg = "🛑 用户已取消自动关机"
            print(msg)
            log(msg)
            return {
                "cancelled": True,
                "command": cmd,
                "message": "已取消自动关机",
            }

        err_detail = _decode_process_output(res.stderr) or _decode_process_output(res.stdout) or f"exit={res.returncode}"
        msg = f"⚠️ 取消自动关机返回非零状态 ({res.returncode}): {err_detail}"
        print(msg)
        log_error(msg)
        return {
            "cancelled": False,
            "command": cmd,
            "message": f"取消自动关机失败: {err_detail}",
        }
    except Exception as exc:
        with _shutdown_lock:
            _reset_shutdown_state_locked()
        msg = f"❌ 取消自动关机失败: {exc}"
        print(msg)
        log_error(msg)
        return {
            "cancelled": False,
            "command": cmd,
            "message": msg,
        }


def confirm_immediate_shutdown() -> Dict:
    """确认立即关机：先中止60秒倒计时再下发立即关机指令。"""
    with _shutdown_lock:
        reason = _shutdown_state.get("reason") or "用户已确认立即关机"

    is_windows = platform.system().lower() == "windows"
    abort_cmd = build_abort_shutdown_command()
    try:
        abort_res = subprocess.run(abort_cmd, capture_output=True, timeout=10)
        if abort_res.returncode not in (0, 1116 if is_windows else 0):
            err_detail = _decode_process_output(abort_res.stderr) or _decode_process_output(abort_res.stdout)
            log_error(f"立即关机前中止旧倒计时返回异常 ({abort_res.returncode}): {err_detail}")
    except Exception as exc:
        log_error(f"立即关机前中止旧倒计时失败: {exc}")

    # Windows 下使用 /t 1 确保 HTTP 响应与日志刷盘能先完成再立即触发关机
    immediate_delay = 1 if is_windows else 0
    cmd = build_shutdown_command(delay_seconds=immediate_delay, reason=reason)
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=10)
        if res.returncode == 0:
            with _shutdown_lock:
                _reset_shutdown_state_locked()
            msg = "⚡ 用户已确认立即关机，系统即将关闭"
            print(msg)
            log(msg)
            return {
                "triggered": True,
                "command": cmd,
                "message": "已确认，系统即将立即关机",
            }

        err_detail = _decode_process_output(res.stderr) or _decode_process_output(res.stdout) or f"exit={res.returncode}"
        msg = f"⚠️ 执行立即关机命令返回非零状态 ({res.returncode}): {err_detail}"
        print(msg)
        log_error(msg)
        return {
            "triggered": False,
            "command": cmd,
            "message": f"立即关机失败: {err_detail}",
        }
    except Exception as exc:
        msg = f"❌ 执行立即关机命令失败: {exc}"
        print(msg)
        log_error(msg)
        return {
            "triggered": False,
            "command": cmd,
            "message": msg,
        }
