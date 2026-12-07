"""Phase 05 ETA：样例用于纯逻辑测试，实际沙盒响应的回放另有验收记录。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from logistics_parser import parse_shipment
from schedule_monitor import EtaHistory, ScheduleHistoryError, build_eta_observation, compare_eta, sandbox_family


ETA = "2031-06-10T15:00:00+02:00"
QUERY1 = "2031-05-09T17:00:00+00:00"
QUERY2 = "2031-05-09T17:01:00+00:00"
PORT = "NLRTM"


def mock_snapshot(number="ZZZZ1000001", eta=ETA, *, fetched_at=QUERY1, pod=PORT, pol="FRLEH",
                  voyage="MOCK-01", imo="9000001", carrier="TEST", eta_source="carrier_event",
                  event_status="VAD", event_code="ARRI", updated=QUERY1):
    """私有离线合成输入：不代表任何官方时刻、船只或延误情景。"""
    return {
        "query_number": number, "data_status": "ok", "transport_status": "IN_TRANSIT",
        "source": {"provider": "Safecube", "environment": "sandbox", "simulated": True,
                   "fetched_at": fetched_at, "carrier_updated_at": updated},
        "shipment_number": "MOCK-SHIPMENT-01", "container_number": "MOCK-CONTAINER-01",
        "carrier": {"scac": carrier},
        "route": {"pol": {"location": {"unlocode": pol}}, "pod": {"location": {"unlocode": pod}}},
        "vessel_info": {},
        "schedule": {"eta": {"time": eta, "source": eta_source} if eta else None},
        "events": [{"container_number": "MOCK-CONTAINER-01", "location": {"unlocode": pod},
                    "event_status": event_status, "event_code": event_code, "event_at": eta,
                    "voyage_number": voyage, "vessel": {"imo": imo}, "is_actual": False}],
    }


class EtaComparisonTests(unittest.TestCase):
    def setUp(self):
        self.baseline = build_eta_observation(mock_snapshot())

    def new(self, **kwargs):
        return build_eta_observation(mock_snapshot("ZZZZ1000002", fetched_at=QUERY2, **kwargs))

    def assert_blocked(self, other, reason):
        compared = compare_eta(self.baseline, other)
        self.assertEqual(compared["status"], "not_comparable")
        self.assertEqual(compared["reason"], reason)
        self.assertIsNone(compared["delta_seconds"])

    def test_local_datetime_direction_and_timezone_equivalence(self):
        cases = (
            ("2031-06-10T09:00:00-04:00", "unchanged", 0),
            ("2031-06-10T10:30:00-04:00", "delayed", 5_400),
            ("2031-06-10T14:15:00+02:00", "earlier", -2_700),
        )
        for eta, status, delta in cases:
            with self.subTest(eta=eta):
                compared = compare_eta(self.baseline, self.new(eta=eta))
                self.assertEqual(compared["status"], status)
                self.assertEqual(compared["delta_seconds"], delta)
                self.assertEqual(compared["delta_microseconds"], delta * 1_000_000)

    def test_fractional_deltas_are_exact(self):
        earlier = compare_eta(self.baseline, self.new(eta="2031-06-10T14:59:59.876544+02:00"))
        later = compare_eta(self.baseline, self.new(eta="2031-06-10T15:00:00.123456+02:00"))
        self.assertEqual(earlier["delta_seconds"], "-0.123456")
        self.assertEqual(earlier["delta_microseconds"], -123456)
        self.assertEqual(later["delta_seconds"], "0.123456")
        self.assertEqual(later["delta_microseconds"], 123456)

    def test_missing_eta_and_unzoned_eta_not_compared(self):
        self.assert_blocked(self.new(eta=None), "missing_eta")
        self.assert_blocked(self.new(eta="2031-06-10T15:00:00"), "missing_eta")

    def test_destination_and_origin_must_match(self):
        self.assert_blocked(self.new(pod="NLAMS"), "different_pod")
        self.assert_blocked(self.new(pol="BEANR"), "different_pol")
        self.assert_blocked(self.new(pod=None), "missing_pod")

    def test_different_eta_definitions_and_unverified_berthing(self):
        route = self.new(eta_source="carrier_route_pod")
        self.assertNotEqual(route["eta"]["definition"], self.baseline["eta"]["definition"])
        self.assert_blocked(route, "different_eta_source_or_definition")
        self.assert_blocked(self.new(event_status="UNK"), "unknown_eta_definition")
        self.assert_blocked(self.new(event_code="BERTH"), "unknown_eta_definition")

    def test_route_eta_is_not_bound_to_a_different_actual_voyage_event(self):
        snapshot = mock_snapshot(eta_source="carrier_route_pod")
        snapshot["events"][0]["is_actual"] = True
        route_eta = build_eta_observation(snapshot)
        self.assertEqual(route_eta["eta"]["time"], ETA)
        self.assertIsNone(route_eta["voyage"])
        self.assertEqual(compare_eta(route_eta, route_eta)["reason"], "missing_voyage_identity")

    def test_lack_of_imo_or_voyage_is_not_a_match(self):
        self.assert_blocked(self.new(voyage=None), "missing_voyage_identity")
        self.assert_blocked(self.new(imo=None), "missing_voyage_identity")
        self.assert_blocked(self.new(imo="9000002"), "different_voyage")
        self.assert_blocked(self.new(voyage="MOCK-02"), "different_voyage")
        self.assert_blocked(self.new(carrier="MOCK"), "different_voyage")

    def test_ambiguous_duplicate_final_events_have_no_voyage_witness(self):
        s = mock_snapshot("ZZZZ1000002", fetched_at=QUERY2)
        duplicate = deepcopy(s["events"][0])
        duplicate["voyage_number"] = "MOCK-OTHER"
        s["events"].append(duplicate)
        self.assert_blocked(build_eta_observation(s), "missing_voyage_identity")

    def test_stage_7_never_compared_to_old_voyage(self):
        seventh = build_eta_observation(mock_snapshot("ZZZZ1000007", fetched_at=QUERY2))
        self.assert_blocked(seventh, "stage_7_new_voyage_boundary")
        automatic = build_eta_observation(mock_snapshot("ZZZZ100000", fetched_at=QUERY2))
        self.assertEqual(compare_eta(automatic, seventh)["reason"], "stage_7_new_voyage_boundary")

    def test_other_sandbox_family_with_same_reported_container_is_separate(self):
        other = build_eta_observation(mock_snapshot("ZZZZ2000002", fetched_at=QUERY2))
        self.assert_blocked(other, "different_sandbox_scenario")

    def test_cross_utc_date_and_out_of_order_are_not_comparable(self):
        tomorrow = build_eta_observation(mock_snapshot("ZZZZ1000002", fetched_at="2031-05-10T00:01:00Z"))
        # This could be a rolling Sandbox date shift. Do not classify it as an actual delay.
        self.assert_blocked(tomorrow, "sandbox_date_shift_ambiguous")
        earlier = build_eta_observation(mock_snapshot("ZZZZ1000002", fetched_at="2031-05-09T16:59:00Z"))
        self.assert_blocked(earlier, "invalid_or_out_of_order_query_time")

    def test_older_provider_update_and_different_provider_identity_are_not_compared(self):
        self.assert_blocked(self.new(updated="2031-05-09T16:00:00Z"), "older_provider_update")
        changed = self.new()
        changed["container_number"] = "MOCK-CONTAINER-02"
        self.assert_blocked(changed, "different_shipment_identity")

    def test_existing_transshipment_fixture_no_final_voyage_does_not_use_ais_assumption(self):
        fixture = Path(__file__).with_name("fixtures") / "ZZZZ3000005.json"
        tracking = parse_shipment(json.loads(fixture.read_text()), query_number="ZZZZ3000005",
                                  fetched_at="2026-11-29T23:59:59Z")
        observation = build_eta_observation(tracking)
        self.assertEqual(observation["eta"]["definition"], "estimated_vessel_arrival_at_final_pod")
        self.assertIsNone(observation["voyage"])
        self.assertEqual(compare_eta(observation, observation)["reason"], "missing_voyage_identity")

    def test_only_official_sandbox_and_trustworthy_query_timestamps_allowed(self):
        self.assertEqual(sandbox_family("ZZZZ100000"), ("ZZZZ100000", None))
        self.assertEqual(sandbox_family("ZZZZ1000007"), ("ZZZZ100000", 7))
        self.assertEqual(sandbox_family("ZZZZ0000000"), ("ZZZZ0000000", None))
        for value in ("ZZZZ1000008", "zzzz100000", "LIVE000001"):
            with self.subTest(value=value), self.assertRaises(ScheduleHistoryError):
                sandbox_family(value)
        wrong = mock_snapshot()
        wrong["source"]["environment"] = "production"
        with self.assertRaises(ScheduleHistoryError):
            build_eta_observation(wrong)
        with self.assertRaises(ScheduleHistoryError):
            build_eta_observation(mock_snapshot(fetched_at=None))


class EtaPersistenceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "phase05" / "observations.json"
        self.store = EtaHistory(self.path)

    def test_empty_history_non_destructive_and_record_read_after_restart(self):
        blank = self.store.changes("ZZZZ100000")
        self.assertEqual(blank["data_status"], "no_history")
        self.assertFalse(self.path.exists())
        self.assertEqual(blank["comparison"]["status"], "insufficient_history")
        saved = self.store.record(mock_snapshot("ZZZZ100000"))
        self.assertEqual((saved["queried_at"], saved["data_updated_at"]), (QUERY1, QUERY1))
        self.assertEqual(saved["eta"]["time"], ETA)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(EtaHistory(self.path).history("ZZZZ100000"), [saved])

    def test_failed_and_no_data_records_do_not_substitute_old_eta(self):
        self.store.record(mock_snapshot("ZZZZ100000"))
        self.store.record_failure("ZZZZ100000", queried_at=QUERY2, error_kind="provider", http_status=503,
                                  error_code="sk-example-do-not-log")
        result = self.store.changes("ZZZZ100000")
        self.assertIsNone(result["latest"]["eta"])
        self.assertEqual(result["latest"]["data_status"], "error")
        self.assertEqual(result["comparison"]["reason"], "latest_query_failed")
        self.assertEqual(result["latest"]["error"], {"kind": "provider", "code": None, "http_status": 503})
        self.assertEqual(result["previous"]["eta"]["time"], ETA)
        no_data = mock_snapshot("ZZZZ100000", fetched_at="2031-05-09T17:02:00Z")
        no_data["data_status"] = "no_data"
        no_data["no_data_reason"] = "UNABLE_TO_FIND_SHIPMENT"
        last = self.store.record_and_changes(no_data)
        self.assertIsNone(last["latest"]["eta"])
        self.assertEqual(last["latest"]["no_data_reason"], "UNABLE_TO_FIND_SHIPMENT")

    def test_scenario_history_full_recording_and_only_requested_limit(self):
        self.store.record(mock_snapshot("ZZZZ1000001"))
        self.store.record(mock_snapshot("ZZZZ2000001"))
        observed = self.store.record_and_changes(mock_snapshot("ZZZZ1000002", fetched_at=QUERY2), limit=1)
        self.assertEqual(observed["observation_count"], 1)
        self.assertEqual(observed["latest"]["query_number"], "ZZZZ1000002")
        self.assertIsNone(observed["previous"])
        self.assertEqual(observed["recorded_observation"], observed["latest"])
        self.assertTrue(observed["recorded_is_latest"])
        self.assertEqual(len(observed["history"]), 1)
        self.assertEqual(self.store.history("ZZZZ2000002"), [])
        self.assertEqual(self.store.history("ZZZZ2000002", include_family=True)[0]["query_number"], "ZZZZ2000001")
        with self.assertRaises(ScheduleHistoryError):
            self.store.history("ZZZZ100000", limit=0)

    def test_out_of_order_append_reports_new_observation_not_as_latest(self):
        self.store.record(mock_snapshot("ZZZZ1000002", fetched_at=QUERY2))
        result = self.store.record_and_changes(mock_snapshot("ZZZZ1000002", fetched_at=QUERY1))
        self.assertFalse(result["recorded_is_latest"])
        self.assertEqual(result["latest"]["query_number"], "ZZZZ1000002")
        self.assertEqual(result["recorded_observation"]["queried_at"], QUERY1)
        self.assertEqual(result["latest"]["queried_at"], QUERY2)

    def test_pinned_lookup_cannot_pollute_rolling_base_comparison(self):
        self.store.record(mock_snapshot("ZZZZ100000", fetched_at=QUERY1))
        self.store.record(mock_snapshot("ZZZZ1000004", fetched_at=QUERY2))
        result = self.store.record_and_changes(mock_snapshot("ZZZZ100000", fetched_at="2031-05-09T17:02:00Z"))
        self.assertEqual(result["comparison"]["status"], "unchanged")
        self.assertEqual(result["previous"]["query_number"], "ZZZZ100000")
        self.assertEqual(result["observation_count"], 2)
        self.assertEqual(len(self.store.history("ZZZZ100000", include_family=True)), 3)

    def test_concurrent_append_preserves_every_sample_and_valid_json(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            tuple(pool.map(lambda _: EtaHistory(self.path).record(mock_snapshot("ZZZZ100000")), range(12)))
        written = json.loads(self.path.read_text())
        self.assertEqual(len(written["observations"]), 12)
        self.assertEqual(self.store.changes("ZZZZ100000", limit=3)["observation_count"], 12)
        self.assertEqual([p.name for p in self.path.parent.glob("*.tmp")], [])

    def test_corrupted_history_is_never_silently_reset(self):
        self.path.parent.mkdir()
        self.path.write_text('{"version": 1, "observations": NaN}')
        with self.assertRaises(ScheduleHistoryError):
            self.store.record(mock_snapshot())
        self.assertEqual(self.path.read_text(), '{"version": 1, "observations": NaN}')


if __name__ == "__main__":
    unittest.main()
