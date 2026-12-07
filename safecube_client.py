"""Safecube Sandbox HTTP 客户端：负责请求、认证和错误分类，不做业务映射。"""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

from dotenv import dotenv_values
import requests


ENDPOINT = "https://api.sinay.ai/container-tracking/api/v2/shipment"
STATIC_NUMBERS = ("ZZZZ0000000", "ZZZZ0000001", "ZZZZ0000002")
DYNAMIC_NUMBERS = ("ZZZZ100000", "ZZZZ200000", "ZZZZ300000")
SANDBOX_NUMBERS = STATIC_NUMBERS + DYNAMIC_NUMBERS + tuple(
    f"{number}{stage}" for number in DYNAMIC_NUMBERS for stage in range(1, 8)
)
NO_DATA = {"SEALINE_HASNT_PROVIDE_INFO", "UNABLE_TO_FIND_SHIPMENT"}


class SafecubeError(Exception):
    """可供调用端处理的错误；只包含类别、HTTP 状态和经过校验的错误码。"""

    def __init__(self, kind, message, *, http_status=None, code=None):
        self.kind = kind
        self.http_status = http_status
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class ShipmentResponse:
    query_number: str
    payload: dict
    raw_text: str
    http_status: int
    fetched_at: str
    no_data_reason: str | None = None


class SafecubeClient:
    """只请求官方 Sandbox 编号，不跟随跳转、不自动重试。"""

    def __init__(self, api_key, *, session=None):
        self._key = (api_key or "").strip()
        if not self._key:
            raise SafecubeError("configuration", "请在项目 .env 中填写 SAFECUBE_API_KEY。")
        self._owns_session = session is None
        self._session = requests.Session() if session is None else session

    @classmethod
    def from_env(cls, path=None):
        """从指定文件或本项目的 .env 读取 Key；不输出或复制凭据。"""
        # Explicit files remain isolated for diagnostics and tests. Deployments may inject a secret.
        if path is None and "SAFECUBE_API_KEY" in os.environ:
            return cls(os.environ["SAFECUBE_API_KEY"])
        path = Path(path) if path is not None else Path(__file__).with_name(".env")
        key = dotenv_values(path, interpolate=False).get("SAFECUBE_API_KEY")
        return cls(key)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self._owns_session:
            self._session.close()

    def get_shipment(self, number):
        """请求一次货件。无数据返回显式结果；请求或服务错误抛 SafecubeError。"""
        if number not in SANDBOX_NUMBERS:
            raise SafecubeError("validation", "当前只允许官方列出的 Sandbox 测试编号。")
        try:
            response = self._session.get(
                ENDPOINT, params={"shipmentNumber": number, "route": "true", "ais": "true"},
                headers={"API_KEY": self._key, "Accept": "application/json"},
                timeout=(5, 60), allow_redirects=False,
            )
        except requests.Timeout:
            raise SafecubeError("timeout", "Safecube 请求超时。") from None
        except requests.RequestException:
            raise SafecubeError("network", "Safecube 网络请求失败。") from None

        status, raw = response.status_code, response.text
        fetched = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            data = response.json() if raw.strip() else {}
        except ValueError:
            data = None
        if self._key in raw or (data is not None and self._key in json.dumps(data, ensure_ascii=False)):
            raise SafecubeError("invalid_response", "响应包含凭据，已阻止输出。", http_status=status)
        message = data.get("message") if isinstance(data, dict) else None
        code = message if isinstance(message, str) and re.fullmatch(r"[A-Z0-9_]{1,80}", message) else None

        if status in (401, 403, 429):
            kind, message = {
                401: ("authentication", "API Key 无效。"),
                403: ("authentication", "API Key 或工作区权限不足。"),
                429: ("rate_limit", "Safecube 请求超出频率限制。"),
            }[status]
            if code == "NO_CREDITS_LEFT":
                kind, message = "quota", "工作区无可用额度。"
            raise SafecubeError(kind, message, http_status=status, code=code)
        if status in (200, 404) and code in NO_DATA:
            return ShipmentResponse(number, data, raw, status, fetched, code)
        if not 200 <= status < 300 or (isinstance(data, dict) and "errorCode" in data):
            raise SafecubeError("provider", "Safecube 返回货件查询错误。", http_status=status, code=code)
        if not isinstance(data, dict):
            raise SafecubeError("invalid_response", "响应不是 JSON 对象。", http_status=status)
        meta = data.get("metadata")
        route, containers = data.get("route"), data.get("containers")
        has_status = isinstance(meta, dict) and bool(meta.get("shippingStatus"))
        has_containers = isinstance(containers, list) and any(
            isinstance(item, dict) and (item.get("number") or item.get("events")) for item in containers
        )
        has_ports = isinstance(route, dict) and any(
            isinstance(port, dict) and (port.get("location") or port.get("date") or port.get("predictiveEta"))
            for port in route.values()
        )
        if not (has_status or has_containers or has_ports):
            return ShipmentResponse(number, data, raw, status, fetched, "EMPTY_TRACKING_DATA")
        return ShipmentResponse(number, data, raw, status, fetched)
