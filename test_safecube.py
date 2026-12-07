"""手动查询一个官方 Safecube 沙盒编号，默认输出 API 原始 JSON。"""

import argparse
import json
import sys

from logistics_tools import get_eta, get_transport_events, get_vessel_info, normalize_response
from safecube_client import SANDBOX_NUMBERS, SafecubeClient, SafecubeError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shipment-number", choices=SANDBOX_NUMBERS, default=SANDBOX_NUMBERS[0])
    parser.add_argument("--normalized", action="store_true", help="输出统一物流 JSON，而不是供应商原始 JSON")
    args = parser.parse_args()

    try:
        with SafecubeClient.from_env() as client:
            response = client.get_shipment(args.shipment_number)
    except SafecubeError as error:
        context = " · ".join(str(item) for item in (error.kind, error.http_status, error.code) if item is not None)
        print(f"Sandbox 查询失败（{context}）：{error}", file=sys.stderr)
        return 2 if error.kind == "configuration" else 1

    tracking = normalize_response(response)
    if args.normalized:
        print(json.dumps(tracking, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(response.raw_text)

    if tracking["data_status"] == "no_data":
        print(f"\nSandbox 模拟数据：无追踪数据（{tracking['no_data_reason']}）。", file=sys.stderr)
        return 1
    print(
        f"\nSandbox 模拟数据 · HTTP {response.http_status} · {tracking['transport_status']} "
        f"· {len(get_transport_events(tracking))} 个节点 "
        f"· ETA {'有' if get_eta(tracking) else '无'} "
        f"· AIS 船位 {'有' if get_vessel_info(tracking)['position'] else '无'}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
