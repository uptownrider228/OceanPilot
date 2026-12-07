"""从操作者配置建立模型注册表；每次进程启动后需实际验证。"""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from dotenv import dotenv_values


class ModelConfigError(Exception):
    """适合直接显示的模型配置错误，不回显配置值。"""


@dataclass(frozen=True)
class ModelProfile:
    id: str
    provider: str
    model: str
    base_url: str = field(repr=False)
    api_key: str = field(repr=False)
    extra_body: dict = field(default_factory=dict, repr=False)


class ModelRegistry:
    def __init__(self, profiles, default_id):
        self._profiles = {profile.id: profile for profile in profiles}
        self.default_id = default_id
        self._verified = set()
        if len(self._profiles) != len(profiles) or default_id not in self._profiles:
            raise ModelConfigError("模型配置存在重复 ID 或默认 ID 无效。")

    def candidate(self, model_id=None):
        """取白名单中配置的模型；用于探测，不代表可参与会话。"""
        model_id = self.default_id if model_id is None else model_id
        if not isinstance(model_id, str) or model_id not in self._profiles:
            raise ModelConfigError("该模型不在本地配置的白名单中。")
        return self._profiles[model_id]

    def mark_verified(self, model_id):
        self._verified.add(self.candidate(model_id).id)

    def clear_verified(self, model_id):
        self._verified.discard(self.candidate(model_id).id)

    def select(self, model_id=None):
        """仅返回当前进程完成真实（或测试适配器）工具探测的配置。"""
        profile = self.candidate(model_id)
        if profile.id not in self._verified:
            raise ModelConfigError("该模型尚未通过本进程的工具调用验证。")
        return profile

    def models(self):
        return [{"id": p.id, "provider": p.provider, "model": p.model, "verified": p.id in self._verified}
                for p in self._profiles.values()]


def _make_profile(values):
    keys = ("id", "provider", "model", "base_url", "api_key")
    if any(not isinstance(values.get(k), str) or not values[k].strip() for k in keys):
        raise ModelConfigError("模型配置不完整：需要 ID、Provider、Model、Base URL 和 API Key。")
    clean = {k: values[k].strip() for k in keys}
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", clean["id"]):
        raise ModelConfigError("模型 ID 只接受字母、数字、下划线、短横线和点。")
    try:
        url = urlsplit(clean["base_url"])
        _ = url.port
    except ValueError:
        raise ModelConfigError("Base URL 格式无效。") from None
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or any(ch.isspace() for ch in clean["base_url"])):
        raise ModelConfigError("Base URL 必须是无凭证、查询参数和片段的 HTTPS 地址。")
    extra = values.get("extra_body", {})
    reserved = {"model", "messages", "tools", "tool_choice", "timeout", "stream", "max_tokens",
                "max_completion_tokens", "n", "api_key", "base_url", "parallel_tool_calls",
                "extra_headers", "extra_query", "extra_body", "response_format", "stop"}
    if not isinstance(extra, dict) or reserved.intersection(extra):
        raise ModelConfigError("extra_body 只用于供应商扩展，不能覆盖标准请求参数。")
    return ModelProfile(**clean, extra_body=dict(extra))


def load_model_registry(env_path=None, catalog_path=None):
    """加载 .env 默认档和可选本地 catalog；额外档只引用凭证变量名。"""
    env_path = Path(env_path or Path(__file__).resolve().with_name(".env"))
    config = {**dotenv_values(env_path, interpolate=False), **os.environ}
    env_names = ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL", "LLM_API_KEY")
    missing = [name for name in env_names if not (config.get(name) or "").strip()]
    if missing:
        raise ModelConfigError(f"请在项目 .env 补齐：{'、'.join(missing)}。")
    default_id = (config.get("LLM_MODEL_ID") or "default").strip()
    try:
        extra = json.loads(config.get("LLM_EXTRA_BODY") or "{}")
    except ValueError:
        raise ModelConfigError("LLM_EXTRA_BODY 需要合法 JSON 对象。") from None
    profiles = [_make_profile(dict(zip(("provider", "model", "base_url", "api_key"),
                                       (config[k] for k in env_names)), id=default_id, extra_body=extra))]
    catalog = Path(catalog_path or env_path.with_name("llm_models.local.json"))
    if catalog.exists():
        try:
            data = json.loads(catalog.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ModelConfigError("本地模型目录不是有效 JSON。") from None
        entries = data.get("models") if isinstance(data, dict) else None
        if not isinstance(entries, list) or any(not isinstance(e, dict) or "api_key" in e for e in entries):
            raise ModelConfigError("本地模型目录需要 models 列表，并用 api_key_env 引用凭据。")
        for entry in entries:
            variable = entry.get("api_key_env")
            if not isinstance(variable, str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", variable):
                raise ModelConfigError("额外模型缺少有效的 api_key_env。")
            if not variable.startswith("LLM_"):
                raise ModelConfigError("额外模型的凭据变量必须以 LLM_ 开头。")
            profiles.append(_make_profile({**entry, "api_key": config.get(variable)}))
    return ModelRegistry(profiles, default_id)
