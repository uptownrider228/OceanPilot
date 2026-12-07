"""飞书普通电子表格的只读 CLI 适配器。"""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from dotenv import dotenv_values


class FeishuError(Exception):
    """用于程序提示的飞书读取错误，不包含命令输出或凭据。"""


@dataclass
class SheetGrid:
    """适配器边界：工作表名、可核对的修订版，以及原始行号和单元格值。"""

    sheet_name: str
    revision: int | None
    rows: list[tuple[int, list]]


def _column_name(n):
    name = ""
    while n:
        n, digit = divmod(n - 1, 26)
        name = chr(65 + digit) + name
    return name


class FeishuCliReader:
    """只执行 workbook-info 和 cells-get；不持有飞书 Token 凭证。"""

    def __init__(self, spreadsheet_token, sheet_name="模拟出口台账", *, executable="lark-cli"):
        self._token = spreadsheet_token.strip()
        self._sheet_name = sheet_name.strip()
        self._executable = executable
        if not self._token or not self._sheet_name:
            raise FeishuError("请在项目 .env 配置飞书表格标识和工作表名称。")

    @classmethod
    def from_env(cls, path=None):
        config = dotenv_values(path or Path(__file__).resolve().with_name(".env"), interpolate=False)
        token = os.environ.get("FEISHU_SPREADSHEET_TOKEN") or config.get("FEISHU_SPREADSHEET_TOKEN") or ""
        sheet = os.environ.get("FEISHU_SHEET_NAME") or config.get("FEISHU_SHEET_NAME") or "模拟出口台账"
        return cls(token, sheet)

    def _run(self, command, extra=(), *, cwd=None):
        if command not in ("+workbook-info", "+cells-get"):
            raise FeishuError("该适配器只支持已配置的只读命令。")
        env = os.environ.copy()
        env.pop("SAFECUBE_API_KEY", None)
        env.update(LARKSUITE_CLI_NO_UPDATE_NOTIFIER="1", LARKSUITE_CLI_NO_SKILLS_NOTIFIER="1")
        args = [self._executable, "sheets", command, "--spreadsheet-token", self._token,
                "--as", "user", "--format", "json", *extra]
        try:
            result = subprocess.run(args, cwd=cwd, env=env, capture_output=True,
                                    encoding="utf-8", timeout=60, check=False)
        except FileNotFoundError:
            raise FeishuError("找不到 lark-cli，请确认 CLI 已安装并在 PATH 中。") from None
        except subprocess.TimeoutExpired:
            raise FeishuError("飞书 CLI 读取超时，请稍后再试。") from None
        except OSError:
            raise FeishuError("飞书 CLI 启动失败。") from None
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            raise FeishuError("飞书 CLI 未返回可读的 JSON。") from None
        if (result.returncode or not isinstance(payload, dict) or payload.get("ok") is not True
                or not isinstance(payload.get("data"), dict)):
            raise FeishuError("飞书读取失败，请检查 lark-cli 登录状态、表格权限及配置。")
        return payload["data"]

    def read_grid(self):
        """按实际工作表边界读；跨批次发现修订版变化就中止，不拼接旧数据。"""
        book = self._run("+workbook-info")
        matches = [s for s in book.get("sheets", []) if s.get("sheet_name") == self._sheet_name
                   and s.get("resource_type") == "sheet"]
        if len(matches) != 1:
            raise FeishuError("没有找到唯一匹配的飞书普通工作表，请检查 FEISHU_SHEET_NAME。")
        sheet = matches[0]
        row_count, column_count = sheet.get("row_count"), sheet.get("column_count")
        if not (type(row_count) is int and row_count >= 0 and type(column_count) is int and column_count >= 1
                and sheet.get("sheet_id")):
            raise FeishuError("飞书未返回可用的工作表尺寸。")
        revision, rows = book.get("revision"), []
        batch = max(1, min(250, 5000 // column_count))
        last_column = _column_name(column_count)
        with TemporaryDirectory(prefix="logistics-feishu-") as tmp:
            for first in range(1, row_count + 1, batch):
                last = min(first + batch - 1, row_count)
                filename = f"rows-{first}.json"
                receipt = self._run("+cells-get", (
                    "--sheet-id", sheet["sheet_id"], "--range", f"A{first}:{last_column}{last}",
                    "--include", "value,style", "--output-path", filename,
                ), cwd=tmp)
                if receipt.get("complete") is not True:
                    raise FeishuError("飞书返回的数据被截断，未使用半截台账。")
                try:
                    payload = json.loads((Path(tmp) / filename).read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    raise FeishuError("飞书 CLI 未保存可读的单元格数据。") from None
                if payload.get("has_more") or len(payload.get("ranges", [])) != 1:
                    raise FeishuError("飞书返回的读取范围不完整。")
                if revision is not None and payload.get("revision") != revision:
                    raise FeishuError("飞书在读取时发生变化，请重跑以获取同一版本。")
                area = payload["ranges"][0]
                indices, matrix = area.get("row_indices"), area.get("cells")
                if (area.get("truncated") or indices != list(range(first, last + 1))
                        or area.get("col_indices") != [_column_name(n) for n in range(1, column_count + 1)]
                        or not isinstance(matrix, list) or len(matrix) != len(indices)
                        or any(not isinstance(r, list) or len(r) != column_count for r in matrix)):
                    raise FeishuError("飞书单元格范围与请求不一致。")
                rows.extend(
                    (n, [cell.get("value") if isinstance(cell, dict) else None for cell in values])
                    for n, values in zip(indices, matrix)
                )
        return SheetGrid(self._sheet_name, revision, rows)
