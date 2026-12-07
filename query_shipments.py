"""只读查询飞书物料和 Safecube 沙盒追踪，输出结构化 JSON。"""

import argparse
import json
import sys

from feature_flags import feishu_integration_enabled
from feishu_client import FeishuError
from shipment_integration import SandboxMappingError, track_contract_shipments, track_store_shipments


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--store", help="主台账中的目的门店")
    selector.add_argument("--contract", help="主台账中的合同号（旧台账中的合并列只用于显式兼容模式）")
    args = parser.parse_args()
    if not feishu_integration_enabled():
        print("请在 OceanPilot 的数据源页面上传 XLSX / CSV 后查询。", file=sys.stderr)
        return 1
    try:
        result = (track_store_shipments(args.store) if args.store is not None
                  else track_contract_shipments(args.contract))
    except (FeishuError, SandboxMappingError) as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
