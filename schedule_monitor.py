"""Safecube Sandbox ETA 观察历史和保守船期对比；不调用网络。"""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from logistics_tools import get_eta
from safecube_client import DYNAMIC_NUMBERS, SANDBOX_NUMBERS


DEFAULT_HISTORY_PATH = Path(__file__).resolve().parent / ".phase05" / "eta_history.json"
SOURCE = "Safecube Sandbox"
_VERSION = 1
_SCAC = re.compile(r"[A-Z0-9]{2,8}")
_LOCODE = re.compile(r"[A-Z]{2}[A-Z0-9]{3}")
_IMO = re.compile(r"[0-9]{7}")
_CODE = re.compile(r"[A-Za-z0-9_.-]{1,80}")
_ARRIVAL_ETA = "estimated_vessel_arrival_at_final_pod"
_ROUTE_ETA = "carrier_first_estimated_event_at_final_pod"
_AIS_ETA = "ais_predicted_arrival_at_final_pod"


class ScheduleHistoryError(Exception):
    """可显示的本地 ETA 历史错误，不附带响应正文、密钥或文件内容。"""


def _obj(value):
    return value if isinstance(value, dict) else {}


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _normalized(value, pattern):
    text = _text(value)
    return text.upper() if text and pattern.fullmatch(text.upper()) else None


def _time(value):
    """跳过无时区、仅有日期或无法解析的时间，不猜测时区。"""
    if not isinstance(value, str) or ("T" not in value and " " not in value):
        return None
    try:
        result = datetime.fromisoformat(value)
        return result.astimezone(timezone.utc) if result.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def sandbox_family(query_number):
    """给出官方场景族与固定阶段；动态基号的实际阶段不由本地时钟推断。"""
    if query_number not in SANDBOX_NUMBERS:
        raise ScheduleHistoryError("ETA 历史仅支持官方 Sandbox 编号。")
    if len(query_number) == 11 and query_number[:-1] in DYNAMIC_NUMBERS:
        return query_number[:-1], int(query_number[-1])
    return query_number, None


def _arrival_events(tracking, pod):
    container = tracking.get("container_number")
    rows = tracking.get("events")
    if not pod or not isinstance(rows, list):
        return ()
    return tuple(event for event in rows if isinstance(event, dict)
                 and (not container or event.get("container_number") == container)
                 and event.get("event_status") == "VAD"
                 and event.get("event_code") in (None, "ARRI")
                 and _normalized(_obj(event.get("location")).get("unlocode"), _LOCODE) == pod)


def _witness(vessel, voyage, carrier):
    imo = _normalized(_obj(vessel).get("imo"), _IMO)
    voyage = _normalized(voyage, _CODE)
    if imo and voyage and carrier:
        return {"vessel_imo": imo, "voyage_number": voyage, "carrier_scac": carrier}
    return None


def _one_witness(events, carrier):
    """最终目的港到港事件必须提供唯一、完整的航程证据。"""
    witnesses = [_witness(e.get("vessel"), e.get("voyage_number"), carrier) for e in events]
    if witnesses and witnesses[0] and all(item == witnesses[0] for item in witnesses):
        return witnesses[0]
    return None


def _eta_definition(snapshot, eta, pod, carrier):
    source, when = eta["source"], _time(eta["time"])
    events = _arrival_events(snapshot, pod)
    matched = [event for event in events if event.get("is_actual") is False
               and _time(event.get("event_at")) == when]
    if source == "carrier_event":
        # Parser fallback ARRI can mean berthing; no VAD evidence means unknown definition.
        return (_ARRIVAL_ETA, _one_witness(matched, carrier)) if matched else (None, None)
    if source == "carrier_route_pod":
        # The port field is the first estimated event at POD. A different event (especially an
        # actual vessel arrival) does not prove which voyage produced this estimate.
        return _ROUTE_ETA, _one_witness(matched, carrier)
    if source in {"ais.dischargePort", "ais.arrivalPort"}:
        # Normalizer already verifies the AIS ETA dateLabel and that the port matches the final POD.
        info = _obj(snapshot.get("vessel_info"))
        vessel = _obj(info.get("vessel"))
        witness = (_witness(vessel, vessel.get("voyage_number"), carrier)
                   if info.get("ais_status") == "OK" and info.get("vessel_role") == "ais_reported"
                   and _obj(info.get("ais_vessel")).get("imo") == vessel.get("imo") else None)
        if events and _one_witness(events, carrier) != witness:
            witness = None  # Current AIS vessel can differ from the final transshipment leg.
        return _AIS_ETA if pod else None, witness
    return None, None


def build_eta_observation(snapshot, *, queried_at=None):
    """从已标准化的 Sandbox 快照提取最少的 ETA 观察字段。"""
    if not isinstance(snapshot, dict):
        raise ScheduleHistoryError("缺少可保存的 Sandbox 物流快照。")
    source = _obj(snapshot.get("source"))
    if (source.get("provider") != "Safecube" or source.get("environment") != "sandbox"
            or source.get("simulated") is not True):
        raise ScheduleHistoryError("ETA 历史仅接受 Safecube Sandbox 快照。")
    number = snapshot.get("query_number")
    family, stage = sandbox_family(number)
    arrived = queried_at if queried_at is not None else source.get("fetched_at")
    if not _time(arrived):
        raise ScheduleHistoryError("ETA 查询时间必须带有有效时区。")
    if not isinstance(snapshot.get("schedule"), dict):
        raise ScheduleHistoryError("快照缺少 ETA 信息结构。")
    schedule = _obj(get_eta(snapshot)) if "eta" in snapshot["schedule"] else {}
    available = snapshot.get("data_status") == "ok"
    eta_time = schedule.get("time") if available else None
    eta = ({"time": eta_time, "source": _text(schedule.get("source"))}
           if _time(eta_time) else None)
    route = _obj(snapshot.get("route"))
    pol = _obj(_obj(route.get("pol")).get("location"))
    pod = _obj(_obj(route.get("pod")).get("location"))
    destination = _normalized(pod.get("unlocode"), _LOCODE)
    carrier = _normalized(_obj(snapshot.get("carrier")).get("scac"), _SCAC)
    definition, voyage = _eta_definition(snapshot, eta, destination, carrier) if eta else (None, None)
    if eta:
        eta["definition"] = definition
    provider_updated = source.get("carrier_updated_at")
    return {
        "query_number": number, "query_family": family, "pinned_stage": stage,
        "source": SOURCE, "environment": "sandbox", "simulated": True,
        "queried_at": arrived, "data_updated_at": provider_updated if _time(provider_updated) else None,
        "data_status": "ok" if available else "no_data",
        "no_data_reason": None if available else _safe_code(snapshot.get("no_data_reason")),
        "transport_status": _text(snapshot.get("transport_status")),
        "shipment_number": _text(snapshot.get("shipment_number")),
        "container_number": _text(snapshot.get("container_number")),
        "pol_unlocode": _normalized(pol.get("unlocode"), _LOCODE),
        "pod_unlocode": destination, "pod_name": _text(pod.get("name")),
        "voyage": voyage, "eta": eta,
    }


def _result(status, reason=None, delta=None):
    if delta is None:
        return {"status": status, "reason": reason, "delta_seconds": None, "delta_microseconds": None}
    # Use integer arithmetic for classification and exact duration, including fractional seconds.
    if delta % 1_000_000 == 0:
        seconds = delta // 1_000_000
    else:
        whole, fraction = divmod(abs(delta), 1_000_000)
        seconds = f"{'-' if delta < 0 else ''}{whole}.{fraction:06d}"
    return {"status": status, "reason": reason, "delta_seconds": seconds, "delta_microseconds": delta}


def compare_eta(previous, current):
    """比较相邻观察。仅同航程、同最终 POD、同来源/定义并处于同一 UTC 日期才给差值。"""
    if previous is None or current is None:
        return _result("insufficient_history", "need_two_observations")
    old, new = _obj(previous), _obj(current)

    def skip(reason):
        return _result("not_comparable", reason)

    if any(x.get("source") != SOURCE or x.get("simulated") is not True or x.get("environment") != "sandbox"
           for x in (old, new)):
        return skip("not_same_sandbox_environment")
    if not old.get("query_family") or old.get("query_family") != new.get("query_family"):
        return skip("different_sandbox_scenario")
    stages = (old.get("pinned_stage"), new.get("pinned_stage"))
    if 7 in stages and stages != (7, 7):
        return skip("stage_7_new_voyage_boundary")
    if new.get("data_status") == "error":
        return skip("latest_query_failed")
    if old.get("data_status") == "error":
        return skip("previous_query_failed")
    if new.get("data_status") == "no_data":
        return skip("latest_query_no_data")
    if old.get("data_status") == "no_data":
        return skip("previous_query_no_data")
    if any(old.get(k) and new.get(k) and old[k] != new[k] for k in ("container_number", "shipment_number")):
        return skip("different_shipment_identity")
    if not old.get("pod_unlocode") or not new.get("pod_unlocode"):
        return skip("missing_pod")
    if old["pod_unlocode"] != new["pod_unlocode"]:
        return skip("different_pod")
    old_eta, new_eta = _obj(old.get("eta")), _obj(new.get("eta"))
    old_time, new_time = _time(old_eta.get("time")), _time(new_eta.get("time"))
    if old_time is None or new_time is None:
        return skip("missing_eta")
    if not all(x.get("source") and x.get("definition") for x in (old_eta, new_eta)):
        return skip("unknown_eta_definition")
    if any(old_eta[k] != new_eta[k] for k in ("source", "definition")):
        return skip("different_eta_source_or_definition")
    prior_voyage, latest_voyage = _obj(old.get("voyage")), _obj(new.get("voyage"))
    keys = ("vessel_imo", "voyage_number", "carrier_scac")
    if not all(v.get(k) for v in (prior_voyage, latest_voyage) for k in keys):
        return skip("missing_voyage_identity")
    if any(prior_voyage[k] != latest_voyage[k] for k in keys):
        return skip("different_voyage")
    if old.get("pol_unlocode") and new.get("pol_unlocode") and old["pol_unlocode"] != new["pol_unlocode"]:
        return skip("different_pol")
    old_query, new_query = _time(old.get("queried_at")), _time(new.get("queried_at"))
    if old_query is None or new_query is None or new_query < old_query:
        return skip("invalid_or_out_of_order_query_time")
    if old_query.date() != new_query.date():
        return skip("sandbox_date_shift_ambiguous")
    old_update, new_update = _time(old.get("data_updated_at")), _time(new.get("data_updated_at"))
    if old_update and new_update and new_update < old_update:
        return skip("older_provider_update")
    difference = new_time - old_time
    delta_us = (difference.days * 86_400 + difference.seconds) * 1_000_000 + difference.microseconds
    return _result("delayed" if delta_us > 0 else "earlier" if delta_us < 0 else "unchanged", delta=delta_us)


def _limit(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise ScheduleHistoryError("ETA 历史返回条数应为 1 至 100 的整数。")
    return value


def _safe_code(value):
    return value if isinstance(value, str) and not value.lower().startswith("sk-") and _CODE.fullmatch(value) else None


def _reject_json_constant(_value):
    raise ValueError("non-standard JSON constant")


class EtaHistory:
    """本地 JSON 存储；写入由文件锁串行化，并通过替换文件保证读到完整版本。"""

    def __init__(self, path=None):
        self.path = Path(path).expanduser().absolute() if path is not None else DEFAULT_HISTORY_PATH

    def _read(self):
        try:
            with self.path.open(encoding="utf-8") as handle:
                data = json.load(handle, parse_constant=_reject_json_constant)
        except FileNotFoundError:
            return []
        except (OSError, ValueError, UnicodeError, RecursionError):
            raise ScheduleHistoryError("ETA 历史读取失败；现有文件未被覆盖。") from None
        if (not isinstance(data, dict) or data.get("version") != _VERSION
                or not isinstance(data.get("observations"), list)
                or any(not isinstance(item, dict) or not _time(item.get("queried_at"))
                       or item.get("query_number") not in SANDBOX_NUMBERS
                       or sandbox_family(item["query_number"]) != (item.get("query_family"), item.get("pinned_stage"))
                       or item.get("source") != SOURCE or item.get("environment") != "sandbox"
                       or item.get("simulated") is not True for item in data["observations"])):
            raise ScheduleHistoryError("ETA 历史格式不受支持；现有文件未被覆盖。")
        return data["observations"]

    @contextmanager
    def _locked(self):
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock_path = self.path.with_name(self.path.name + ".lock")
            with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600), "r+") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            raise ScheduleHistoryError("ETA 历史写入或锁定失败。") from None

    def _write(self, observations):
        scratch = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False,
                                    prefix=f".{self.path.name}.", suffix=".tmp") as handle:
                scratch = Path(handle.name)
                json.dump({"version": _VERSION, "observations": observations}, handle,
                          ensure_ascii=False, indent=2, allow_nan=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(scratch, self.path)
        except (OSError, ValueError, TypeError):
            raise ScheduleHistoryError("ETA 历史写入失败；现有文件未被覆盖。") from None
        finally:
            if scratch is not None:
                scratch.unlink(missing_ok=True)

    def _append(self, observation):
        with self._locked():
            all_observations = self._read()
            all_observations.append(observation)
            self._write(all_observations)
            return all_observations

    @staticmethod
    def _history_rows(all_observations, number, *, include_family=False):
        family, _ = sandbox_family(number)
        key, value = ("query_family", family) if include_family else ("query_number", number)
        # Preserve append order as tie-breaker when the provider resolution is seconds.
        indexed = [(i, row) for i, row in enumerate(all_observations) if row[key] == value]
        indexed.sort(key=lambda item: (_time(item[1]["queried_at"]), item[0]), reverse=True)
        return [row for _, row in indexed]

    @classmethod
    def _changes(cls, all_observations, number, limit):
        # Pinned test scenarios and the rolling base number are different observation streams.
        rows = cls._history_rows(all_observations, number)
        latest, previous = (rows[0] if rows else None), (rows[1] if len(rows) > 1 else None)
        return {
            "data_status": "ok" if rows else "no_history", "source": SOURCE, "simulated": True,
            "query_number": number, "query_family": sandbox_family(number)[0],
            "history_scope": "exact_sandbox_query_number",
            "comparison_scope": "reported_sandbox_values_only",
            "observation_count": len(rows), "latest": latest, "previous": previous,
            "comparison": compare_eta(previous, latest), "history": rows[:limit],
        }

    def record(self, snapshot, *, queried_at=None):
        """保存成功或业务无数据响应，通过返回值访问这一次新写入的观察。"""
        observed = build_eta_observation(snapshot, queried_at=queried_at)
        self._append(observed)
        return observed

    def record_and_changes(self, snapshot, *, limit=10, queried_at=None):
        """将观察入库，并基于同一个已提交的数据版本产出比对结果。"""
        limit = _limit(limit)
        observed = build_eta_observation(snapshot, queried_at=queried_at)
        result = self._changes(self._append(observed), observed["query_number"], limit)
        return {**result, "recorded_observation": observed, "recorded_is_latest": result["latest"] is observed}

    def record_failure(self, query_number, *, queried_at=None, error_kind=None, http_status=None, error_code=None):
        """记录 HTTP/网络查询失败，不假填 ETA，不保存错误正文。"""
        family, stage = sandbox_family(query_number)
        arrived = queried_at if queried_at is not None else _now()
        if not _time(arrived):
            raise ScheduleHistoryError("ETA 查询时间必须带有有效时区。")
        observed = {
            "query_number": query_number, "query_family": family, "pinned_stage": stage,
            "source": SOURCE, "environment": "sandbox", "simulated": True,
            "queried_at": arrived, "data_updated_at": None, "data_status": "error",
            "transport_status": None, "shipment_number": None, "container_number": None,
            "pol_unlocode": None, "pod_unlocode": None, "pod_name": None, "voyage": None, "eta": None,
            "error": {"kind": _safe_code(error_kind), "code": _safe_code(error_code),
                      "http_status": http_status if type(http_status) is int and 100 <= http_status <= 599 else None},
        }
        self._append(observed)
        return observed

    def history(self, query_number, *, limit=10, include_family=False):
        """按精确测试号读历史；显式回放可选择同一个场景族的各固定编号。"""
        return self._history_rows(self._read(), query_number, include_family=include_family)[:_limit(limit)]

    def changes(self, query_number, *, limit=10):
        """不访问网络，对比同一精确测试号最新与紧邻的上一条观察。"""
        return self._changes(self._read(), query_number, _limit(limit))
