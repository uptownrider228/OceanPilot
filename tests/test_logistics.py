"""离线测试：回放真实沙盒响应，并用 mock 校验客户端及请求次数。"""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import requests

from logistics_parser import parse_shipment
from logistics_tools import get_eta, get_transport_events, get_vessel_info, track_container
from safecube_client import ENDPOINT, SANDBOX_NUMBERS, SafecubeClient, SafecubeError


FIXTURES = Path(__file__).with_name("fixtures")
CAPTURED_AT = "2026-11-29T16:58:02+00:00"


def fixture(number):
    return json.loads((FIXTURES / f"{number}.json").read_text(encoding="utf-8"))


def fake_response(status, payload=None, *, raw=None):
    result = requests.Response()
    result.status_code, result.encoding = status, "utf-8"
    result._content = (json.dumps(payload) if raw is None else raw).encode("utf-8")
    return result


class ParserTests(unittest.TestCase):
    def parse(self, number):
        return parse_shipment(fixture(number), query_number=number, fetched_at=CAPTURED_AT)

    def test_normal_shipment_and_original_event_order(self):
        number = "ZZZZ0000000"
        raw = fixture(number)
        before = deepcopy(raw)
        report = parse_shipment(raw, query_number=number, fetched_at=CAPTURED_AT, http_status=200)
        self.assertEqual(report["container_number"], number)
        self.assertEqual(report["carrier"]["scac"], "ONEY")
        self.assertEqual(report["transport_status"], "IN_TRANSIT")
        self.assertEqual(report["route"]["pol"]["location"]["unlocode"], "CNXMG")
        self.assertEqual(report["route"]["pod"]["location"]["unlocode"], "MXLZC")
        self.assertTrue(report["source"]["simulated"])
        self.assertEqual(report["source"]["carrier_updated_at"], raw["metadata"]["updatedAt"])
        self.assertEqual(report["source"]["fetched_at"], CAPTURED_AT)
        events = get_transport_events(report)
        self.assertEqual([e["raw"] for e in events], raw["containers"][0]["events"])
        self.assertEqual(sum(e["time_kind"] == "actual" for e in events), 9)
        self.assertEqual(sum(e["time_kind"] == "estimated" for e in events), 5)
        self.assertEqual(raw, before)

    def test_ais_vessel_not_first_vessel_or_shipment_coordinates(self):
        info = get_vessel_info(self.parse("ZZZZ0000000"))
        self.assertEqual(info["vessel"]["name"], "MSC IVA")
        self.assertEqual(info["vessel"]["imo"], "9962550")
        self.assertEqual(info["vessel"]["voyage_number"], "FA352A")
        self.assertEqual(info["position"]["latitude"], 36.58677)
        self.assertEqual(info["position"]["longitude"], -155.9081)
        self.assertEqual(info["position"]["source"], "safecube_ais")
        self.assertTrue(info["position"]["updated_at"])

    def test_transshipment_is_not_first_departure_or_final_arrival(self):
        report = self.parse("ZZZZ3000005")
        self.assertEqual([p["unlocode"] for p in report["route"]["transshipment_ports"]], ["BEANR"])
        self.assertEqual(len(get_transport_events(report)), 7)
        self.assertEqual(report["schedule"]["atd"]["time"], "2026-11-28T01:00:00+01:00")
        self.assertEqual(get_eta(report)["time"], "2026-11-30T01:00:00+01:00")
        self.assertIsNone(report["schedule"]["ata"])
        self.assertIn("FUTURE_ATA_IGNORED", report["parser_warnings"])
        self.assertEqual(report["vessel_info"]["vessel"]["name"], "AYSE NAZ BAYRAKTAR")
        self.assertIsNone(report["vessel_info"]["vessel"]["voyage_number"])

    def test_sandbox_query_number_differs_from_returned_container(self):
        report = self.parse("ZZZZ1000001")
        self.assertEqual(report["query_number"], "ZZZZ1000001")
        self.assertEqual(report["container_number"], "MRSU5082883")
        self.assertEqual(report["transport_status"], "PLANNED")
        self.assertEqual(report["schedule"]["etd"]["source"], "carrier_event")
        self.assertIsNotNone(get_eta(report))
        self.assertIsNone(report["schedule"]["atd"])
        self.assertIsNone(report["schedule"]["ata"])
        self.assertEqual(report["vessel_info"]["ais_status"], "NOT_ON_BOARD")
        self.assertIsNone(report["vessel_info"]["position"])

    def test_delivered_ata_is_not_eta(self):
        report = self.parse("ZZZZ1000006")
        self.assertEqual(report["transport_status"], "DELIVERED")
        self.assertEqual(report["schedule"]["ata"]["source"], "carrier_event")
        self.assertIsNone(get_eta(report))

    def test_conflicting_planned_flags_preserved_but_not_promoted(self):
        report = self.parse("ZZZZ100000")
        self.assertEqual(report["transport_status"], "PLANNED")
        self.assertTrue(report["events"][0]["is_actual"])
        self.assertIn("PLANNED_WITH_ACTUAL_MARITIME_EVENTS", report["parser_warnings"])
        self.assertIsNone(report["schedule"]["atd"])
        self.assertIsNone(report["schedule"]["ata"])
        self.assertEqual(get_eta(report)["source"], "carrier_route_pod")

    def test_gate_in_is_not_departure_and_unknown_not_estimated(self):
        raw = {
            "route": {"pol": {"date": "2026-11-01T12:00:00Z", "actual": True}},
            "containers": [{"number": "sample", "events": [
                {"eventCode": "GTIN", "status": "CGI", "date": "2026-11-01T12:00:00Z"},
            ]}],
        }
        report = parse_shipment(raw, query_number="sample")
        self.assertIsNone(report["schedule"]["atd"])
        self.assertIsNone(report["schedule"]["etd"])
        self.assertEqual(report["events"][0]["time_kind"], "unknown")
        self.assertIsNone(report["events"][0]["is_actual"])

    def test_ais_arrival_must_match_final_pod(self):
        # Synthetic edge case: AIS next port is not the shipment's final POD.
        raw = {
            "route": {"pod": {"location": {"locode": "NLRTM"}}},
            "routeData": {"ais": {"status": "OK", "data": {
                "arrivalPort": {"dateLabel": "ETA", "countryCode": "BE", "code": "ANR", "date": "2026-12-01T12:00:00Z"},
            }}},
        }
        self.assertIsNone(get_eta(parse_shipment(raw, query_number="sample")))
        raw["routeData"]["ais"]["data"]["arrivalPort"].update(countryCode="NL", code="RTM")
        self.assertEqual(get_eta(parse_shipment(raw, query_number="sample"))["source"], "ais.arrivalPort")

    def test_real_zero_coordinates_and_predictive_eta_are_distinct(self):
        raw = {"route": {"pod": {"predictiveEta": "2026-12-01T12:00:00Z"}},
               "routeData": {"ais": {"status": "OK", "data": {"lastVesselPosition": {"lat": 0, "lng": 0}}}}}
        report = parse_shipment(raw, query_number="sample")
        self.assertEqual(get_vessel_info(report)["position"]["latitude"], 0)
        self.assertIsNone(get_eta(report))
        self.assertEqual(report["schedule"]["predictive_eta"]["source"], "safecube_prediction")

    def test_empty_payload_has_explicit_no_data(self):
        report = parse_shipment({}, query_number="sample")
        self.assertEqual(report["data_status"], "no_data")
        self.assertIsNone(report["container_number"])
        self.assertEqual(get_transport_events(report), [])


class ClientTests(unittest.TestCase):
    key = "synthetic-unit-test-credential"

    def client(self, status, payload=None, *, raw=None):
        session = Mock()
        session.get.return_value = fake_response(status, payload, raw=raw)
        return SafecubeClient(self.key, session=session), session

    def test_readers_reuse_one_real_fixture_response(self):
        n = "ZZZZ0000000"
        client, session = self.client(200, fixture(n))
        tracking = track_container(n, client=client)
        self.assertTrue(get_eta(tracking))
        self.assertEqual(len(get_transport_events(tracking)), 14)
        self.assertIsNotNone(get_vessel_info(tracking)["vessel"])
        session.get.assert_called_once_with(
            ENDPOINT, params={"shipmentNumber": n, "route": "true", "ais": "true"},
            headers={"API_KEY": self.key, "Accept": "application/json"},
            timeout=(5, 60), allow_redirects=False,
        )

    def test_allowlist_rejects_real_or_invalid_numbers_before_network(self):
        client, session = self.client(200, {})
        self.assertEqual(len(set(SANDBOX_NUMBERS)), 27)
        for n in ("MRSU5082883", "ZZZZ1000008", "zzzz100000"):
            with self.assertRaises(SafecubeError) as error:
                client.get_shipment(n)
            self.assertEqual(error.exception.kind, "validation")
        session.get.assert_not_called()

    def test_http_200_provider_no_data_is_not_successful_tracking(self):
        n = "ZZZZ0000002"
        client, _ = self.client(200, fixture(n))
        report = track_container(n, client=client)
        self.assertEqual(report["data_status"], "no_data")
        self.assertEqual(report["no_data_reason"], "SEALINE_HASNT_PROVIDE_INFO")
        self.assertIsNone(get_eta(report))

    def test_http_404_provider_no_data(self):
        client, _ = self.client(404, {"errorCode": 404, "message": "UNABLE_TO_FIND_SHIPMENT"})
        self.assertEqual(client.get_shipment("ZZZZ0000000").no_data_reason, "UNABLE_TO_FIND_SHIPMENT")

    def test_http_failures_are_typed(self):
        for status, code, kind in (
            (400, "AUTO_CANT_DETECT_SEALINE", "provider"),
            (401, "INVALID_API_KEY", "authentication"),
            (403, "NO_CREDITS_LEFT", "quota"),
            (429, "TOO_MANY_REQUESTS", "rate_limit"),
            (503, "SEALINE_UNDER_MAINTENANCE", "provider"),
            (302, None, "provider"),
            (200, "SEALINE_NO_RESPONSE", "provider"),
        ):
            with self.subTest(http_status=status, code=code):
                client, session = self.client(status, {"errorCode": status, "message": code})
                with self.assertRaises(SafecubeError) as raised:
                    client.get_shipment("ZZZZ0000000")
                self.assertEqual((raised.exception.kind, raised.exception.http_status, raised.exception.code), (kind, status, code))
                self.assertEqual(session.get.call_count, 1)

    def test_empty_non_json_and_wrong_shape(self):
        for raw in ("", "{}", '{"metadata":{"shipmentNumber":"ZZZZ0000000"}}'):
            client, _ = self.client(200, raw=raw)
            self.assertEqual(client.get_shipment("ZZZZ0000000").no_data_reason, "EMPTY_TRACKING_DATA")
        for raw in ("not JSON", "[]"):
            client, _ = self.client(200, raw=raw)
            with self.assertRaises(SafecubeError) as raised:
                client.get_shipment("ZZZZ0000000")
            self.assertEqual(raised.exception.kind, "invalid_response")

    def test_timeout_network_errors_do_not_leak_key(self):
        for error, kind in ((requests.Timeout(self.key), "timeout"), (requests.ConnectionError(self.key), "network")):
            client, session = self.client(200, {})
            session.get.side_effect = error
            with self.assertRaises(SafecubeError) as raised:
                client.get_shipment("ZZZZ0000000")
            self.assertEqual(raised.exception.kind, kind)
            self.assertNotIn(self.key, str(raised.exception))

    def test_echoed_key_is_not_returned(self):
        client, _ = self.client(200, {"metadata": {"shippingStatus": "PLANNED", "echo": self.key}})
        with self.assertRaises(SafecubeError) as raised:
            client.get_shipment("ZZZZ0000000")
        self.assertEqual(raised.exception.kind, "invalid_response")
        self.assertNotIn(self.key, str(raised.exception))

    def test_missing_key_no_request(self):
        with TemporaryDirectory() as directory, patch("safecube_client.requests.Session") as session:
            with self.assertRaises(SafecubeError) as raised:
                SafecubeClient.from_env(Path(directory) / ".env")
            self.assertEqual(raised.exception.kind, "configuration")
            session.assert_not_called()
