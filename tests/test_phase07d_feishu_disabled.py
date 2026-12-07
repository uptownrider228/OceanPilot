"""Phase 07D keeps paused integration paths inaccessible, including saved legacy sources."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from agent_tools import LogisticsToolSession, ToolIO
from backend_api import create_app
from feature_flags import feishu_integration_enabled
from internal_logistics import LedgerUnavailable, read_feishu_sheet
from llm_config import ModelConfigError
from source_catalog import Source, SourceCatalog


API = "/api/data-sources"
SOURCE_ID = "S" * 22
FILENAME = "Synthetic paused cloud document"


def _no_model():
    raise ModelConfigError("offline fixture")


class PausedFeishuTests(TestCase):
    def test_operator_flag_requires_explicit_true_and_process_env_has_precedence(self):
        with TemporaryDirectory() as root:
            env_file = Path(root) / ".env"
            with patch.dict("os.environ", {}, clear=True):
                self.assertFalse(feishu_integration_enabled(env_file))
                env_file.write_text("ENABLE_FEISHU_INTEGRATION=true\n", encoding="utf-8")
                self.assertTrue(feishu_integration_enabled(env_file))
                for value in ("", "false", "1"):
                    with self.subTest(value=value), patch.dict("os.environ", {"ENABLE_FEISHU_INTEGRATION": value}):
                        self.assertFalse(feishu_integration_enabled(env_file))

    def test_no_feishu_credentials_or_agent_cli_fallback_when_off(self):
        with TemporaryDirectory() as root, patch.dict("os.environ", {"ENABLE_FEISHU_INTEGRATION": "false"}):
            with patch("source_catalog.FeishuProvider.from_env", side_effect=AssertionError("loaded paused credentials")):
                self.assertFalse(SourceCatalog(root).feishu_enabled)
            with patch("internal_logistics.FeishuCliReader.from_env", side_effect=AssertionError("used legacy CLI")):
                with self.assertRaises(LedgerUnavailable):
                    read_feishu_sheet()
                tools = LogisticsToolSession()
                self.assertEqual(tools.execute("query_by_store", "Test store")["data_status"], "source_required")
                self.assertEqual(tools.execute("track_container", "legacy-author-mapping")["data_status"], "unmapped")
                self.assertEqual(tools.stats(), ToolIO())

    def test_endpoints_absent_old_sources_invisible_and_no_remote_calls(self):
        with TemporaryDirectory() as root, patch.dict("os.environ", {"ENABLE_FEISHU_INTEGRATION": "false"}):
            provider = Mock(configured=True)
            previous = SourceCatalog(root, provider, feishu_enabled=True)
            cookie, profile, _ = previous.get(None)
            profile._sources["tracker"] = Source(
                SOURCE_ID, "tracker", "feishu", FILENAME, "Private tab", "connected",
                "2026-12-03T03:00:00+00:00", None, {}, {}, owner_role="owner",
                workbook_token="synthetic", sheet_id="oldtab",
            )
            profile._save()
            current = SourceCatalog(root, provider)
            app = create_app(registry_factory=_no_model, source_catalog_factory=lambda: current)
            with TestClient(app, base_url="http://127.0.0.1:8001", client=("127.0.0.1", 53201)) as http:
                # A disabled callback must not even bootstrap a new browser workspace.
                callback = http.get(f"{API}/feishu/callback?code=mock&state=mock", follow_redirects=False)
                self.assertEqual(callback.status_code, 404)
                self.assertNotIn("set-cookie", callback.headers)
                http.cookies.set("oceanpilot_local_profile", cookie)
                for method, route, body in (
                    ("POST", "feishu/authorize", {"purpose": "read"}),
                    ("POST", "feishu/inspect", {"url": "https://sample.feishu.cn/sheets/synthetic"}),
                    ("POST", "feishu/propose", {"source_id": SOURCE_ID, "container_number": "TEST1234567",
                                                "field": "eta", "value": "2050-11-10"}),
                    ("GET", "proposals/old", None),
                    ("POST", "proposals/old/decision", {"decision": "allow"}),
                    ("POST", f"{SOURCE_ID}/refresh", {}),
                    ("GET", f"{SOURCE_ID}/download", None),
                ):
                    with self.subTest(route=route):
                        response = http.request(method, f"{API}/{route}", json=body)
                        self.assertEqual(response.status_code, 404, response.text)
                data = http.get(API).json()
                self.assertIs(data["feishu_enabled"], False)
                self.assertIs(data["feishu"]["enabled"], False)
                self.assertNotIn(FILENAME, str(data))
                self.assertFalse(any("/feishu/" in path or "/proposals/" in path
                                     for path in http.get("/openapi.json").json()["paths"]))
            self.assertEqual(provider.mock_calls, [])
            self.assertIn(FILENAME, (Path(root) / cookie / "profile.json").read_text(encoding="utf-8"))
