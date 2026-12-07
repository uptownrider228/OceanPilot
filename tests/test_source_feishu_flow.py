"""Phase 07B HTTP permission/confirmation tests with fully synthetic Feishu."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi.testclient import TestClient

from backend_api import create_app
from llm_config import ModelConfigError
from source_catalog import SourceCatalog
from source_feishu import (
    AUTHORIZE_URL, READ_SCOPES, WRITE_SCOPE, FeishuGrant, FeishuRemoteError, FeishuTab, FeishuWorkbook,
)
from source_files import SheetData


BASE = "/api/data-sources"
BOOK = "SyntheticWorkbook07B"
TAB = "synthetictab"
CARGO = "TEST7654321"
OLD = "2026-12-03T09:00:00+08:00"
NEW = "2026-12-04T10:00:00+08:00"
TITLE = "Synthetic permission demo"
OWNER = "ou_synthetic_owner"
OTHER = "ou_synthetic_collaborator"
FIXTURE_ACCESS = "mock-internal-only-access"


def unavailable_registry():
    raise ModelConfigError("No production provider in this test.")


class SyntheticFeishu:
    configured = True
    picker = False

    def __init__(self):
        self.role = "owner"
        self.current = OLD
        self.delegated_read = True
        self.writes = []
        self.attempts = []
        self.exchanges = []

    def authorization_url(self, state, verifier, *, write=False):
        self.attempts.append((state, verifier, write))
        return AUTHORIZE_URL + "?" + urlencode({"state": state, "mock_intent": "write" if write else "read"})

    def exchange(self, code, verifier, *, write=False):
        self.exchanges.append((code, verifier, write))
        scopes = frozenset((*READ_SCOPES, *((WRITE_SCOPE,) if write else ())))
        actor = OTHER if code == "switch_account" or self.role == "collaborator" else OWNER
        return FeishuGrant(FIXTURE_ACCESS, None, time() + 120, None, scopes, actor)

    def refresh(self, grant):
        raise AssertionError("This test does not enable refresh")

    def inspect(self, grant, token):
        if not self.delegated_read:
            raise FeishuRemoteError(403, "mock denied", "feishu_forbidden")
        assert grant.expires_at > time() and token == BOOK
        return FeishuWorkbook(BOOK, TITLE, self.role, (FeishuTab(TAB, "Tracker", 2, 3),))

    def read_sheet(self, grant, workbook, sheet_id):
        assert workbook.token == BOOK and sheet_id == TAB
        return SheetData(TAB, "Tracker", (("Container number", "ETA", "Transport status"),
                                         (CARGO, self.current, "called")))

    def compare_write(self, grant, book_token, sheet_id, **edit):
        assert WRITE_SCOPE in grant.scopes and self.role == "owner"
        assert book_token == BOOK and sheet_id == TAB and grant.open_id == OWNER
        assert edit["cell"] == "B2" and edit["expected"] == self.current
        assert edit["identity_cell"] == "A2" and edit["expected_identity"] == CARGO
        assert edit["header_cell"] == "B1" and edit["expected_header"] == "ETA"
        self.writes.append(dict(edit))
        self.current = edit["value"]


class FeishuFlowTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.provider = SyntheticFeishu()
        self.source_path = Path(temp) / "catalog"
        self.catalog = SourceCatalog(self.source_path, self.provider, feishu_enabled=True)
        self.app = create_app(registry_factory=unavailable_registry, source_catalog_factory=lambda: self.catalog, feishu_enabled=True)
        self.http = self.enterContext(self.make_http())

    def make_http(self):
        return TestClient(self.app, base_url="http://127.0.0.1:8001", client=("127.0.0.1", 53201))

    def oauth(self, *, purposes="read", proposal_id=None, grant_code="authorization_1", client=None):
        client = self.http if client is None else client
        reply = client.post(BASE + "/feishu/authorize", json={"purpose": purposes, "proposal_id": proposal_id})
        self.assertEqual(reply.status_code, 200, reply.text)
        start = parse_qs(urlsplit(reply.json()["url"]).query)["state"][0]
        self.assertEqual(len(start), 43)
        callback = client.get(BASE + "/feishu/callback", params={"state": start, "code": grant_code},
                              follow_redirects=False)
        self.assertEqual(callback.status_code, 303)
        self.assertNotIn(grant_code, callback.headers["Location"])
        self.assertNotIn(FIXTURE_ACCESS, callback.text + repr(callback.headers))
        return start, callback

    def inspect(self, client=None):
        client = self.http if client is None else client
        response = client.post(BASE + "/feishu/inspect", json={"url": f"https://sample.feishu.cn/sheets/{BOOK}?sheet={TAB}"})
        return response

    def source(self):
        reply = self.inspect()
        self.assertEqual(reply.status_code, 200, reply.text)
        draft = reply.json()
        self.assertEqual([x["id"] for x in draft["sheets"]], [TAB])
        self.assertEqual(draft["suggested_sheet_id"], TAB)
        self.assertNotIn(FIXTURE_ACCESS, reply.text)
        selected = {"draft_id": draft["draft_id"], "sheet_id": TAB, "purpose": "tracker"}
        preview = self.http.post(BASE + "/preview", json=selected)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["owner_role"], self.provider.role)
        attached = self.http.post(BASE + "/connect", json=selected)
        self.assertEqual(attached.status_code, 200, attached.text)
        info = attached.json()
        self.assertEqual(info["owner_role"], self.provider.role)
        self.assertEqual(info["access"], "read_only")
        return info["id"]

    def proposal(self, source):
        res = self.http.post(BASE + "/feishu/propose", json={
            "source_id": source, "container_number": CARGO, "field": "eta", "value": NEW,
        })
        return res

    def audit(self):
        logs = list(self.source_path.glob("*/audit.jsonl"))
        self.assertEqual(len(logs), 1)
        raw = logs[0].read_text("utf-8")
        self.assertNotIn(FIXTURE_ACCESS, raw)
        return [json.loads(line) for line in raw.splitlines()]

    def test_onboarding_cookie_oauth_state_is_profile_bound_single_use_and_never_persisted(self):
        first = self.http.get(BASE)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue(first.json()["feishu"]["configured"])
        self.assertFalse(first.json()["feishu"]["authorized"])
        self.assertFalse(first.json()["demo_enabled"])
        self.assertEqual(first.json()["sources"], [])
        self.assertIn("HttpOnly", first.headers["set-cookie"])
        self.assertIn("SameSite=Lax", first.headers["set-cookie"])
        auth = self.http.post(BASE + "/feishu/authorize", json={"purpose": "read"})
        self.assertEqual(auth.status_code, 200, auth.text)
        start = parse_qs(urlsplit(auth.json()["url"]).query)["state"][0]
        another = self.make_http()
        self.addCleanup(another.close)
        misplaced = another.get(BASE + "/feishu/callback", params={"state": start, "code": "unused_auth"},
                                follow_redirects=False)
        self.assertTrue(misplaced.headers["Location"].endswith("oauth=denied"))
        self.assertEqual(self.provider.exchanges, [])
        good = self.http.get(BASE + "/feishu/callback", params={"state": start, "code": "valid_auth"},
                             follow_redirects=False)
        self.assertEqual(good.headers["Location"], "/?sources=1")
        replay = self.http.get(BASE + "/feishu/callback", params={"state": start, "code": "duplicate_auth"},
                               follow_redirects=False)
        self.assertTrue(replay.headers["Location"].endswith("oauth=denied"))
        self.assertEqual(self.provider.exchanges[0][0], "valid_auth")
        self.assertEqual(len(self.provider.exchanges), 1)
        source = self.source()
        self.assertEqual(another.get(BASE).json()["sources"], [])
        self.assertEqual(another.post(f"{BASE}/{source}/refresh").status_code, 404)
        self.assertTrue(all(FIXTURE_ACCESS not in f.read_text("utf-8") for f in self.source_path.glob("*/profile.json")))

    def test_permission_revoked_during_refresh_never_reuses_cloud_snapshot(self):
        _, callback = self.oauth()
        self.assertEqual(callback.headers["Location"], "/?sources=1")
        source = self.source()
        self.provider.delegated_read = False
        denied = self.http.post(BASE + f"/{source}/refresh")
        self.assertEqual(denied.status_code, 403, denied.text)
        self.assertEqual(self.http.get(BASE).json()["sources"][0]["status"], "reconnect_required")
        self.assertEqual(self.inspect().status_code, 403)
        self.assertEqual(self.provider.writes, [])

    def test_collaborator_can_read_but_owner_only_write_proposal_is_denied(self):
        self.provider.role = "collaborator"
        self.oauth()
        source = self.source()
        denial = self.proposal(source)
        self.assertEqual(denial.status_code, 403, denial.text)
        self.assertEqual(denial.json()["error"]["code"], "owner_required")
        self.assertEqual(self.provider.writes, [])

    def test_cancellation_even_after_write_consent_writes_nothing_and_replay_is_denied(self):
        self.oauth()
        source = self.source()
        preview = self.proposal(source)
        self.assertEqual(preview.status_code, 200, preview.text)
        view = preview.json()
        self.assertEqual((view["old_value"], view["new_value"], view["role"]), (OLD, NEW, "owner"))
        proposal = view["id"]
        self.oauth(purposes="write", proposal_id=proposal)
        cancelled = self.http.post(BASE + f"/proposals/{proposal}/decision", json={"decision": "cancel"})
        self.assertEqual(cancelled.json()["status"], "cancelled")
        replay = self.http.post(BASE + f"/proposals/{proposal}/decision", json={"decision": "allow"})
        self.assertEqual(replay.status_code, 409)
        self.assertEqual(self.provider.current, OLD)
        self.assertEqual(self.provider.writes, [])
        self.assertIn("cancelled", [a.get("result") for a in self.audit()])

    def test_owner_scope_and_allow_once_cannot_be_reused_for_another_proposal(self):
        self.oauth()
        source = self.source()
        preview = self.proposal(source)
        self.assertEqual(preview.status_code, 200, preview.text)
        p = preview.json()["id"]
        no_scope = self.http.post(BASE + f"/proposals/{p}/decision", json={"decision": "allow"})
        self.assertEqual(no_scope.json()["status"], "authorization_required")
        self.assertEqual(self.provider.writes, [])
        _, wrong_owner = self.oauth(purposes="write", proposal_id=p, grant_code="switch_account")
        self.assertTrue(wrong_owner.headers["Location"].endswith("oauth=denied"))
        self.assertEqual(self.provider.writes, [])
        self.oauth(purposes="write", proposal_id=p)
        confirmed = self.http.post(BASE + f"/proposals/{p}/decision", json={"decision": "allow"})
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(confirmed.json()["status"], "written")
        self.assertEqual(len(self.provider.writes), 1)
        self.assertEqual(self.provider.current, NEW)
        replay = self.http.post(BASE + f"/proposals/{p}/decision", json={"decision": "allow"})
        self.assertEqual(replay.status_code, 409)
        alternate = self.http.post(BASE + "/feishu/propose", json={
            "source_id": source, "container_number": CARGO, "field": "eta", "value": OLD,
        })
        self.assertEqual(alternate.status_code, 200, alternate.text)
        blocked = self.http.post(BASE + f"/proposals/{alternate.json()['id']}/decision", json={"decision": "allow"})
        self.assertEqual(blocked.json()["status"], "authorization_required")
        self.assertEqual(len(self.provider.writes), 1)
        self.assertEqual(self.provider.current, NEW)
        self.assertIn("verified", [a.get("result") for a in self.audit()])
