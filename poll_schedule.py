#!/usr/bin/env python3
"""独立运行的 Safecube Sandbox 船期轮询：只读接口、写本地 ETA 历史、逐行 JSON 输出。"""

import argparse
import json
import math
from pathlib import Path
import re
import time

from logistics_tools import track_container
from safecube_client import SANDBOX_NUMBERS, SafecubeClient, SafecubeError
from schedule_monitor import EtaHistory, ScheduleHistoryError


DEFAULT_INTERVAL = 900.0
MIN_REQUEST_GAP = 1.1  # Provider: 10 requests per 10 seconds, per key and API.
_SANDBOX = frozenset(SANDBOX_NUMBERS)
_STOP_KINDS = {"authentication", "configuration", "quota", "rate_limit"}
_SAFE_FIELD = re.compile(r"[A-Za-z0-9_]{1,80}\Z")


def _stdout(event):
    print(json.dumps(event, ensure_ascii=False, allow_nan=False), flush=True)


def _observation(record):
    """只输出本次/上次的精简观察，不回显原始 HTTP 或完整历史。"""
    if not record:
        return None
    return {k: record.get(k) for k in ("query_number", "pinned_stage", "queried_at", "data_updated_at", "eta", "data_status")
            if k in record}


def _fetch_error(error):
    return {"kind": error.kind if isinstance(error.kind, str) and _SAFE_FIELD.fullmatch(error.kind)
            else "provider", "http_status": error.http_status if type(error.http_status) is int else None,
            "code": error.code if isinstance(error.code, str) and _SAFE_FIELD.fullmatch(error.code) else None}


def poll(numbers, *, store, cycles=1, interval=DEFAULT_INTERVAL, max_runtime=None,
         client_factory=SafecubeClient.from_env, emit=_stdout, clock=time.monotonic, wait=time.sleep):
    """开始一轮或多轮；返回 shell 退出码：成功 0，查询/存储失败 1，中断 130。

    max_runtime 是发起新请求的截止时间。已开始的 HTTP 请求受客户端自身超时控制；
    此函数不会取消正在执行的请求，也不会把旧历史标成新观测。
    """
    numbers = tuple(numbers)
    if not numbers or any(not isinstance(number, str) or number not in _SANDBOX for number in numbers):
        raise ValueError("请只使用官方、全大写的 Safecube Sandbox 编号。")
    numbers = tuple(dict.fromkeys(numbers))
    if (type(cycles) is not int or cycles < 0 or type(interval) not in (float, int)
            or not math.isfinite(interval) or interval < 1):
        raise ValueError("轮次数须为非负整数，间隔须为至少 1 秒的有限数值。")
    if max_runtime is not None and (type(max_runtime) not in (float, int)
            or not math.isfinite(max_runtime) or max_runtime <= 0):
        raise ValueError("最大运行时长须是大于零的有限秒数。")

    def send(event, **fields):
        emit({"event": event, "source": "Safecube Sandbox", "simulated": True, **fields})

    started = clock()
    deadline = None if max_runtime is None else started + max_runtime
    next_cycle_at = next_request_at = started
    count = finished = requests = observations = failure_records = errors = 0
    stop = None

    def due(target):
        if deadline is not None:
            target = min(target, deadline)
        delay = target - clock()
        if delay > 0:
            wait(delay)
        return deadline is None or clock() < deadline

    try:
        with client_factory() as client:
            while (not cycles or count < cycles) and not stop:
                if not due(next_cycle_at):
                    stop = "deadline"
                    break
                count += 1
                next_cycle_at = clock() + interval
                for number in numbers:
                    if not due(next_request_at):
                        stop = "deadline"
                        break
                    requests += 1
                    next_request_at = clock() + MIN_REQUEST_GAP
                    try:
                        tracking = track_container(number, client=client)
                    except SafecubeError as error:
                        errors += 1
                        safe_error = _fetch_error(error)
                        try:
                            previous = next((item for item in store.history(number, limit=10)
                                             if item.get("query_number") == number and item.get("eta") is not None),
                                            None)
                            failure = store.record_failure(number, error_kind=safe_error["kind"],
                                                           http_status=safe_error["http_status"],
                                                           error_code=safe_error["code"])
                        except ScheduleHistoryError:
                            send("shipment", cycle=count, query_number=number, fresh=False,
                                 status="fetch_and_history_error", recorded=False, error=safe_error)
                            stop = "history_error"
                            break
                        failure_records += 1
                        send("shipment", cycle=count, query_number=number, fresh=False,
                             status="fetch_error", recorded=True, observation=_observation(failure),
                             error=safe_error, previous_stale=_observation(previous))
                        if (error.kind in _STOP_KINDS or error.http_status in {401, 402, 403, 429}
                                or error.code == "NO_CREDITS_LEFT"):
                            stop = "blocked"
                            break
                        continue
                    try:
                        delta = store.record_and_changes(tracking)
                    except ScheduleHistoryError:
                        errors += 1
                        send("shipment", cycle=count, query_number=number, fresh=True,
                             status="history_error", recorded=False)
                        stop = "history_error"
                        break
                    observations += 1
                    recorded = delta.get("recorded_observation", delta["latest"])
                    is_latest = delta.get("recorded_is_latest", recorded == delta["latest"])
                    comparison = delta["comparison"] if is_latest else {
                        "status": "not_comparable", "reason": "recorded_observation_not_latest",
                        "delta_seconds": None, "delta_microseconds": None,
                    }
                    send("shipment", cycle=count, query_number=number, fresh=True, recorded=True,
                         status=tracking["data_status"], observation=_observation(recorded), comparison=comparison,
                         comparison_scope=delta.get("comparison_scope", "reported_sandbox_values_only"))
                else:
                    finished += 1
    except KeyboardInterrupt:
        stop = "interrupted"
    except SafecubeError as error:
        errors += 1
        stop = "configuration_error"
        send("startup_error", error=_fetch_error(error))

    reason = stop or "completed"
    code = 130 if reason == "interrupted" else int(errors > 0 or (
        reason == "deadline" and bool(cycles) and finished < cycles))
    send("poll_end", reason=reason, cycles_started=count, cycles_completed=finished,
         requests=requests, observations=observations, failure_records=failure_records, errors=errors, exit_code=code)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("numbers", metavar="SANDBOX_ID", nargs="+", help="一个或多个官方 Sandbox 柜号")
    parser.add_argument("--cycles", type=int, default=1, help="轮数：默认 1；0 为持续轮询直至停止")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL,
                        help="每轮起始间隔秒数，至少 1 秒，默认 900")
    parser.add_argument("--max-runtime", type=float,
                        help="运行最长秒数（仅限制新请求的发起，已发请求受正常超时限制）")
    parser.add_argument("--history", type=Path, help="本地 ETA 历史 JSON 路径")
    parser.add_argument("--env-file", type=Path, help="可选的既有 .env 路径（默认项目 .env）")
    args = parser.parse_args(argv)
    try:
        return poll(args.numbers, store=EtaHistory(args.history), cycles=args.cycles,
                    interval=args.interval, max_runtime=args.max_runtime,
                    client_factory=lambda: SafecubeClient.from_env(args.env_file))
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
