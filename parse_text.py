
import os
from pathlib import Path

from peewee import fn

from bean.beans import RoleAudio, Role
from utils.config import (
    load_config,
    resolve_content_filter_fallback_models,
    resolve_llm_connection,
    resolve_rate_limit_fallback_models,
)
from logger import log as logger_log, log_error
config_path = Path(__file__).resolve().parent / "config/lively_config.json"
ROOT_DIR = Path(__file__).resolve().parent

import json
import os
import openai

from bean.beans import Novel, NovelName, get_db, Role

import concurrent.futures
from typing import List, Dict, Optional, Callable
import asyncio
import time
import traceback
import queue
import re

def clean_thinking_content(text: str) -> str:
    """
    清理文本中的思考内容，只保留回复内容
    移除 <thinking>...</thinking> 等思考标签及其内容
    """
    if not text:
        return text
    # 移除 <think>...</think> 标签及内容
    text = re.sub(r'<think>[\s\S]*?</think>', '', text, flags=re.IGNORECASE)
    # 移除 <thinking>...</thinking> 标签及内容
    text = re.sub(r'<thinking>[\s\S]*?</thinking>', '', text, flags=re.IGNORECASE)

    # 移除 <thought>...</thought> 标签及内容
    text = re.sub(r'<thought>[\s\S]*?</thought>', '', text, flags=re.IGNORECASE)

    # 移除 <思考>...</思考> 标签及内容
    text = re.sub(r'<思考>[\s\S]*?</思考>', '', text, flags=re.IGNORECASE)

    # 清理可能的空行
    text = text.strip()

    return text


def extract_json_object(raw_text: str) -> Dict:
    """从模型响应文本中稳健提取并解析 JSON 对象，兼容 Markdown 代码块与前后说明文字。"""
    if not raw_text or not str(raw_text).strip():
        raise ValueError("模型返回为空")

    cleaned = clean_thinking_content(str(raw_text)).lstrip("\ufeff").strip()
    if not cleaned:
        raise ValueError("清理思考标签后模型返回为空")

    candidates = [cleaned]
    for block in re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, flags=re.IGNORECASE):
        stripped = block.strip()
        if stripped:
            candidates.append(stripped)

    last_err: Optional[Exception] = None
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except Exception as exc:
            last_err = exc

    # 回退：从首个 '{' 开始使用 raw_decode 解析完整 JSON 对象，忽略前后非 JSON 杂文
    decoder = json.JSONDecoder()
    search_from = 0
    while True:
        brace_idx = cleaned.find("{", search_from)
        if brace_idx < 0:
            break
        try:
            obj, _ = decoder.raw_decode(cleaned, brace_idx)
            if isinstance(obj, dict):
                return obj
        except Exception as exc:
            last_err = exc
        search_from = brace_idx + 1

    preview = cleaned[:200].replace("\n", " ")
    raise ValueError(f"响应中未包含有效的 JSON 对象 (预览={preview!r}): {last_err}")

# ============ 全局日志系统 ============
# 线程安全的日志队列
log_queue = queue.Queue()
log_callback_global = None

def log(message):
    """日志输出函数，同时打印和发送到队列"""
    print(message)
    logger_log(message)
    log_queue.put(message)

async def process_log_queue_task():
    """异步处理日志队列"""
    while True:
        try:
            message = log_queue.get(timeout=0.1)
            if log_callback_global:
                await log_callback_global(message)
        except queue.Empty:
            if log_queue.empty():
                await asyncio.sleep(0.1)
        except Exception as e:
            print(f"日志处理错误: {e}")
            logger_log(f"日志处理错误: {e}")
            log_error(f"process_log_queue_task 日志处理错误: {str(e)}")

# ============ 配置管理 ============
class Config:
    """配置管理类"""

    def __init__(self, config_path: str = None):
        self.config_path = config_path
        self.config_data = {}

        if config_path and os.path.exists(config_path):
            self.load_from_file(config_path)

    def load_from_file(self, config_path: str):
        """从文件加载配置"""
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                self.config_data = json.load(f)
        except Exception as e:
            log_error(f"Config.load_from_file 加载配置文件失败 (config_path={config_path}): {str(e)}")
            traceback.print_exc()

    def get(self, key: str, default=None):
        """获取配置项"""
        # 优先从环境变量获取
        env_key = key.upper()
        if os.getenv(env_key):
            return os.getenv(env_key)

        # 从配置文件获取
        keys = key.split('.')
        value = self.config_data
        for k in keys:
            if isinstance(value, dict):
                value = value.get(k)
            else:
                return default
            if value is None:
                return default
        return value if value is not None else default


# ============ 配置示例文件 ============
"""
config.json 示例:
{
    "api_key": "sk-xxx",
    "base_url": "https://api.openai.com/v1",
    "model_name": "gpt-4o",
    "max_concurrent_requests": 5,
    "timeout": 120
}
"""


# ============ 动态并发处理器 ============


# ============ 动态并发处理器（修改版） ============
class DynamicConcurrentProcessor:
    """
    使用 OpenAI SDK 的动态并发处理器
    - 始终保持固定数量的并发请求
    - 一个请求完成，立即启动下一个
    - 自动管理任务队列
    - 使用线程池处理流式请求
    """

    validate_parse_json: bool = False

    def __init__(self, config: Config):
        self.config = config

        # 解析连接配置（支持 OpenCode Go 自动路由与标准自定义 Base URL）
        conn = resolve_llm_connection(
            {
                "is_opencode_go": config.get("is_opencode_go", False),
                "api_key": config.get("api_key"),
                "base_url": config.get("base_url", "https://api.openai.com/v1"),
                "model_name": config.get("model_name"),
            },
            protocol="openai",
        )
        client_kwargs = {
            "api_key": conn["api_key"],
            "base_url": conn["base_url"],
        }
        if conn["default_headers"]:
            client_kwargs["default_headers"] = conn["default_headers"]

        self.max_concurrent_requests = max(1, int(config.get("max_concurrent_requests", 5)))
        self.timeout = int(config.get("timeout", 120))
        self.max_retries = max(0, int(config.get("max_retries", 3)))

        # 当并发线程数超过默认 HTTP 连接池上限时自动扩容连接池，避免高并发阻塞
        if self.max_concurrent_requests > 800:
            try:
                import httpx2
                client_kwargs["http_client"] = openai.DefaultHttpxClient(
                    limits=httpx2.Limits(
                        max_connections=self.max_concurrent_requests + 100,
                        max_keepalive_connections=min(500, self.max_concurrent_requests),
                    )
                )
            except Exception:
                pass

        # 初始化 OpenAI 客户端
        self.client = openai.OpenAI(**client_kwargs)

        # 获取配置参数
        self.is_opencode_go = conn["is_opencode_go"]
        self.base_url = conn["base_url"]
        self.model_name = conn["model_name"]
        retry_models_raw = config.get("content_filter_retry_models")
        if retry_models_raw is None and config_path.exists():
            retry_models_raw = load_config(config_path, "content_filter_retry_models")
        self.content_filter_retry_models = resolve_content_filter_fallback_models(
            {
                "is_opencode_go": self.is_opencode_go,
                "model_name": self.model_name,
                "content_filter_retry_models": retry_models_raw or "",
            },
            primary_model=self.model_name,
        )
        self.auto_switch_on_429 = bool(config.get("auto_switch_on_429", False))
        rate_limit_models_raw = config.get("rate_limit_retry_models")
        if rate_limit_models_raw is None and config_path.exists():
            rate_limit_models_raw = load_config(config_path, "rate_limit_retry_models")
        self.rate_limit_retry_models = (
            resolve_rate_limit_fallback_models(
                {
                    "is_opencode_go": self.is_opencode_go,
                    "model_name": self.model_name,
                    "rate_limit_retry_models": rate_limit_models_raw or "",
                },
                primary_model=self.model_name,
            )
            if self.auto_switch_on_429
            else []
        )
        self.rate_limit_models: List[str] = [self.model_name] + list(self.rate_limit_retry_models)
        self._active_model_index: int = 0
        self._rate_limit_exhausted: bool = False
        self._exhausted_429_models: set = set()

        # 创建线程池用于执行同步的流式请求（按需惰性创建线程，无人工人数上限）
        self.thread_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.max_concurrent_requests
        )

        # 任务队列
        self.task_queue = asyncio.Queue()  # 待处理的任务
        self.result_queue = asyncio.Queue()  # 处理结果

        # 统计信息
        self.stats = {
            'total': 0,
            'completed': 0,
            'failed': 0,
            'start_time': None,
            'end_time': None
        }

        # 回调函数
        self.on_progress_callback = None

        # 取消标志
        self._cancel_requested = False
        self._workers = []
        self._cancel_event = None

    def set_cancel_event(self, cancel_event):
        """设置取消事件"""
        self._cancel_event = cancel_event

    def cancel(self):
        """请求取消处理"""
        self._cancel_requested = True
        log("收到取消请求")

    def is_cancelled(self):
        """检查是否被取消"""
        if self._cancel_requested:
            return True
        if self._cancel_event and self._cancel_event.is_set():
            return True
        return False

    def _stream_once(self, text: str, model_name: str, reasoning_effort: Optional[str] = None) -> tuple[str, Optional[str], str]:
        """执行单次流式对话请求并返回 (清理后文本, finish_reason, 拒绝回答文本)。"""
        req_kwargs = {
            "model": model_name,
            "messages": [
                {
                    "role": "system",
                    "content": "你是一位小说信息识别请，请解析我发给你的规则和json文本，只需要将json结果返回给我即可，请注意，你只需要发送纯粹的json字符串即可，不需要md格式的，我需要配合程序解析",
                },
                {
                    "role": "user",
                    "content": text,
                },
            ],
            "max_tokens": load_config(config_path, "max_token") or 80960,
            "stream": True,
        }
        if reasoning_effort:
            req_kwargs["reasoning_effort"] = reasoning_effort

        response = self.client.chat.completions.create(**req_kwargs)
        parts: List[str] = []
        refusal_parts: List[str] = []
        finish_reason: Optional[str] = None
        for chunk in response:
            if not chunk.choices:
                continue
            choice0 = chunk.choices[0]
            if getattr(choice0, "finish_reason", None):
                finish_reason = choice0.finish_reason
            delta = getattr(choice0, "delta", None)
            if not delta:
                continue
            refusal = getattr(delta, "refusal", None)
            if refusal:
                refusal_parts.append(str(refusal))
            content = getattr(delta, "content", None)
            if content:
                parts.append(str(content))
        return (
            clean_thinking_content("".join(parts)),
            finish_reason,
            clean_thinking_content("".join(refusal_parts)),
        )

    def get_active_model(self) -> str:
        """获取当前全局生效的模型名称（开启 429 自动切换时会随切换进度同步更新）。"""
        if self.rate_limit_models:
            idx = min(self._active_model_index, len(self.rate_limit_models) - 1)
            return self.rate_limit_models[idx]
        return self.model_name

    def should_stop(self) -> bool:
        """判断是否因手动取消或所有 429 模型耗尽而需停止后续待解析任务。"""
        return self.is_cancelled() or self._rate_limit_exhausted

    def _advance_model_on_rate_limit(self, failed_model: str, db_id, last_error_text: str) -> Optional[str]:
        """并发安全地推进全局 429 模型索引（只在失败模型仍为当前全局活跃模型时推进一次）。"""
        if not self.auto_switch_on_429 or not self.rate_limit_models:
            return self.get_active_model()

        self._exhausted_429_models.add(failed_model)
        current_active = self.get_active_model()
        if current_active != failed_model:
            return current_active

        while self._active_model_index + 1 < len(self.rate_limit_models):
            self._active_model_index += 1
            candidate = self.rate_limit_models[self._active_model_index]
            if candidate not in self._exhausted_429_models:
                log(
                    f"🔄 章节 {db_id} 触发 429 用量超限 (model={failed_model})，"
                    f"全局切换后续及重试模型为 {candidate}（第 {self._active_model_index}/{len(self.rate_limit_models) - 1} 个备用模型）"
                )
                return candidate

        if not self._rate_limit_exhausted:
            self._rate_limit_exhausted = True
            log(
                f"🛑 章节 {db_id} 模型 {failed_model} 触发 429 用量超限，设置中全部模型均已尝试完毕，停止剩余待解析章节: {last_error_text}"
            )
        return None

    @staticmethod
    def _is_rate_limit_error(exc: Exception) -> bool:
        """判断异常是否为 OpenCode / OpenAI API 429 用量或限流超限错误。"""
        if isinstance(exc, openai.RateLimitError):
            return True
        if getattr(exc, "status_code", None) == 429:
            return True
        parts = [str(exc)]
        for attr in ("code", "body"):
            value = getattr(exc, attr, None)
            if value:
                parts.append(str(value))
        message = " ".join(parts).lower()
        markers = (
            "error code: 429",
            "status code: 429",
            "http 429",
            "429 too many requests",
            "rate_limit_exceeded",
            "rate limit",
            "rate_limit",
            "too many requests",
            "quota exceeded",
            "insufficient_quota",
            "用量超限",
            "超出配额",
            "限流",
        )
        return any(marker in message for marker in markers)

    @staticmethod
    def _is_content_refusal_error(exc: Exception) -> bool:
        """判断异常是否由上游内容安全策略拒绝引起。"""
        parts = [str(exc)]
        for attr in ("code", "body"):
            value = getattr(exc, attr, None)
            if value:
                parts.append(str(value))
        message = " ".join(parts).lower()
        markers = (
            "content_filter",
            "content filter",
            "content-filter",
            "content_policy",
            "content policy",
            "content management policy",
            "content moderation",
            "moderation",
            "sensitive content",
            "safety system",
            "safety policy",
            "safety filter",
            "safety",
            "内容安全",
            "内容审核",
            "敏感内容",
            "违规内容",
            "拒绝回答",
        )
        return any(marker in message for marker in markers)

    @staticmethod
    def _has_valid_parse_json(text_out: str) -> bool:
        try:
            obj = extract_json_object(text_out)
            if not isinstance(obj, dict):
                return False
            role_list = obj.get("roleList")
            sentence_list = obj.get("sentenceList")
            if not isinstance(role_list, list) or not isinstance(sentence_list, list) or len(sentence_list) == 0:
                return False
            for role in role_list:
                if not isinstance(role, dict):
                    return False
                if not str(role.get("roleName") or "").strip():
                    return False
                if role.get("count") is None:
                    return False
                int(role.get("count"))
            for sent in sentence_list:
                if not isinstance(sent, dict) or "number" not in sent:
                    return False
            return True
        except Exception:
            return False

    async def _sleep_with_cancel(self, seconds: float) -> bool:
        """可被取消信号或 429 全耗尽信号打断的退避等待；若需中止则返回 True。"""
        deadline = time.monotonic() + max(0.0, float(seconds))
        while time.monotonic() < deadline:
            if self.should_stop():
                return True
            await asyncio.sleep(min(0.2, max(0.01, deadline - time.monotonic())))
        return self.should_stop()

    async def send_request(
        self,
        task_id: int,
        text: str,
        db_id: int = None,
        max_retries: Optional[int] = None,
    ) -> Dict:
        """
        发送单个请求到 OpenAI API
        - 429 用量超限（开启全局开关时）：推进全局模型到下一个备用模型，此后所有新请求与重试均使用新模型，直至全部模型耗尽。
        - 内容安全拒绝：仅对当前章节按顺序切换拒绝回答备用模型重试。
        - 其它瞬时错误：使用当前模型按重试次数重试。
        """
        retry_limit = self.max_retries if max_retries is None else max(0, int(max_retries))
        loop = asyncio.get_running_loop()

        fallback_models: List[str] = list(getattr(self, "content_filter_retry_models", []) or [])
        refusal_override_model: Optional[str] = None
        next_fallback_index = 0
        non_refusal_failures = 0
        rate_limit_hops = 0
        attempt = 0
        last_error_text = "未知解析错误"

        while True:
            if self.is_cancelled():
                return {
                    'task_id': task_id,
                    'db_id': db_id,
                    'status': 'error',
                    'error': '任务已取消',
                    'retries_used': attempt,
                    'timestamp': time.time(),
                }
            if self.auto_switch_on_429 and self._rate_limit_exhausted:
                return {
                    'task_id': task_id,
                    'db_id': db_id,
                    'status': 'error',
                    'error': '429 用量超限且设置中全部备用模型均已耗尽，停止解析',
                    'rate_limit_exhausted': True,
                    'retries_used': attempt,
                    'timestamp': time.time(),
                }

            if refusal_override_model and refusal_override_model not in self._exhausted_429_models:
                used_model = refusal_override_model
            else:
                refusal_override_model = None
                used_model = self.get_active_model()

            reasoning_effort = "low" if (self.is_opencode_go and used_model != self.model_name) else None
            refusal_triggered = False
            rate_limit_triggered = False

            try:
                # 在线程池中执行同步流式请求
                full_response_text, finish_reason, refusal_text = await loop.run_in_executor(
                    self.thread_pool,
                    self._stream_once,
                    text,
                    used_model,
                    reasoning_effort,
                )

                if (
                    str(finish_reason or "").lower() == "content_filter"
                    or bool(refusal_text.strip())
                ):
                    refusal_triggered = True
                    last_error_text = (
                        f"模型内容安全拒绝回答 (model={used_model}, finish_reason={finish_reason}, "
                        f"refusal={refusal_text[:120]!r}, preview={full_response_text[:120]!r})"
                    )
                elif self.validate_parse_json and not self._has_valid_parse_json(full_response_text):
                    preview = str(full_response_text or "")[:160].replace("\n", " ")
                    raise ValueError(
                        f"模型未返回有效解析 JSON (model={used_model}, finish_reason={finish_reason}, preview={preview!r})"
                    )
                else:
                    return {
                        'task_id': task_id,
                        'db_id': db_id,  # 添加数据库ID
                        'status': 'success',
                        'content': full_response_text,
                        'retries_used': attempt,
                        'raw_response': {
                            'id': None,
                            'model': used_model,
                            'stop_reason': finish_reason,
                            'finish_reason': finish_reason,
                            'usage': {
                                'input_tokens': None,
                                'output_tokens': None,
                            },
                        },
                        'timestamp': time.time(),
                    }
            except Exception as e:
                last_error_text = str(e)
                rate_limit_triggered = bool(self.auto_switch_on_429 and self._is_rate_limit_error(e))
                refusal_triggered = (not rate_limit_triggered) and self._is_content_refusal_error(e)
                log_error(
                    f"send_request 发送请求失败 (task_id={task_id}, db_id={db_id}, "
                    f"attempt={attempt + 1}, model={used_model}): {str(e)}"
                )

            if rate_limit_triggered:
                rate_limit_hops += 1
                refusal_override_model = None
                next_global = self._advance_model_on_rate_limit(used_model, db_id, last_error_text)
                if next_global is None or rate_limit_hops > len(self.rate_limit_models) + 1:
                    return {
                        'task_id': task_id,
                        'db_id': db_id,
                        'status': 'error',
                        'error': last_error_text,
                        'rate_limit_exhausted': True,
                        'retries_used': attempt,
                        'timestamp': time.time(),
                    }
                wait_seconds = 0.5
                if await self._sleep_with_cancel(wait_seconds):
                    if self.is_cancelled():
                        return {
                            'task_id': task_id,
                            'db_id': db_id,
                            'status': 'error',
                            'error': '任务已取消',
                            'retries_used': attempt + 1,
                            'timestamp': time.time(),
                        }
                    return {
                        'task_id': task_id,
                        'db_id': db_id,
                        'status': 'error',
                        'error': '429 用量超限且设置中全部备用模型均已耗尽，停止解析',
                        'rate_limit_exhausted': True,
                        'retries_used': attempt + 1,
                        'timestamp': time.time(),
                    }
                attempt += 1
                continue

            if refusal_triggered:
                next_candidate = None
                while next_fallback_index < len(fallback_models):
                    cand = fallback_models[next_fallback_index]
                    next_fallback_index += 1
                    if cand != used_model and cand not in self._exhausted_429_models:
                        next_candidate = cand
                        break

                if next_candidate is not None and (max_retries is None or attempt < retry_limit):
                    refusal_override_model = next_candidate
                    wait_seconds = min(2 ** attempt, 5)
                    log(
                        f"⚠️ 章节 {db_id} 模型内容安全拒绝回答，按顺序切换备用模型 {next_candidate}（第 {next_fallback_index}/{len(fallback_models)} 个），"
                        f"{wait_seconds}秒后重试: {last_error_text}"
                    )
                elif attempt < retry_limit:
                    wait_seconds = min(2 ** attempt, 5)
                    log(
                        f"⚠️ 章节 {db_id} 模型内容安全拒绝回答，没有可用的备用模型，"
                        f"{wait_seconds}秒后使用当前模型 {used_model} 进行重试"
                    )
                else:
                    break
            else:
                non_refusal_failures += 1
                refusal_override_model = None
                if non_refusal_failures > retry_limit:
                    break
                wait_seconds = min(2 ** (non_refusal_failures - 1), 5)
                log(
                    f"⚠️ 章节 {db_id} 解析出错，{wait_seconds}秒后使用当前模型 {self.get_active_model()} 进行第 "
                    f"{non_refusal_failures}/{retry_limit} 次重试: {last_error_text}"
                )

            if await self._sleep_with_cancel(wait_seconds):
                if self.is_cancelled():
                    return {
                        'task_id': task_id,
                        'db_id': db_id,
                        'status': 'error',
                        'error': '任务已取消',
                        'retries_used': attempt + 1,
                        'timestamp': time.time(),
                    }
                return {
                    'task_id': task_id,
                    'db_id': db_id,
                    'status': 'error',
                    'error': '429 用量超限且设置中全部备用模型均已耗尽，停止解析',
                    'rate_limit_exhausted': True,
                    'retries_used': attempt + 1,
                    'timestamp': time.time(),
                }
            attempt += 1

        log(f"❌ 章节 {db_id} 重试后仍解析失败: {last_error_text}")
        return {
            'task_id': task_id,
            'db_id': db_id,  # 添加数据库ID
            'status': 'error',
            'error': last_error_text,
            'retries_used': attempt,
            'timestamp': time.time(),
        }

    async def worker(self, worker_id: int):
        """
        工作协程
        从队列中持续获取任务并处理，直到队列为空或收到取消信号
        """
        while True:
            try:
                # 检查是否被取消
                if self.is_cancelled():
                    log(f"[Worker-{worker_id}] 检测到取消信号，停止工作")
                    break

                # 从队列获取任务（阻塞直到有任务）
                task = await self.task_queue.get()

                # 检查是否被取消（在获取任务后再次检查）
                if self.is_cancelled():
                    self.task_queue.task_done()
                    log(f"[Worker-{worker_id}] 获取任务后检测到取消，停止工作")
                    break

                # 检查结束信号
                if task is None:
                    self.task_queue.task_done()
                    break

                task_id = task['id']
                text = task['text']
                db_id = task.get('db_id')  # 获取数据库ID

                if self.auto_switch_on_429 and self._rate_limit_exhausted:
                    self.stats['failed'] += 1
                    result = {
                        'task_id': task_id,
                        'db_id': db_id,
                        'status': 'error',
                        'error': '429 用量超限且设置中全部备用模型均已耗尽，停止解析',
                        'rate_limit_exhausted': True,
                        'retries_used': 0,
                        'timestamp': time.time(),
                    }
                    await self.result_queue.put(result)
                    if self.on_progress_callback:
                        processed = self.stats['completed'] + self.stats['failed']
                        await self.on_progress_callback(processed, self.stats['total'])
                    self.task_queue.task_done()
                    continue

                log(
                    f"[Worker-{worker_id}] 开始处理任务 {task_id} (数据库ID: {db_id}, 剩余队列: {self.task_queue.qsize()})")

                # 发送请求
                result = await self.send_request(task_id, text, db_id)

                # 更新统计
                if result['status'] == 'success':
                    self.stats['completed'] += 1
                    log(
                        f"[Worker-{worker_id}] ✓ 任务 {task_id} (数据库ID: {db_id}) 完成 ({self.stats['completed']}/{self.stats['total']})")
                else:
                    self.stats['failed'] += 1
                    log(
                        f"[Worker-{worker_id}] ✗ 任务 {task_id} (数据库ID: {db_id}) 失败: {result.get('error')} ({self.stats['failed']}/{self.stats['total']})")

                # 将结果放入结果队列
                await self.result_queue.put(result)

                # 触发进度回调
                if self.on_progress_callback:
                    processed = self.stats['completed'] + self.stats['failed']
                    await self.on_progress_callback(processed, self.stats['total'])

                # 标记任务完成
                self.task_queue.task_done()

            except Exception as e:
                log(f"[Worker-{worker_id}] 异常: {e}")
                log_error(f"worker-{worker_id} Worker异常 (worker_id={worker_id}): {str(e)}")
                traceback.print_exc()
                self.task_queue.task_done()

    async def result_collector(self, results: List[Dict]):
        """结果收集器"""
        collected = 0
        total_expected = self.stats['total']

        while collected < total_expected:
            # 检查是否被取消
            if self.is_cancelled():
                log(f"结果收集器检测到取消，停止收集 (已收集: {collected}/{total_expected})")
                break

            try:
                # 使用超时等待结果，避免永久阻塞
                result = await asyncio.wait_for(self.result_queue.get(), timeout=0.5)
                results.append(result)
                collected += 1
                self.result_queue.task_done()
            except asyncio.TimeoutError:
                # 超时后继续循环检查取消状态
                continue

    async def process(self, texts_with_ids: List[tuple], on_progress: Optional[Callable] = None) -> List[Dict]:
        """
        处理文本列表

        Args:
            texts_with_ids: 包含 (text, db_id) 元组的列表，例如 [(text1, id1), (text2, id2), ...]
            on_progress: 进度回调函数 async def on_progress(processed, total)

        Returns:
            处理结果列表
        """
        # 重置状态标志
        self._cancel_requested = False
        self._active_model_index = 0
        self._rate_limit_exhausted = False
        self._exhausted_429_models = set()

        # 初始化
        self.stats = {
            'total': len(texts_with_ids),
            'completed': 0,
            'failed': 0,
            'start_time': time.time(),
            'end_time': None
        }
        self.on_progress_callback = on_progress

        log(f"\n{'=' * 60}")
        log(f"开始处理 {len(texts_with_ids)} 个文本")
        log(f"并发数: {self.max_concurrent_requests}")
        log(f"线程池大小: {self.max_concurrent_requests * 2}")
        log(f"模型: {self.model_name}")
        log(f"{'=' * 60}\n")

        start_time = time.time()

        # 1. 将所有任务放入队列
        for i, (text, db_id) in enumerate(texts_with_ids):
            await self.task_queue.put({
                'id': i,
                'text': text,
                'db_id': db_id
            })

        # 2. 创建工作池（按实际待处理章节数与设定并发数的较小值启动，避免空转）
        worker_count = min(self.max_concurrent_requests, len(texts_with_ids))
        self._workers = []
        for i in range(worker_count):
            worker_task = asyncio.create_task(self.worker(i))
            self._workers.append(worker_task)

        # 3. 收集结果
        results = []
        collector_task = asyncio.create_task(self.result_collector(results))

        # 4. 等待所有任务完成或被取消
        while not self.is_cancelled():
            # 检查队列是否完成
            if self.task_queue.empty() and self.stats['completed'] + self.stats['failed'] >= self.stats['total']:
                break
            await asyncio.sleep(0.1)

        # 如果被取消，停止处理
        if self.is_cancelled():
            log("处理被取消，停止worker...")
            # 清空剩余任务
            while not self.task_queue.empty():
                try:
                    self.task_queue.get_nowait()
                    self.task_queue.task_done()
                except:
                    break

            # 发送结束信号给所有worker
            for _ in range(worker_count):
                try:
                    self.task_queue.put_nowait(None)
                except:
                    pass

            # 等待所有worker结束
            for worker in self._workers:
                if not worker.done():
                    worker.cancel()
            await asyncio.gather(*self._workers, return_exceptions=True)

            # 取消collector
            collector_task.cancel()
            try:
                await collector_task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                log_error(f"process 取消collector时出错: {str(e)}")
                pass

            log(f"处理已停止，已完成: {self.stats['completed']}，失败: {self.stats['failed']}")
            return results

        # 5. 发送结束信号给所有worker
        for _ in range(worker_count):
            await self.task_queue.put(None)

        # 6. 等待所有worker结束
        await asyncio.gather(*self._workers)

        # 7. 等待结果收集完成
        await collector_task

        # 统计信息
        self.stats['end_time'] = time.time()
        elapsed = self.stats['end_time'] - start_time

        log(f"\n{'=' * 60}")
        log(f"处理完成！")
        log(f"总任务数: {self.stats['total']}")
        log(f"成功: {self.stats['completed']}")
        log(f"失败: {self.stats['failed']}")
        log(f"总耗时: {elapsed:.2f} 秒")
        if self.stats['total'] > 0:
            log(f"平均每个任务: {elapsed / self.stats['total']:.2f} 秒")
            log(f"吞吐量: {self.stats['total'] / elapsed:.2f} 任务/秒")
        log(f"{'=' * 60}\n")

        return results

    def __del__(self):
        """析构函数，确保线程池被关闭"""
        if hasattr(self, 'thread_pool'):
            self.thread_pool.shutdown(wait=False)


# ============ 带解析功能的处理器（修改版） ============
class DynamicConcurrentProcessorWithParser(DynamicConcurrentProcessor):
    """
    带解析功能的动态并发处理器
    - 保持固定并发请求
    - 支持自定义解析逻辑，解析函数接收 (result, db_id) 参数
    """

    validate_parse_json: bool = True

    def __init__(self, config: Config, parser_func: Optional[Callable] = None):
        super().__init__(config)
        self.parser_func = parser_func
        self._task_texts: Dict[int, str] = {}

    @staticmethod
    def _is_parse_failure(result: Dict) -> bool:
        if result.get('parse_error'):
            return True
        parsed = result.get('parsed')
        return isinstance(parsed, dict) and parsed.get('success') is False

    async def _single_retry_request(self, task_id: int, task_text: str, db_id: int) -> Dict:
        try:
            return await self.send_request(task_id, task_text, db_id, max_retries=0)
        except TypeError:
            return await self.send_request(task_id, task_text, db_id)

    async def parse_result(self, result: Dict) -> Dict:
        """解析结果"""
        if result['status'] == 'success' and self.parser_func:
            try:
                # 在线程池中执行解析（避免阻塞事件循环）
                # 传入 result 和 db_id
                loop = asyncio.get_running_loop()
                parsed = await loop.run_in_executor(
                    None,
                    self.parser_func,
                    result,  # 传入完整的 result
                    result.get('db_id')  # 传入数据库ID
                )
                result['parsed'] = parsed
            except Exception as e:
                result['parse_error'] = str(e)
                log_error(f"parse_result 解析结果失败 (task_id={result.get('task_id')}, db_id={result.get('db_id')}): {str(e)}")
                traceback.print_exc()
        return result

    async def result_collector_with_parse(self, results: List[Dict]):
        """带解析的结果收集器（落地解析出错时按剩余次数自动重试）"""
        collected = 0
        total_expected = self.stats['total']

        while collected < total_expected:
            result = await self.result_queue.get()
            initial_worker_completed = (result.get('status') == 'success')
            result = await self.parse_result(result)
            retries_used = int(result.get('retries_used', 0))

            while (
                initial_worker_completed
                and ((result.get('status') != 'success') or self._is_parse_failure(result))
                and retries_used < self.max_retries
                and not self.should_stop()
            ):
                retries_used += 1
                wait_seconds = min(2 ** (retries_used - 1), 5)
                err_msg = (
                    result.get('parse_error')
                    or (result.get('parsed') or {}).get('error')
                    or result.get('error')
                    or '未知解析错误'
                )
                db_id = result.get('db_id')
                task_id = result.get('task_id')
                log(
                    f"⚠️ 章节 {db_id} 数据解析失败（{wait_seconds}秒后进行第 {retries_used}/{self.max_retries} 次重试）: {err_msg}"
                )
                if await self._sleep_with_cancel(wait_seconds):
                    break
                task_text = self._task_texts.get(task_id)
                if task_text is None:
                    break
                retry_res = await self._single_retry_request(task_id, task_text, db_id)
                if retry_res.get('status') == 'success':
                    retry_res = await self.parse_result(retry_res)
                result = retry_res
                result['retries_used'] = retries_used

            if initial_worker_completed and (
                (result.get('status') != 'success') or self._is_parse_failure(result)
            ):
                err_msg = (
                    result.get('parse_error')
                    or (result.get('parsed') or {}).get('error')
                    or result.get('error')
                    or '解析失败'
                )
                result['status'] = 'error'
                result['error'] = err_msg
                self.stats['completed'] = max(0, self.stats['completed'] - 1)
                self.stats['failed'] += 1
                log(f"❌ 章节 {result.get('db_id')} 经过 {retries_used} 次重试后仍解析失败: {err_msg}")

            results.append(result)

            collected += 1
            self.result_queue.task_done()

    async def process(self, texts_with_ids: List[tuple], on_progress: Optional[Callable] = None) -> List[Dict]:
        """重写process方法，使用带解析的结果收集器"""
        # 初始化
        self._cancel_requested = False
        self._active_model_index = 0
        self._rate_limit_exhausted = False
        self._exhausted_429_models = set()
        self._task_texts = {i: text for i, (text, _) in enumerate(texts_with_ids)}
        self.stats = {
            'total': len(texts_with_ids),
            'completed': 0,
            'failed': 0,
            'start_time': time.time(),
            'end_time': None
        }
        self.on_progress_callback = on_progress

        log(f"\n{'=' * 60}")
        log(f"开始处理 {len(texts_with_ids)} 个文本")
        log(f"并发数: {self.max_concurrent_requests}")
        log(f"模型: {self.model_name}")
        log(f"{'=' * 60}\n")

        start_time = time.time()

        # 1. 将所有任务放入队列
        for i, (text, db_id) in enumerate(texts_with_ids):
            await self.task_queue.put({
                'id': i,
                'text': text,
                'db_id': db_id
            })

        # 2. 创建工作池（按实际待处理章节数与设定并发数的较小值启动，避免空转）
        worker_count = min(self.max_concurrent_requests, len(texts_with_ids))
        workers = []
        for i in range(worker_count):
            worker_task = asyncio.create_task(self.worker(i))
            workers.append(worker_task)

        # 3. 收集结果（带解析）
        results = []
        collector_task = asyncio.create_task(self.result_collector_with_parse(results))

        # 4. 等待所有任务完成
        await self.task_queue.join()

        # 5. 发送结束信号
        for _ in range(worker_count):
            await self.task_queue.put(None)

        # 6. 等待所有worker结束
        await asyncio.gather(*workers)

        # 7. 等待结果收集完成
        await collector_task

        # 统计
        self.stats['end_time'] = time.time()
        elapsed = self.stats['end_time'] - start_time

        log(f"\n{'=' * 60}")
        log(f"处理完成！")
        log(f"总任务数: {self.stats['total']}")
        log(f"成功: {self.stats['completed']}")
        log(f"失败: {self.stats['failed']}")
        log(f"总耗时: {elapsed:.2f} 秒")
        log(f"{'=' * 60}\n")

        return results

async def async_parse_text(
    novel_name=None,
    chapter_count=None,
    thread_count=None,
    log_callback=None,
    cancel_event=None,
    auto_switch_on_429: Optional[bool] = None,
):
    """
    修改后的main函数，支持自定义日志输出、取消事件与 429 用量超限全局切换模型开关
    """
    global log_callback_global
    log_callback_global = log_callback

    # 清空之前的日志
    while not log_queue.empty():
        try:
            log_queue.get_nowait()
        except:
            break

    # 启动日志处理任务
    log_task = asyncio.create_task(process_log_queue_task())

    config = Config()
    # 使用传入的线程数或默认值10
    actual_thread_count = thread_count if thread_count else 10
    resolved_auto_switch_429 = (
        bool(auto_switch_on_429)
        if auto_switch_on_429 is not None
        else bool(load_config(config_path, "batch_parse_auto_switch_429"))
    )

    config.config_data = {
        "is_opencode_go": bool(load_config(config_path, "is_opencode_go")),
        "api_key": load_config(config_path, "api_key"),
        "base_url": load_config(config_path, "base_url"),
        "model_name": load_config(config_path, "model_name"),
        "content_filter_retry_models": load_config(config_path, "content_filter_retry_models") or "",
        "rate_limit_retry_models": load_config(config_path, "rate_limit_retry_models") or "",
        "auto_switch_on_429": resolved_auto_switch_429,
        "max_concurrent_requests": actual_thread_count,  # 使用传入的线程数
    }
    resolved_conn = resolve_llm_connection(config.config_data, protocol="openai")

    # 使用传入的参数或默认值
    actual_chapter_count = chapter_count if chapter_count else 30

    log(f"\n{'=' * 60}")
    if novel_name:
        log(f"开始处理小说: {novel_name}")
    else:
        log(f"开始按导入顺序批量解析")
    log(f"最大章节数: {actual_chapter_count}")
    log(f"并发数: {actual_thread_count}")
    if resolved_conn["is_opencode_go"]:
        log(f"接口模式: OpenCode Go ({resolved_conn['base_url']})")
    log(f"模型: {resolved_conn['model_name']}")
    log(f"{'=' * 60}\n")

    # 准备数据：创建 (text, db_id) 的列表
    texts_with_ids = []
    # 查询需要处理的章节
    if novel_name:
        # 按小说名查询
        novel_list = Novel.select().where(
            (Novel.novel_name == novel_name) &
            (Novel.current_state == 1)
        ).limit(actual_chapter_count)
    else:
        # 按导入顺序查询所有current_state=1的章节
        novel_list = Novel.select().where(
            Novel.current_state == 1
        ).order_by(Novel.create_time.asc(), Novel.id.asc()).limit(actual_chapter_count)

    log(f"找到 {len(novel_list)} 个待处理的章节")

    with open("./asset/prompt.txt", "r", encoding="utf-8") as file:
        prompt_text = file.read()

    # 为每个章节创建 (text, db_id) 元组
    for novel in novel_list:
        text = prompt_text + novel.section_data_json
        texts_with_ids.append((text, novel.id))  # novel.id 是数据库主键

    # 定义解析函数，接收 result 和 db_id
    def custom_parser(result, db_id):
        """自定义解析函数，可以访问数据库ID"""
        content = result.get('content')
        raw_meta = result.get('raw_response') or {}
        finish_reason = raw_meta.get('finish_reason')
        used_model = raw_meta.get('model') or resolved_conn['model_name']

        try:
            get_db().begin()
            # 根据 db_id 查询对应的数据库记录
            novel = Novel.get_by_id(db_id)

            try:
                parse_text_json = extract_json_object(content)
            except Exception as json_exc:
                preview = str(content or "")[:240].replace("\n", " ")
                hint = (
                    "；当前模型触发内容安全过滤，建议更换为 glm-5.3 / minimax-m3.1-flash 等模型"
                    if finish_reason == "content_filter"
                    else ""
                )
                detail = (
                    f"模型未返回有效 JSON (model={used_model}, finish_reason={finish_reason}, "
                    f"preview={preview!r}{hint}): {json_exc}"
                )
                log_error(f"章节 {db_id} JSON 解析失败: {detail}")
                raise ValueError(detail) from json_exc

            if not isinstance(parse_text_json, dict) or "roleList" not in parse_text_json or "sentenceList" not in parse_text_json:
                raise ValueError(
                    f"模型返回 JSON 缺少 roleList/sentenceList 字段 (model={used_model}, keys={list(parse_text_json.keys()) if isinstance(parse_text_json, dict) else type(parse_text_json)})"
                )
                # 查询最大章节次数
            role_chapter_max = Role.select().where(
                Role.novel_name == novel.novel_name
            ).order_by(Role.create_time.asc()).first()

            if not role_chapter_max:
                role_chapter_max_count = 0
            else:
                role_chapter_max_count = role_chapter_max.chapter_count

            log(f"处理章节ID: {db_id}")
            log(f"当前最大章节次数: {role_chapter_max_count}")

            # 遍历获取到的所有角色，将新的角色数据添加到旧的角色数据里
            for role in parse_text_json.get("roleList"):
                # 更新旧的角色数据信息
                old_role = Role.get_or_none(
                    (Role.role_name == role["roleName"]) &
                    (Role.novel_name == novel.novel_name)
                )
                gender = role.get("gender")
                if gender != "男":
                    gender = "女"
                # 如果角色信息不存在，则添加新的角色信息
                role_count_val = int(role.get("count") or 0)
                if not old_role:
                    temp_role = Role.create(
                        role_name=role["roleName"],
                        novel_name=novel.novel_name,
                        role_count=role_count_val,
                        gender=gender,
                        is_bind=False,
                        bind_audio_name="",
                        chapter_count=role_chapter_max_count + 1,
                        presence_rate=role_count_val / 1
                    )
                    log(f"添加新角色: {role['roleName']}, 章节次数: {temp_role.chapter_count}")
                else:
                    # 如果角色存在，则更新角色信息
                    presence_rate = (old_role.role_count + role_count_val) / (role_chapter_max_count + 1)
                    old_role.role_count = old_role.role_count + role_count_val
                    old_role.chapter_count = role_chapter_max_count + 1
                    old_role.save()
                    log(f"更新角色: {role['roleName']}, 新出现次数: {old_role.role_count}")

            # 更新角色章节数最大值
            if role_chapter_max is not None:
                role_chapter_max.chapter_count = role_chapter_max_count + 1
                role_chapter_max.save()
            #更新角色具体的出场率
            role_list = Role.select().where(Role.novel_name == novel.novel_name)
            for new_role in role_list:
                new_role.chapter_count = role_chapter_max_count + 1
                new_role.presence_rate = new_role.role_count / (role_chapter_max_count + 1)
                new_role.save()
            # 保存解析后的章节文本
            novel.after_analysis_data_json = json.dumps(
                parse_text_json.get("sentenceList"),
                ensure_ascii=False
            )
            novel.current_state = 2
            novel.save()

            log(f"章节 {db_id} 处理完成")
            get_db().commit()
        except Exception as e:
            log(f"处理章节 {db_id} 时出错: {e}")
            log_error(f"custom_parser 处理章节失败 (db_id={db_id}): {str(e)}")
            get_db().rollback()
            traceback.print_exc()
            return {
                'error': str(e),
                'success': False
            }

        # 返回解析结果
        return {
            'success': True,
            'length': len(content),
            'word_count': len(content.split()),
            'role_count': len(parse_text_json.get("roleList", [])),
            'sentence_count': len(parse_text_json.get("sentenceList", []))
        }

    # 创建带解析的处理器
    processor_with_parse = DynamicConcurrentProcessorWithParser(config, parser_func=custom_parser)
    processor_with_parse.set_cancel_event(cancel_event)

    # 创建取消监控任务
    cancel_monitor_task = None
    if cancel_event:
        async def monitor_cancel():
            while True:
                if cancel_event.is_set():
                    log(f"解析任务被取消（检测到取消信号）")
                    if log_callback_global:
                        await log_callback_global("解析任务被取消\n")
                    # 取消日志任务
                    log_task.cancel()
                    try:
                        await log_task
                    except asyncio.CancelledError:
                        pass
                    except Exception as e:
                        log_error(f"monitor_cancel 取消日志任务时出错: {str(e)}")
                        pass
                    # 取消处理器任务（这会触发process中的取消逻辑）
                    processor_with_parse.cancel()
                    return
                await asyncio.sleep(0.1)  # 每0.1秒检查一次

        cancel_monitor_task = asyncio.create_task(monitor_cancel())

    try:
        # 检查是否被取消
        if cancel_event and cancel_event.is_set():
            log(f"解析任务被取消（检测到取消信号）")
            if log_callback_global:
                await log_callback_global("解析任务被取消\n")
            return {
                "total": len(texts_with_ids),
                "success_count": 0,
                "fail_count": 0,
                "cancelled": True,
            }

        # 处理文本（传入 (text, db_id) 列表）
        try:
            results_with_parse = await processor_with_parse.process(texts_with_ids)
        except asyncio.CancelledError:
            log(f"解析任务被取消（处理器中断）")
            log_error(f"async_parse_text 解析任务被取消 (asyncio.CancelledError)")
            if log_callback_global:
                await log_callback_global("解析任务被取消\n")
            raise

        # 处理完成后再次检查是否被取消
        if cancel_event and cancel_event.is_set():
            log(f"解析任务在执行后被取消")
            if log_callback_global:
                await log_callback_global("解析任务被取消\n")
            return {
                "total": len(texts_with_ids),
                "success_count": sum(1 for r in results_with_parse if r.get('status') == 'success'),
                "fail_count": sum(1 for r in results_with_parse if r.get('status') != 'success'),
                "cancelled": True,
            }
    except Exception as e:
        log_error(f"async_parse_text 解析过程中出错 (novel_name={novel_name}, chapter_count={chapter_count}): {str(e)}")
        traceback.print_exc()
        raise
    finally:
        # 取消监控任务
        if cancel_monitor_task:
            cancel_monitor_task.cancel()
            try:
                await cancel_monitor_task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                log_error(f"async_parse_text 取消监控任务时出错: {str(e)}")
                pass

    # 查看结果
    for result in results_with_parse:
        if result['status'] == 'success':
            log(f"\n任务 {result['task_id']} (数据库ID: {result['db_id']}) 解析完成")
        else:
            log(f"\n任务 {result['task_id']} (数据库ID: {result['db_id']}) 失败: {result.get('error')}")

    # 处理剩余的日志
    await asyncio.sleep(0.5)  # 等待日志队列中的消息被处理
    while not log_queue.empty():
        try:
            message = log_queue.get_nowait()
            if log_callback_global:
                await log_callback_global(message)
        except queue.Empty:
            break

    # 取消日志处理任务
    log_task.cancel()
    try:
        await log_task
    except asyncio.CancelledError:
        pass

    return {
        "total": len(texts_with_ids),
        "success_count": sum(1 for r in results_with_parse if r.get('status') == 'success'),
        "fail_count": sum(1 for r in results_with_parse if r.get('status') != 'success'),
        "cancelled": False,
        "rate_limit_exhausted": bool(getattr(processor_with_parse, "_rate_limit_exhausted", False)),
        "final_model": processor_with_parse.get_active_model(),
    }

def _get_excluded_fallback_audio_names(novel_name: str) -> tuple[list, list]:
    """获取兜底随机选角时需排除的音色：
    - top_lead_names: 当前小说中出场率最高的男、女角色各自绑定的音频角色名
    - narration_names: 当前小说中“旁白”角色绑定的音频角色名
    """
    top_lead_names = []
    for g in ("男", "女"):
        top_role = (
            Role.select(Role.bind_audio_name)
            .where(
                (Role.novel_name == novel_name)
                & (Role.gender == g)
                & (Role.role_name != "旁白")
                & (Role.bind_audio_name != "")
            )
            .order_by(Role.presence_rate.desc())
            .limit(1)
            .get_or_none()
        )
        if top_role and top_role.bind_audio_name and top_role.bind_audio_name not in top_lead_names:
            top_lead_names.append(top_role.bind_audio_name)

    narration_names = []
    narration_role = (
        Role.select(Role.bind_audio_name)
        .where(
            (Role.novel_name == novel_name)
            & (Role.role_name == "旁白")
            & (Role.bind_audio_name != "")
        )
        .limit(1)
        .get_or_none()
    )
    if narration_role and narration_role.bind_audio_name:
        narration_names.append(narration_role.bind_audio_name)

    return top_lead_names, narration_names


def parse_novel_data_bind_role_audio(text_json,parse_text_json,novel_name):
    """
    根据分片数据和解析后的数据制造成等待生成的章节数据，如果没有绑定角色，则自动绑定角色
    :param text_json: 分片的数据
    :param parse_text_json: 解析后的章节数据
    :return:
    """
    try:
        text_json_list = json.loads(text_json)
        parse_text_json_list = json.loads(parse_text_json)
        #小说对应数据的列表
        novel_data_list = []
        #查询绑定了角色音频的小说角色
        has_bind_audio_role_name_list = Role.select(Role.bind_audio_name).where(
            (Role.novel_name == novel_name)&
            (Role.bind_audio_name != '')
        )
        has_bind_audio_role_names = []
        for role in has_bind_audio_role_name_list:
            if role.bind_audio_name:
                has_bind_audio_role_names.append(role.bind_audio_name)
        # 出场率达不到配置文件数值的配角的绑定音频角色对象，用来保证一整个章节内配角音频相同
        supporting_role_bind_obj = {}
        #为对应的句子绑定角色音频和类型数据
        for i in range(0,len(text_json_list)):
            for parse_text_json in parse_text_json_list:
                #如果句子跟解析文本对应上
                if i == parse_text_json.get("number"):
                    role_name = parse_text_json.get("roleName")
                    gender = parse_text_json.get("gender")
                    _type = parse_text_json.get("identity")
                    if gender != "男":
                        gender = "女"
                    bind_audio_name = ""

                    if _type == "role":
                        # print(f"类型：{_type}，角色名：{role_name}，章节名：{text_json_list[0]['0']}")
                        role = Role.get_or_none(
                            (Role.role_name == role_name) &
                            (Role.novel_name == novel_name)
                        )
                        # 如果大模型解析语句出现类型为ROLE，但role_name等于空的情况
                        if role is None:
                            role = Role(
                                role_name="BUG角色",
                                novel_name=novel_name,
                                gender=gender,
                                type=_type,
                                bind_audio_name="",
                                role_count = 0,
                                is_bind = False,
                                chapter_count = 0,
                                presence_rate = 0
                            )
                        #小说角色没有绑定角色音频
                        if (role.bind_audio_name or "") == "" and supporting_role_bind_obj.get(role_name) is None:
                            # 优先查找未被绑定的符合性别的音频角色
                            not_bind_role_audio_list = RoleAudio.select().where(RoleAudio.gender == gender)
                            if has_bind_audio_role_names:
                                not_bind_role_audio_list = not_bind_role_audio_list.where(
                                    RoleAudio.role_name.not_in(has_bind_audio_role_names)
                                )
                            print(has_bind_audio_role_names)
                            print(f"角色名：{role.role_name}，性别：{gender}，没有绑定音频角色，开始为他分配")
                            random_role_audio = not_bind_role_audio_list.order_by(fn.Random()).limit(1).get_or_none()
                            # 如果还有符合性别的未绑定音色，随机绑定其中一个
                            if random_role_audio:
                                role.bind_audio_name = random_role_audio.role_name
                                bind_audio_name = random_role_audio.role_name
                                print(f"找到未被分配的音频角色，音频角色：{random_role_audio.role_name}")
                            else:
                                # 没有符合的未绑定音色：随机绑定非出场率最高的男/女角色之外的符合性别的角色音色
                                top_lead_names, narration_names = _get_excluded_fallback_audio_names(novel_name)
                                excluded_all = list(dict.fromkeys(top_lead_names + narration_names))
                                fallback_query = RoleAudio.select().where(RoleAudio.gender == gender)
                                if excluded_all:
                                    fallback_query = fallback_query.where(
                                        RoleAudio.role_name.not_in(excluded_all)
                                    )
                                temp_audio_role = fallback_query.order_by(fn.Random()).limit(1).get_or_none()
                                if temp_audio_role is None and top_lead_names:
                                    temp_audio_role = (
                                        RoleAudio.select()
                                        .where(
                                            (RoleAudio.gender == gender)
                                            & RoleAudio.role_name.not_in(top_lead_names)
                                        )
                                        .order_by(fn.Random())
                                        .limit(1)
                                        .get_or_none()
                                    )
                                if temp_audio_role is None:
                                    temp_audio_role = RoleAudio.select().where(RoleAudio.gender == gender).order_by(fn.Random()).limit(1).get_or_none()
                                if temp_audio_role is None:
                                    temp_audio_role = RoleAudio.select().order_by(fn.Random()).limit(1).get_or_none()
                                if temp_audio_role is not None:
                                    role.bind_audio_name = temp_audio_role.role_name
                                    bind_audio_name = temp_audio_role.role_name
                                    print(f"未找到未绑定音色，已随机分配非最高出场率主角外的符合性别音频角色：{temp_audio_role.role_name}")
                                else:
                                    bind_audio_name = ""

                            #为出场率大于阈值的角色绑定音频
                            bind_audio_threshold = load_config(config_path, "bind_audio_presence_rate")
                            if bind_audio_threshold is None:
                                bind_audio_threshold = 0.15
                            if role.role_name != "BUG角色" and bind_audio_name and role.presence_rate > bind_audio_threshold:
                                role.bind_audio_name = bind_audio_name
                                role.is_bind = True
                                log(f"角色 {role.role_name} 的出场率为 {str(role.presence_rate)},大于{str(bind_audio_threshold*100)}%，为他/她绑定音频角色：{bind_audio_name}")
                                print(f"角色 {role.role_name} 的出场率为 {str(role.presence_rate)},大于{str(bind_audio_threshold*100)}%，为他/她绑定音频角色：{bind_audio_name}")
                                role.save()
                                if bind_audio_name not in has_bind_audio_role_names:
                                    has_bind_audio_role_names.append(bind_audio_name)
                            #     给达不到出场率要求的配角复用本章音频角色
                            elif role.role_name != "BUG角色" and bind_audio_name and supporting_role_bind_obj.get(role.role_name) is None:
                                supporting_role_bind_obj[role.role_name] = bind_audio_name
                        elif (role.bind_audio_name or "") != "":
                            bind_audio_name = role.bind_audio_name
                        else:
                            bind_audio_name = supporting_role_bind_obj.get(role.role_name) or ""
                            print(f"配角 {role.role_name} 出场率小于配置文件，本章复用音频角色：{bind_audio_name}")
                            log(f"配角 {role.role_name} 出场率小于配置文件，本章复用音频角色：{bind_audio_name}")
                    #如果小说角色绑定了角色音频
                    temp_obj = {
                        "role_name": role_name,
                        "text": text_json_list[i].get(str(i)),
                        "type": _type,
                        "bind_role_audio_name": bind_audio_name
                    }
                    novel_data_list.append(temp_obj)
                    break
        return novel_data_list
    except Exception as e:
        log_error(f"parse_novel_data_bind_role_audio 绑定角色音频失败 (novel_name={novel_name}): {str(e)}")
        traceback.print_exc()
        return []
