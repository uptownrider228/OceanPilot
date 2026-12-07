"""Offline Phase 05A: replay captured sandbox payloads and mock malformed fields."""

import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from logistics_parser import parse_shipment
from logistics_tools import get_associated_vessel, track_container
from safecube_client import ShipmentResponse


FIXTURES = Path(__file__).with_name("fixtures")


def fixture(number):
    return json.loads((FIXTURES / f"{number}.json").read_text(encoding="utf-8"))


class AssociatedVesselTests(unittest.TestCase):
    def test_container_ais_and_possible_route_stay_separate(self):
        number = "ZZZZ0000000"
        raw = fixture(number)
        tracking = parse_shipment(raw, query_number=number)
        actual = get_associated_vessel(tracking)
        self.assertTrue(actual["simulated"])
        self.assertEqual(actual["source"], "Safecube Sandbox")
        self.assertEqual(actual["ais_status"], "OK")
        self.assertEqual(actual["ais_data_status"], "available")
        self.assertEqual(actual["ais_vessel"], {
            "name": "MSC IVA", "imo": "9962550", "mmsi": "636023397",
            "call_sign": "5LNM9", "flag": "LR",
        })
        self.assertEqual(actual["ais_position"], {
            "latitude": 36.58677, "longitude": -155.9081,
            "updated_at": "2026-11-29T13:39:43Z", "source": "safecube_ais",
        })
        self.assertEqual(actual["container_position"], {
            "latitude": 36.43911, "longitude": -155.63148,
            "updated_at": None, "source": "carrier_shipment",
        })
        self.assertEqual([s["valid_point_count"] for s in actual["route_segments"]], [26, 72])
        self.assertEqual([s["route_type"] for s in actual["route_segments"]], ["SEA", "SEA"])
        provider_path = raw["routeData"]["routeSegments"][-1]["path"]
        points = actual["route_segments"][-1]["path"]
        self.assertEqual([p["longitude"] for p in points], [p["lng"] for p in provider_path])
        self.assertTrue(all(p["source"] == "safecube_shipment_route" for p in points))
        self.assertNotIn("speed", json.dumps(actual))
        self.assertNotIn("course", json.dumps(actual))

    def test_planned_vessel_is_not_a_reported_ais_position(self):
        number = "ZZZZ1000001"
        tracking = parse_shipment(fixture(number), query_number=number)
        actual = get_associated_vessel(tracking)
        self.assertEqual(actual["transport_status"], "PLANNED")
        self.assertEqual(actual["query_number"], number)
        self.assertEqual(actual["container_number"], "MRSU5082883")
        self.assertEqual(actual["vessel_role"], "planned")
        self.assertEqual(actual["ais_status"], "NOT_ON_BOARD")
        self.assertEqual(actual["ais_data_status"], "not_available")
        self.assertIsNone(actual["ais_vessel"])
        self.assertIsNone(actual["ais_position"])
        self.assertIsNone(actual["container_position"])
        self.assertEqual(actual["route_segments"][0]["valid_point_count"], 19)

    def test_invalid_route_points_keep_gaps_and_not_available_ais_stays_unavailable(self):
        raw = {"routeData": {
            "coordinates": {"lat": 0, "lng": 0},
            "routeSegments": [None, {"routeType": "SEA", "path": [
                {"lat": 0, "lng": -180}, {"lat": True, "lng": 0},
                {"lat": 90.01, "lng": 1}, {"lat": 1, "lng": "2"},
                {"lat": 0, "lng": 180, "updatedAt": "not a timestamp"},
            ]}, {"routeType": "LAND", "path": None}],
            "ais": {"status": "NOT_ON_BOARD", "data": {
                "vessel": {"name": "stale"}, "lastVesselPosition": {"lat": 2, "lng": 3},
            }},
        }}
        actual = get_associated_vessel(parse_shipment(raw, query_number="mock"))
        self.assertIsNone(actual["ais_vessel"])
        self.assertIsNone(actual["ais_position"])
        self.assertIsNone(actual["vessel"])
        self.assertEqual(actual["container_position"]["latitude"], 0)
        sea, land = actual["route_segments"]
        self.assertEqual(sea["valid_point_count"], 2)
        self.assertEqual(sea["path"][1:4], [None, None, None])
        self.assertEqual(sea["path"][0]["longitude"], -180)
        self.assertEqual(sea["path"][-1]["longitude"], 180)
        self.assertIsNone(sea["path"][-1]["updated_at"])
        self.assertEqual(land, {"route_type": "LAND", "path": [], "valid_point_count": 0})

    def test_ok_ais_without_position_cannot_inherit_container_coordinates(self):
        raw = {"routeData": {
            "coordinates": {"lat": 1, "lng": 2},
            "ais": {"status": "OK", "data": {"vessel": {"mmsi": 123456789}}},
        }}
        actual = get_associated_vessel(parse_shipment(raw, query_number="mock"))
        self.assertEqual(actual["ais_data_status"], "position_missing")
        self.assertEqual(actual["ais_vessel"]["mmsi"], "123456789")
        self.assertEqual(actual["vessel_role"], "ais_reported")
        self.assertEqual(actual["vessel"]["mmsi"], "123456789")
        self.assertIsNone(actual["ais_position"])
        self.assertEqual(actual["container_position"]["longitude"], 2)

    def test_query_once_and_read_vessel_more_than_once_without_network(self):
        number = "ZZZZ0000000"
        raw = fixture(number)
        client = Mock()
        client.get_shipment.return_value = ShipmentResponse(
            query_number=number, payload=raw, raw_text=json.dumps(raw), http_status=200,
            fetched_at="2026-11-29T16:58:02+00:00",
        )
        tracking = track_container(number, client=client)
        one = get_associated_vessel(tracking)
        self.assertEqual(get_associated_vessel(tracking), one)
        self.assertEqual(one["carrier_updated_at"], raw["metadata"]["updatedAt"])
        self.assertEqual(one["fetched_at"], "2026-11-29T16:58:02+00:00")
        self.assertEqual(client.get_shipment.call_count, 1)

    def test_sandbox_no_data_is_explicit(self):
        actual = get_associated_vessel(parse_shipment(
            {}, query_number="ZZZZ0000002", no_data_reason="SEALINE_HASNT_PROVIDE_INFO"
        ))
        self.assertEqual(actual["data_status"], "no_data")
        self.assertEqual(actual["no_data_reason"], "SEALINE_HASNT_PROVIDE_INFO")
        self.assertEqual(actual["ais_data_status"], "not_reported")
        self.assertIsNone(actual["ais_position"])
        self.assertIsNone(actual["container_position"])
        self.assertEqual(actual["route_segments"], [])
