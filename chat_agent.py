"""International Logistics Agent 的命令行入口。"""

import argparse
import json
import sys

from agent_loop import LogisticsAgent
from llm_client import LLMError, verify_model
from llm_config import ModelConfigError, load_model_registry


def _usage(usage):
    if usage is None:
        return "Token：供应商未返回统计"
    return f"Token：输入 {usage.prompt_tokens}，输出 {usage.completion_tokens}，总计 {usage.total_tokens}"


def _print_turn(turn):
    print(turn.text)
    for call in turn.calls:
        trace = {"name": call.name, "arguments": call.arguments, "result": call.result,
                 "status": call.status, "elapsed_ms": call.elapsed_ms}
        print("[工具] " + json.dumps(trace, ensure_ascii=False), file=sys.stderr)
    stats = f"LLM 请求 {turn.llm_requests} · Safecube 请求 {turn.tool_io.safecube_requests}"
    print(f"[本轮] 模型 {turn.model_id} · {turn.status} · {turn.elapsed_ms} ms · "
          f"{stats} · {_usage(turn.usage)}", file=sys.stderr)
    if turn.llm_http_status:
        print(f"[模型错误] HTTP {turn.llm_http_status} · 错误码 {turn.llm_error_code or '未返回'} · "
              f"Request ID {turn.llm_request_id or '未返回'}", file=sys.stderr)


def _probe(registry, model_id):
    try:
        usage = verify_model(registry, model_id)
    except LLMError as error:
        info = " / ".join(str(v) for v in (error.status, error.code, error.request_id) if v is not None)
        print(f"模型验证未通过：{error}" + (f" [{info}]" if info else ""), file=sys.stderr)
        return "forbidden" if error.status == 403 else "failed"
    except ModelConfigError as error:
        print(error, file=sys.stderr)
        return "failed"
    print(f"模型工具往返已验证：{model_id} · LLM 请求 2 · {_usage(usage)}", file=sys.stderr)
    return "ok"


def _read_submission():
    """普通输入一行一问；/paste 直到 /send 才提交一条完整消息。"""
    line = input("> ").strip()
    if line != "/paste":
        return line, "\n" not in line and "\r" not in line

    print("多行模式：粘贴或输入完整问题，在单独一行输入 /send 提交，/cancel 取消。")
    lines, length, too_long = [], 0, False
    while True:
        fragment = input("... ")
        if fragment.strip() == "/cancel":
            print("已取消多行输入。")
            return "", False
        if fragment.strip() == "/send":
            if too_long:
                raise ValueError("多行问题最多 3000 字，请缩短后重新输入。")
            return "\n".join(lines).strip(), False
        length += len(fragment) + bool(lines)
        if length > 3000:
            too_long = True
        elif not too_long:
            lines.append(fragment)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="本地配置的模型 ID，不是 API 地址")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify-only", action="store_true", help="只做不含业务数据的真实工具协议探测")
    mode.add_argument("--models", action="store_true", help="列出本地已配置的候选模型，不发请求")
    mode.add_argument("--ask", help="验证模型并执行一次自然语言查询")
    args = parser.parse_args()
    try:
        registry = load_model_registry()
        chosen = registry.candidate(args.model).id
    except ModelConfigError as error:
        print(error, file=sys.stderr)
        return 2
    if args.models:
        print(json.dumps(registry.models(), ensure_ascii=False, indent=2))
        return 0
    outcome = _probe(registry, chosen)
    if outcome == "forbidden":
        return 1  # 不在同一进程重复请求遭到拒绝的模型。
    verified = outcome == "ok"
    if args.verify_only:
        return 0 if verified else 1
    if args.ask and not verified:
        return 1
    agent = LogisticsAgent(registry)
    try:
        if verified:
            agent.switch_model(chosen)
        if args.ask:
            result = agent.ask(args.ask)
            _print_turn(result)
            return 0 if result.status == "ok" else 1
        print("物流助手（只读沙盒）· /paste 多行输入 · /new 新对话 · /models 模型列表 · "
              "/verify ID 验证 · /model ID 切换 · /quit 退出")
        while True:
            try:
                line, is_command = _read_submission()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            except ValueError as error:
                print(error, file=sys.stderr)
                continue
            if not line:
                continue
            parts = line.split(maxsplit=1) if is_command else []
            command, arg = parts[0] if parts else "", parts[1] if len(parts) == 2 else None
            try:
                if command in ("/quit", "/exit"):
                    break
                if command == "/new":
                    agent.reset()
                    print("已新建对话。")
                elif command == "/models":
                    for model in registry.models():
                        state = "已验证，可用" if model["verified"] else "候选，未验证"
                        print(f"{model['id']} · {model['provider']} / {model['model']} · {state}")
                elif command in ("/verify", "/model"):
                    if not arg:
                        print("请填写已配置的模型 ID。", file=sys.stderr)
                    elif command == "/verify":
                        if _probe(registry, arg) == "forbidden":
                            return 1
                    else:
                        print(f"当前模型：{agent.switch_model(arg)}（保留对话）")
                elif command in ("/send", "/cancel"):
                    print("请先输入 /paste 进入多行模式。", file=sys.stderr)
                elif command.startswith("/"):
                    print("未知命令。", file=sys.stderr)
                else:
                    turn = agent.ask(line)
                    _print_turn(turn)
                    if turn.llm_http_status == 403:
                        return 1
            except (ModelConfigError, ValueError) as error:
                print(error, file=sys.stderr)
        return 0
    finally:
        agent.close()


if __name__ == "__main__":
    raise SystemExit(main())
