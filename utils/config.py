import json
import os
import uuid
from pathlib import Path
from typing import Dict, Optional

ROOT_DIR = os.getcwd()

OPENCODE_GO_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
OPENCODE_GO_ANTHROPIC_BASE_URL = "https://opencode.ai/inference/go/anthropic"
OPENCODE_GO_USER_AGENT = "lively-deepseek/1.0"
# 部分模型（如 hy4-flash）会对暗黑奇幻章节触发上游内容安全过滤 (content_filter)，
# 以下 OpenCode Go 同套餐备用模型实测可稳定返回合法 JSON，仅在触发内容过滤时按序回退。
OPENCODE_GO_CONTENT_FILTER_FALLBACK_MODELS = (
    "deepseek-v4.1-flash", # DeepSeek V4.1 Flash 1017: Go $100 / Plus $200, $0.15/$0.60 per 1M -> ~60,606 次/月 (~12.1万/Plus)
    "qwen3.8-flash",       # Go $30 / Plus $90, $0.15/$0.47 per 1M -> ~21,583 次/月 (~6.5万/Plus)
    "glm-5.3",             # Go $200 / Plus $400, $1.40/$4.40 per 1M -> ~15,385 次/月 (~3.1万/Plus)
    "minimax-m3.1-flash",  # Go $20 / Plus $80, $0.15/$0.60 per 1M -> ~12,121 次/月 (~4.8万/Plus)
)


def parse_model_list_str(raw: Optional[str]) -> list:
    """将英文逗号或中文逗号分隔的模型列表字符串清洗为去重且保持输入顺序的列表。"""
    normalized = str(raw or "").replace("，", ",").replace("\n", ",")
    seen = set()
    result = []
    for part in normalized.split(","):
        name = part.strip()
        if name and name not in seen:
            seen.add(name)
            result.append(name)
    return result


def _resolve_primary_model_name(config_data: Dict, primary_model: Optional[str] = None) -> tuple:
    """提取规整后的主模型名与是否 OpenCode Go 模式。"""
    is_opencode_go = bool(config_data.get("is_opencode_go", False))
    primary = str(
        primary_model if primary_model is not None else (config_data.get("model_name") or "")
    ).strip()
    if is_opencode_go and primary.startswith("opencode-go/"):
        primary = primary[len("opencode-go/"):]
    return is_opencode_go, primary


def _normalize_candidate_models(raw_custom: str, is_opencode_go: bool, primary: str) -> list:
    """将用户输入的逗号分隔模型列表规整化（去前缀/去重/剔除当前主模型/保持原序）。"""
    parsed = parse_model_list_str(raw_custom)
    models = []
    for item in parsed:
        clean_item = item[len("opencode-go/"):] if (is_opencode_go and item.startswith("opencode-go/")) else item
        if clean_item and clean_item != primary and clean_item not in models:
            models.append(clean_item)
    return models


def resolve_content_filter_fallback_models(
    config_data: Dict,
    primary_model: Optional[str] = None,
) -> list:
    """解析 AI 拒绝回答时的备用重试模型顺序。

    - 若用户在系统设置中填写了 `content_filter_retry_models`（逗号分隔），无论是否开启 OpenCode Go，
      均严格按输入顺序返回这些备用模型（自动剔除当前主模型避免无效自重试）。
    - 若未填写自定义列表，仅在开启 OpenCode Go 时回退到系统内置列表 `OPENCODE_GO_CONTENT_FILTER_FALLBACK_MODELS`。
    """
    is_opencode_go, primary = _resolve_primary_model_name(config_data, primary_model)
    raw_custom = str(config_data.get("content_filter_retry_models") or "").strip()
    if raw_custom:
        return _normalize_candidate_models(raw_custom, is_opencode_go, primary)
    if is_opencode_go:
        return [model for model in OPENCODE_GO_CONTENT_FILTER_FALLBACK_MODELS if model != primary]
    return []


def resolve_rate_limit_fallback_models(
    config_data: Dict,
    primary_model: Optional[str] = None,
) -> list:
    """解析 429 用量超限时的全局切换备用模型列表（仅以用户在系统设置中填写的为准，留空则返回空列表）。"""
    is_opencode_go, primary = _resolve_primary_model_name(config_data, primary_model)
    raw_custom = str(config_data.get("rate_limit_retry_models") or "").strip()
    if not raw_custom:
        return []
    return _normalize_candidate_models(raw_custom, is_opencode_go, primary)


def resolve_llm_connection(
    config_data: Dict,
    protocol: str = "openai",
    session_id: Optional[str] = None,
) -> Dict:
    """根据是否启用 OpenCode Go 套餐解析请求的 base_url、model_name 与请求头。"""
    is_opencode_go = bool(config_data.get("is_opencode_go", False))
    api_key = str(config_data.get("api_key") or "").strip()
    model_name = str(config_data.get("model_name") or "").strip()

    if is_opencode_go:
        if model_name.startswith("opencode-go/"):
            model_name = model_name[len("opencode-go/"):]
        base_url = OPENCODE_GO_ANTHROPIC_BASE_URL if protocol == "anthropic" else OPENCODE_GO_BASE_URL
        resolved_session = session_id or f"ses_{uuid.uuid4().hex[:24]}"
        return {
            "is_opencode_go": True,
            "api_key": api_key,
            "base_url": base_url,
            "model_name": model_name,
            "default_headers": {
                "User-Agent": OPENCODE_GO_USER_AGENT,
                "x-opencode-session": resolved_session,
            },
        }

    raw_base_url = str(config_data.get("base_url") or "https://api.openai.com/v1").strip()
    return {
        "is_opencode_go": False,
        "api_key": api_key,
        "base_url": raw_base_url,
        "model_name": model_name,
        "default_headers": None,
    }

def deep_find(obj, target_attr):
    if hasattr(obj, target_attr):
        return getattr(obj, target_attr)

    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == target_attr:
                return value
            result = deep_find(value, target_attr)
            if result is not None:
                return result

    elif isinstance(obj, (list, tuple)):
        for item in obj:
            result = deep_find(item, target_attr)
            if result is not None:
                return result

    return None

def load_config(path,field):
    with open(path,'r+',encoding="utf-8") as file:
        config = json.load(file)
    try:
        field = deep_find(config, field)
        return field
    except Exception as e:
        print(e)
        return None

