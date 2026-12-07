"""把 Safecube JSON 转成统一、可序列化的物流快照；不发网络请求。"""

from datetime import datetime
from math import isfinite


TRANSFER_STATUSES = {"VAT", "CDT", "CLT", "VDT", "TSD"}
SEA_MODES = {"VESSEL", "FEEDER", "BARGE"}


def _obj(value):
    return value if isinstance(value, dict) else {}


def _records(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _time(value):
    value = _text(value)
    if value and ("T" in value or " " in value):
        try:
            datetime.fromisoformat(value)
            return value
        except ValueError:
            pass
    return None


def _flag(value):
    return value if isinstance(value, bool) else None


def _instant(value):
    value = _time(value)
    if value:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed
    return None


def _identifier(value):
    return str(value) if type(value) is int else _text(value)


def _location(value):
    location = _obj(value)
    if not location:
        return None
    return {
        "name": _text(location.get("name")),
        "unlocode": _text(location.get("locode")),
        "country_code": _text(location.get("countryCode")),
        "timezone": _text(location.get("timezone")),
    }


def _route_port(value):
    if not isinstance(value, dict):
        return None
    return {
        "location": _location(value.get("location")),
        "first_event_at": _time(value.get("date")),
        "first_event_is_actual": _flag(value.get("actual")),
    }


def _locode(location):
    return _obj(location).get("unlocode")


def _ship(value):
    vessel = _obj(value)
    name = _text(vessel.get("name"))
    imo, mmsi = _identifier(vessel.get("imo")), _identifier(vessel.get("mmsi"))
    if not (name or imo or mmsi):
        return None
    return {
        "name": name, "imo": imo, "mmsi": mmsi,
        **{key: text for key, raw_field in (("call_sign", "callSign"), ("flag", "flag"))
           if (text := _text(vessel.get(raw_field)))},
    }


def _same_ship(a, b):
    if not a or not b:
        return False
    if a["imo"] and b["imo"]:
        return a["imo"] == b["imo"]
    if a["mmsi"] and b["mmsi"]:
        return a["mmsi"] == b["mmsi"]
    return bool(a["name"] and a["name"] == b["name"])


def _events(containers):
    events = []
    for container in containers:
        number = _text(container.get("number"))
        for item in _records(container.get("events")):
            actual = _flag(item.get("isActual"))
            events.append({
                "container_number": number,
                "event_code": _text(item.get("eventCode")),
                "event_status": _text(item.get("status")),
                "event_type": _text(item.get("eventType")),
                "description": _text(item.get("description")),
                "event_at": _time(item.get("date")),
                "is_actual": actual,
                "time_kind": "actual" if actual is True else "estimated" if actual is False else "unknown",
                "is_additional_event": _flag(item.get("isAdditionalEvent")),
                "location": _location(item.get("location")),
                "vessel": _ship(item.get("vessel")),
                "voyage_number": _text(item.get("voyage")),
                "raw": item,
            })
    return events


def _port_events(events, role, port):
    code, status = ("DEPA", "VDL") if role == "departure" else ("ARRI", "VAD")
    expected = _locode(_obj(port).get("location"))
    exact, fallback = [], []
    for e in events:
        if not e["event_at"]:
            continue
        locode = _locode(e["location"])
        if expected and locode and expected != locode:
            continue
        if e["event_status"] == status and e["event_code"] in (None, code):
            exact.append(e)
        elif (expected and expected == locode and e["event_code"] == code
              and e["event_status"] not in TRANSFER_STATUSES
              and (e["vessel"] or _text(e["raw"].get("transportType")) in SEA_MODES)):
            fallback.append(e)
    # Do not mix an explicit vessel arrival with a separate berthing event at the same port.
    return exact or fallback


def _dated(value, source):
    return {"time": value, "source": source} if value else None


def _event_time(events, actual):
    for e in events:
        if e["is_actual"] is actual:
            return _dated(e["event_at"], "carrier_event")
    return None


def _ais_port_time(ais_data, keys, port, label):
    expected = _locode(_obj(port).get("location"))
    if not expected:
        return None
    for key in keys:
        item = _obj(ais_data.get(key))
        code, country = _text(item.get("code")), _text(item.get("countryCode"))
        if code and len(code) == 3 and country and len(country) == 2:
            code = country + code
        if code and code.upper() == expected.upper() and item.get("dateLabel") == label:
            date = _time(item.get("date"))
            if date:
                return _dated(date, f"ais.{key}")
    return None


def _schedule(events, route, pol, pod, ais_data, status):
    departure = _port_events(events, "departure", pol)
    arrival = _port_events(events, "arrival", pod)
    planned = status == "PLANNED"
    conflict = planned and any(e["is_actual"] is True for e in departure + arrival)
    pol_date, pod_date = _obj(pol).get("first_event_at"), _obj(pod).get("first_event_at")

    # POL date can be gate-in. Only use it as ETD with independent departure-event evidence.
    pol_estimate = None
    if _obj(pol).get("first_event_is_actual") is False and pol_date and any(
        e["event_at"] == pol_date and e["event_status"] == "VDL" for e in departure
    ):
        pol_estimate = _dated(pol_date, "carrier_route_pol_confirmed_by_departure_event")
    pod_estimate = (_dated(pod_date, "carrier_route_pod")
                    if _obj(pod).get("first_event_is_actual") is False else None)
    depart_keys, arrival_keys = ("departurePort",), ("dischargePort", "arrivalPort")
    return {
        "etd": _event_time(departure, False) or pol_estimate or _ais_port_time(ais_data, depart_keys, pol, "ETD"),
        "eta": _event_time(arrival, False) or pod_estimate or _ais_port_time(ais_data, arrival_keys, pod, "ETA"),
        "atd": None if planned else (
            _event_time(departure, True) or _ais_port_time(ais_data, depart_keys, pol, "ATD")),
        "ata": None if planned else (
            _event_time(arrival, True) or _ais_port_time(ais_data, arrival_keys, pod, "ATA")),
        "predictive_eta": _dated(_time(_obj(route.get("pod")).get("predictiveEta")), "safecube_prediction"),
    }, conflict


def _position(value, source):
    v = _obj(value)
    lat, lng = v.get("lat"), v.get("lng")
    if not (type(lat) in (float, int) and type(lng) in (float, int)
            and -90 <= lat <= 90 and -180 <= lng <= 180 and isfinite(lat) and isfinite(lng)):
        return None
    return {"latitude": lat, "longitude": lng, "updated_at": _time(v.get("updatedAt")), "source": source}


def _route_segments(value):
    """Possible container route, not the vessel's observed AIS track.

    Keep the provider's order and signed longitudes. Invalid or missing points
    stay as null gaps so callers do not draw a fabricated connection across them.
    """
    segments = []
    for segment in _records(value):
        path = segment.get("path")
        points = [_position(point, "safecube_shipment_route") for point in path] if isinstance(path, list) else []
        segments.append({
            "route_type": _text(segment.get("routeType")),
            "path": points,
            "valid_point_count": sum(point is not None for point in points),
        })
    return segments


def _vessel_info(vessels, events, ais_status, ais_data, status):
    ais_vessel = _ship(ais_data.get("vessel")) if ais_status == "OK" else None
    vessel, voyage, role = None, None, None
    if ais_status == "OK" and ais_vessel:
        vessel, role = ais_vessel, "ais_reported"
        voyage = _text(_obj(ais_data.get("lastEvent")).get("voyage"))
    else:
        dated = [e for e in events if e["event_at"] and e["vessel"]]
        if status == "PLANNED":
            selected = next((e for e in dated if e["is_actual"] is False), None)
            role = "planned" if selected else None
        else:
            selected = next((e for e in reversed(dated) if e["is_actual"] is True), None)
            role = "last_observed" if selected else None
        if selected:
            vessel, voyage = selected["vessel"], selected["voyage_number"]
        elif len(vessels) == 1:
            vessel, role = vessels[0], "provider_list"
    if vessel and not voyage:
        voyages = {e["voyage_number"] for e in events if e["voyage_number"] and _same_ship(e["vessel"], vessel)}
        if len(voyages) == 1:
            voyage = voyages.pop()
    return {
        "vessel": {**vessel, "voyage_number": voyage} if vessel else None,
        "vessel_role": role,
        "reported_vessels": vessels,
        "ais_status": ais_status,
        "ais_vessel": ais_vessel,
        "position": _position(ais_data.get("lastVesselPosition"), "safecube_ais") if ais_status == "OK" else None,
    }


def parse_shipment(payload, *, query_number, fetched_at=None, http_status=None, no_data_reason=None):
    """纯解析：保留请求号、返回柜号、节点顺序、原始节点及时间语义。"""
    data = {} if no_data_reason else _obj(payload)
    if not data:
        no_data_reason = no_data_reason or "EMPTY_TRACKING_DATA"
    meta, route, route_data = map(_obj, (data.get("metadata"), data.get("route"), data.get("routeData")))
    containers = _records(data.get("containers"))
    numbers = list(dict.fromkeys(n for c in containers if (n := _text(c.get("number")))))
    shipment_number = _text(meta.get("shipmentNumber"))
    reported_container = shipment_number if meta.get("shipmentType") == "CT" else None
    if query_number in numbers:
        number = query_number
    elif len(numbers) == 1:
        number = numbers[0]
    else:
        number = reported_container if not numbers or reported_container in numbers else None
    events = _events(containers)
    relevant_events = events
    if len(numbers) > 1:
        relevant_events = [e for e in events if number and e["container_number"] == number]
    container_status = next((_text(c.get("status")) for c in containers if number and c.get("number") == number), None)
    status = _text(meta.get("shippingStatus")) or container_status
    pol, pod = _route_port(route.get("pol")), _route_port(route.get("pod"))
    ais = _obj(route_data.get("ais"))
    ais_status = _text(ais.get("status"))
    ais_data = _obj(ais.get("data"))
    schedule, conflict = _schedule(relevant_events, route, pol, pod, ais_data if ais_status == "OK" else {}, status)
    parser_warnings = ["PLANNED_WITH_ACTUAL_MARITIME_EVENTS"] if conflict else []
    received = _instant(fetched_at)
    for kind in ("atd", "ata"):
        milestone = schedule[kind]
        actual_at = _instant(milestone["time"]) if milestone else None
        if actual_at is not None and received is not None and actual_at > received:
            schedule[kind] = None
            parser_warnings.append(f"FUTURE_{kind.upper()}_IGNORED")
    ports = {}
    for event in relevant_events:
        code = _locode(event["location"])
        if code and event["event_status"] in TRANSFER_STATUSES:
            ports.setdefault(code, event["location"])
    vessels = [ship for value in _records(data.get("vessels")) if (ship := _ship(value))]
    carrier_name, carrier_code = _text(meta.get("sealineName")), _text(meta.get("sealine"))
    warnings = meta.get("warnings")
    return {
        "data_status": "no_data" if no_data_reason else "ok",
        "no_data_reason": no_data_reason,
        "query_number": query_number,
        "shipment_number": shipment_number,
        "container_number": number,
        "container_numbers": numbers,
        "carrier": {"name": carrier_name, "scac": carrier_code} if carrier_name or carrier_code else None,
        "transport_status": status,
        "route": {"pol": pol, "pod": pod, "transshipment_ports": list(ports.values()),
                  "segments": _route_segments(route_data.get("routeSegments"))},
        "schedule": schedule,
        "vessel_info": _vessel_info(vessels, relevant_events, ais_status, ais_data, status),
        "shipment_position": _position(route_data.get("coordinates"), "carrier_shipment"),
        "events": events,
        "source": {
            "provider": "Safecube", "environment": "sandbox", "simulated": True,
            "carrier_updated_at": _time(meta.get("updatedAt")),
            "fetched_at": fetched_at, "http_status": http_status,
        },
        "provider_warnings": [v for v in warnings if isinstance(v, str)] if isinstance(warnings, list) else [],
        "parser_warnings": parser_warnings,
    }
