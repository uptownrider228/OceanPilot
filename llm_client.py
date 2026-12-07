"""Chat Completions 兼容层：只向 Agent 暴露通用消息、调用和 Token 统计。"""

from dataclasses import dataclass
import json
import re

import openai


class LLMError(Exception):
    """已清理的 HTTP / 协议错误，不包含请求内容或供应商响应文本。"""

    def __init__(self, kind, message, *, status=None, code=None, request_id=None):
        self.kind, self.status, self.code = kind, status, code
        self.request_id = request_id
        super().__init__(message)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def message(self):
        return {"id": self.id, "type": "function", "function": {"name": self.name, "arguments": self.arguments}}


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def __add__(self, other):
        return Usage(self.prompt_tokens + other.prompt_tokens, self.completion_tokens + other.completion_tokens,
                     self.total_tokens + other.total_tokens)


@dataclass(frozen=True)
class ModelReply:
    text: str = ""
    calls: tuple[ToolCall, ...] = ()
    usage: Usage | None = None
    finish_reason: str | None = None


def _count(value):
    return value if type(value) is int and value >= 0 else 0


class OpenAICompatibleClient:
    def __init__(self, profile):
        self._profile = profile
        self._sdk = openai.OpenAI(
            api_key=profile.api_key, base_url=profile.base_url, max_retries=0,
            http_client=openai.DefaultHttpxClient(follow_redirects=False),
        )

    def close(self):
        self._sdk.close()

    def complete(self, messages, tools, *, timeout):
        options = {"model": self._profile.model, "messages": messages, "stream": False,
                   "n": 1, "max_tokens": 1200, "timeout": timeout}
        if tools:
            options.update(tools=tools, tool_choice="auto")
        if self._profile.extra_body:
            options["extra_body"] = self._profile.extra_body
        try:
            response = self._sdk.chat.completions.create(**options)
        except openai.APITimeoutError:
            raise LLMError("timeout", "模型请求超时。") from None
        except openai.APIConnectionError:
            raise LLMError("network", "连接模型服务失败。") from None
        except openai.APIStatusError as error:
            status = error.status_code
            kind = "auth" if status in (401, 403) else "rate_limit" if status == 429 else "provider"
            body = error.body if isinstance(error.body, dict) else {}
            detail = body.get("error", body)
            code = detail.get("code") if isinstance(detail, dict) else None
            if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", code) or self._profile.api_key in code:
                code = None
            headers = error.response.headers
            request_id = (headers.get("x-request-id") or headers.get("x-dashscope-request-id")
                          or body.get("request_id") or error.request_id)
            if (not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", request_id)
                    or self._profile.api_key in request_id or request_id.startswith("sk-")):
                request_id = None
            raise LLMError(kind, f"模型服务返回 HTTP {status}。", status=status,
                           code=code, request_id=request_id) from None
        except (openai.OpenAIError, TypeError, ValueError):
            raise LLMError("protocol", "模型请求或响应格式不兼容。") from None
        try:
            choice = response.choices[0]
            msg = choice.message
            calls = tuple(ToolCall(x.id, x.function.name, x.function.arguments) for x in msg.tool_calls or ())
            if any(not all(isinstance(v, str) for v in (c.id, c.name, c.arguments)) or not c.id for c in calls):
                raise ValueError
            u = response.usage
            usage = Usage(*map(_count, (u.prompt_tokens, u.completion_tokens, u.total_tokens))) if u else None
            text = msg.content or ""
            if not isinstance(text, str):
                raise ValueError
            # Do not return provider objects, reasoning_content or vendor-specific extensions.
            if self._profile.api_key in text or any(
                self._profile.api_key in value for call in calls for value in (call.id, call.name, call.arguments)
            ):
                raise ValueError
            return ModelReply(text, calls, usage, choice.finish_reason)
        except (AttributeError, IndexError, TypeError, ValueError):
            raise LLMError("protocol", "模型没有返回可用的通用消息。") from None


def verify_model(registry, model_id, *, client_factory=OpenAICompatibleClient, timeout=20):
    """用无业务数据的探针验证完整工具往返，成功后才开放模型。"""
    profile = registry.candidate(model_id)
    registry.clear_verified(profile.id)
    client = client_factory(profile)
    messages = [
        {"role": "system", "content": "For this protocol test, invoke probe_echo with text=ping first. "
                                         "After reading the tool reply, output only its value, with no punctuation."},
        {"role": "user", "content": "Run the tool-calling protocol test."},
    ]
    schema = [{"type": "function", "function": {
        "name": "probe_echo", "description": "Return a protocol test marker.",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                       "required": ["text"], "additionalProperties": False},
    }}]
    try:
        first = client.complete(messages, schema, timeout=timeout)
        if len(first.calls) != 1:
            raise LLMError("verification", "模型未按要求返回原生工具调用。")
        call = first.calls[0]
        try:
            args = json.loads(call.arguments)
        except ValueError:
            args = None
        if not call.id or call.name != "probe_echo" or args != {"text": "ping"}:
            raise LLMError("verification", "模型工具探针参数不匹配。")
        marker = "LOGISTICS_PROBE_OK"
        messages.extend([
            {"role": "assistant", "content": None, "tool_calls": [call.message()]},
            {"role": "tool", "tool_call_id": call.id, "content": json.dumps({"value": marker})},
        ])
        second = client.complete(messages, [], timeout=timeout)
        if second.calls or second.text.strip() != marker:
            raise LLMError("verification", "模型未确认收到工具结果。")
        registry.mark_verified(profile.id)
        return (first.usage or Usage()) + (second.usage or Usage()) if first.usage or second.usage else None
    finally:
        client.close()
