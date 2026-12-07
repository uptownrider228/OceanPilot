"""本地契约：使用独立时钟和模拟 Safecube 请求，不访问网络或更改台账。"""

from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from poll_schedule import MIN_REQUEST_GAP, main, poll
from safecube_client import SafecubeError, ShipmentResponse
from schedule_monitor import EtaHistory, ScheduleHistoryError


Q1 = "ZZZZ100000"
Q2 = "ZZZZ3000005"
BASELINE = {"query_number": Q1, "data_status": "ok", "queried_at": "2026-12-01T00:00:00Z",
            "data_updated_at": "2026-11-30T23:55:00Z",
            "eta": {"time": "2026-12-05T00:00:00Z", "source": "carrier_event"}}
FAILURE = {"query_number": Q1, "data_status": "error", "queried_at": "2026-12-01T00:00:02Z",
           "eta": None, "data_updated_at": None}


class FakeClock:
    def __init__(self):
        self.time = 0.0
        self.waits = []

    def read(self):
        return self.time

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.time += seconds


class StubClient:
    started = 0
    finished = 0

    def __enter__(self):
        self.started += 1
        return self

    def __exit__(self, *_):
        self.finished += 1


class PollingTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.client = StubClient()
        self.factory = Mock(return_value=self.client)
        self.events = []
        self.attempt_times = []
        self.store = Mock()
        self.store.history.return_value = [FAILURE, {**BASELINE, "query_number": "ZZZZ1000007"}, BASELINE]
        self.store.record_failure.return_value = FAILURE
        self.store.record_and_changes.return_value = {
            "latest": BASELINE, "comparison": {"status": "delayed", "delta_seconds": 3600},
        }

    def invoke(self, numbers, **kwargs):
        return poll(numbers, store=self.store, client_factory=self.factory, emit=self.events.append,
                    clock=self.clock.read, wait=self.clock.sleep, **kwargs)

    def track(self, number, *, client):
        self.assertIs(client, self.client)
        self.attempt_times.append((number, self.clock.read()))
        return {"query_number": number, "data_status": "ok"}

    def test_repeat_and_dedup_with_monotonic_rate_floor(self):
        with patch("poll_schedule.track_container", side_effect=self.track):
            code = self.invoke([Q1, Q1, Q2], cycles=2, interval=3)
        self.assertEqual(code, 0)
        for actual, expected in zip(self.attempt_times, [(Q1, 0), (Q2, MIN_REQUEST_GAP), (Q1, 3), (Q2, 3+MIN_REQUEST_GAP)]):
            self.assertEqual(actual[0], expected[0])
            self.assertAlmostEqual(actual[1], expected[1])
        self.assertEqual(len(self.attempt_times), 4)
        self.assertEqual((self.client.started, self.client.finished), (1, 1))
        self.assertEqual(self.store.record_and_changes.call_count, 4)
        self.assertEqual(self.events[-1]["cycles_completed"], 2)
        self.assertEqual(self.events[-1]["requests"], 4)
        self.assertEqual(self.events[-1]["observations"], 4)
        self.assertEqual(self.events[0]["comparison"]["delta_seconds"], 3600)
        self.assertTrue(all(e["simulated"] and e["source"] == "Safecube Sandbox" for e in self.events))

    def test_network_failure_records_attempt_separates_stale_and_continues(self):
        error = SafecubeError("network", "DO_NOT_OUTPUT_THIS")
        with patch("poll_schedule.track_container", side_effect=[error, {"data_status": "ok"}]):
            code = self.invoke([Q1, Q2])
        self.assertEqual(code, 1)
        self.assertEqual(self.events[0]["status"], "fetch_error")
        self.assertFalse(self.events[0]["fresh"])
        self.assertIsNone(self.events[0]["observation"]["eta"])
        self.assertEqual(self.events[0]["previous_stale"], BASELINE)
        self.assertIn("fresh", self.events[1])
        self.assertTrue(self.events[1]["fresh"])
        self.assertNotIn("DO_NOT_OUTPUT_THIS", str(self.events))
        self.assertEqual(self.events[-1]["failure_records"], 1)
        self.store.record_failure.assert_called_once_with(Q1, error_kind="network", http_status=None, error_code=None)

    def test_rate_limit_auth_and_quota_stop_without_retry(self):
        for kind, status, code_ in (("rate_limit", 429, None), ("authentication", 403, None),
                                    ("provider", 402, "NO_CREDITS_LEFT")):
            with self.subTest(kind=kind):
                self.events.clear()
                with patch("poll_schedule.track_container",
                           side_effect=SafecubeError(kind, "not forwarded", http_status=status, code=code_)) as tracked:
                    code = self.invoke([Q1, Q2], cycles=8)
                self.assertEqual(code, 1)
                self.assertEqual(tracked.call_count, 1)
                self.assertEqual(self.events[-1]["reason"], "blocked")
                self.assertEqual(self.events[-1]["cycles_completed"], 0)

    def test_missing_eta_is_a_persisted_new_observation(self):
        self.store.record_and_changes.return_value = {
            "latest": {**BASELINE, "eta": None, "data_status": "no_data"},
            "comparison": {"status": "not_comparable", "reason": "missing_eta"},
        }
        with patch("poll_schedule.track_container", return_value={"data_status": "no_data"}):
            code = self.invoke([Q1])
        self.assertEqual(code, 0)
        self.assertTrue(self.events[0]["fresh"])
        self.assertTrue(self.events[0]["recorded"])
        self.assertIsNone(self.events[0]["observation"]["eta"])
        self.assertEqual(self.events[0]["comparison"]["reason"], "missing_eta")

    def test_recorded_observation_not_latest_never_reports_an_old_entry_as_fresh(self):
        self.store.record_and_changes.return_value = {
            "recorded_observation": BASELINE,
            "latest": {**BASELINE, "queried_at": "2026-12-01T20:00:00Z"},
            "comparison": {"status": "delayed", "delta_seconds": 3000},
        }
        with patch("poll_schedule.track_container", return_value={"data_status": "ok"}):
            self.assertEqual(self.invoke([Q1]), 0)
        self.assertEqual(self.events[0]["observation"], BASELINE)
        self.assertEqual(self.events[0]["comparison"], {
            "status": "not_comparable", "reason": "recorded_observation_not_latest",
            "delta_seconds": None, "delta_microseconds": None,
        })

    def test_real_parser_and_history_round_trip_using_captured_sandbox_fixture(self):
        # The captured dynamic base is a stage-7 voyage with a different ETA definition;
        # use pinned stage 1's final-POD carrier arrival as the positive comparison witness.
        pinned = "ZZZZ1000001"
        raw = (Path(__file__).with_name("fixtures") / f"{pinned}.json").read_text(encoding="utf-8")
        self.client.get_shipment = Mock(side_effect=[
            ShipmentResponse(pinned, json.loads(raw), raw, 200, "2026-12-01T00:00:00Z"),
            ShipmentResponse(pinned, json.loads(raw), raw, 200, "2026-12-01T00:00:02Z"),
        ])
        with TemporaryDirectory() as folder:
            self.store = EtaHistory(Path(folder) / "history.json")
            self.assertEqual(self.invoke([pinned], cycles=2, interval=2), 0)
            saved = self.store.history(pinned)
            self.assertEqual([row["queried_at"] for row in saved],
                             ["2026-12-01T00:00:02Z", "2026-12-01T00:00:00Z"])
            self.assertTrue(saved[0]["data_updated_at"])
            self.assertEqual(self.events[1]["comparison"]["status"], "unchanged")
            self.assertEqual(self.events[1]["comparison"]["delta_seconds"], 0)
            self.assertEqual(self.events[1]["comparison_scope"], "reported_sandbox_values_only")

    def test_deadline_prevents_starting_next_http_request(self):
        with patch("poll_schedule.track_container", side_effect=self.track):
            code = self.invoke([Q1, Q2], cycles=3, max_runtime=0.5)
        self.assertEqual(code, 1)
        self.assertEqual(self.attempt_times, [(Q1, 0)])
        self.assertAlmostEqual(self.clock.time, 0.5)
        self.assertEqual(self.events[-1]["reason"], "deadline")
        self.assertEqual(self.events[-1]["cycles_completed"], 0)

    def test_continuous_mode_can_end_at_an_explicit_deadline(self):
        with patch("poll_schedule.track_container", side_effect=self.track):
            code = self.invoke([Q1], cycles=0, interval=2, max_runtime=5)
        self.assertEqual(code, 0)
        self.assertEqual(self.attempt_times, [(Q1, 0), (Q1, 2), (Q1, 4)])
        self.assertEqual(self.events[-1]["reason"], "deadline")
        self.assertEqual(self.events[-1]["cycles_completed"], 3)

    def test_keyboard_interrupt_stops_and_closes_client(self):
        with patch("poll_schedule.track_container", side_effect=KeyboardInterrupt):
            code = self.invoke([Q1], cycles=0)
        self.assertEqual(code, 130)
        self.assertEqual(self.client.finished, 1)
        self.assertEqual(self.events[-1]["reason"], "interrupted")
        self.store.record_and_changes.assert_not_called()

    def test_store_failure_stops_without_repeated_fetches_or_raw_errors(self):
        self.store.record_and_changes.side_effect = ScheduleHistoryError("not forwarded")
        with patch("poll_schedule.track_container", return_value={"data_status": "ok"}) as tracked:
            code = self.invoke([Q1, Q2], cycles=2)
        self.assertEqual(code, 1)
        self.assertEqual(tracked.call_count, 1)
        self.assertTrue(self.events[0]["fresh"])
        self.assertFalse(self.events[0]["recorded"])
        self.assertNotIn("not forwarded", str(self.events))
        self.assertEqual(self.events[-1]["reason"], "history_error")

    def test_validation_precedes_creating_client_and_raises_cli_error(self):
        for numbers in ([], ["zzzz100000"], ["ZZZZ1000008"], ["MSCU1234567"]):
            with self.subTest(numbers=numbers), self.assertRaises(ValueError):
                self.invoke(numbers)
        with self.assertRaises(ValueError):
            self.invoke([Q1], interval=float("nan"))
        self.factory.assert_not_called()
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc:
            main(["zzzz100000"])
        self.assertEqual(exc.exception.code, 2)

    def test_cli_wires_explicit_paths_and_limits(self):
        with patch("poll_schedule.EtaHistory", return_value=self.store) as ctor, \
             patch("poll_schedule.poll", return_value=0) as run:
            self.assertEqual(main([Q1, "--cycles", "2", "--interval", "2", "--max-runtime", "5",
                                   "--history", "sandbox.json", "--env-file", "local.env"]), 0)
        ctor.assert_called_once_with(Path("sandbox.json"))
        self.assertEqual(run.call_args.args, ([Q1],))
        self.assertEqual(run.call_args.kwargs["cycles"], 2)
        self.assertEqual(run.call_args.kwargs["interval"], 2)
        self.assertEqual(run.call_args.kwargs["max_runtime"], 5)


if __name__ == "__main__":
    unittest.main()
