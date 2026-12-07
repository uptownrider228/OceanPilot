"""Agent 业务入口：一次查询生成快照，其他函数只读这份快照。"""

from logistics_parser import parse_shipment
from safecube_client import SafecubeClient


def normalize_response(response):
    """将客户端响应（包括无数据状态）传给纯解析器。"""
    return parse_shipment(
        response.payload, query_number=response.query_number,
        fetched_at=response.fetched_at, http_status=response.http_status,
        no_data_reason=response.no_data_reason,
    )


def track_container(container_number, *, client=None):
    """查询一次柜号，返回统一物流快照；可传入同一个客户端处理多个柜。"""
    if client is not None:
        return normalize_response(client.get_shipment(container_number))
    with SafecubeClient.from_env() as client:
        return normalize_response(client.get_shipment(container_number))


def get_transport_events(tracking):
    """从已有快照取节点，含原始顺序、实际/预计标记和原始字段；零网络请求。"""
    return tracking["events"]


def get_eta(tracking):
    """从已有快照取得到达最终 POD 的 ETA 及来源；没有预计时间时返回 None。"""
    return tracking["schedule"]["eta"]


def get_vessel_info(tracking):
    """从已有快照取得船名、IMO、航次、船位和 AIS 状态；零网络请求。"""
    return tracking["vessel_info"]


def get_associated_vessel(tracking):
    """从已查询快照定位关联船舶；航线、集装箱位置和 AIS 分列，零网络请求。"""
    info = get_vessel_info(tracking)
    provenance = tracking["source"]
    status, position = info["ais_status"], info["position"]
    data_status = ("available" if position is not None else "position_missing" if status == "OK"
                   else "not_available" if status is not None else "not_reported")
    return {
        "data_status": tracking["data_status"],
        "no_data_reason": tracking["no_data_reason"],
        "query_number": tracking["query_number"],
        "container_number": tracking["container_number"],
        "transport_status": tracking["transport_status"],
        "source": "Safecube Sandbox" if provenance["simulated"] else provenance["provider"],
        "environment": provenance["environment"],
        "simulated": provenance["simulated"],
        "fetched_at": provenance["fetched_at"],
        "carrier_updated_at": provenance["carrier_updated_at"],
        "vessel": info["vessel"],
        "vessel_role": info["vessel_role"],
        "ais_status": status,
        "ais_data_status": data_status,
        "ais_vessel": info["ais_vessel"],
        "ais_position": position,
        "container_position": tracking["shipment_position"],
        "route_segments": tracking["route"]["segments"],
    }
