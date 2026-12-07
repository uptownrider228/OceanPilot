"""Offline Feishu API mocks; no real authorization or spreadsheet mutation."""

from base64 import urlsafe_b64encode
from hashlib import sha256
import json
import unittest
from urllib.parse import parse_qs, unquote, urlsplit

from source_feishu import (
    API_ORIGIN, AUTHORIZE_URL, DEFAULT_REDIRECT, OFFLINE_SCOPE, OAUTH_TOKEN_URL,
    PICKER_SCOPE, READ_SCOPES, WRITE_SCOPE, FeishuGrant, FeishuProvider, FeishuRemoteError,
    make_pkce, parse_sheet_url,
)


BOOK = "FixtureSheetWorkbook123"
NOT_BOOK = "OtherWorkbook987"
TAB = "public1"
DOC_TITLE = "Mock authorization workbook"
TAB_NAME = "Mock container tab"
OWNER = "ou_mock_owner"
OTHER = "ou_mock_collaborator"
_SECRET = "local-mock-app-only-secret"
_ACCESS = "only-mock-user-token"
_REFRESH = "only-mock-refresh-token"
_STATE = "a" * 40
_VERIFIER = "a" * 60


def envelope(data):
    return {"code": 0, "data": data}


class MockResponse:
    def __init__(self, payload, status=200):
        self.status_code = status
        self.data = json.dumps(payload, ensure_ascii=False).encode()
    def __enter__(self):
        return self
    def __exit__(self, *_):
        pass
    def iter_content(self, chunk_size):
        for i in range(0, len(self.data), chunk_size):
            yield self.data[i:i + chunk_size]


class FakeWire:
    """Ordered request expectations plus restrictions common to every API call."""

    def __init__(self, *script):
        self.script = list(script)
        self.sent = []

    @staticmethod
    def expected(method, suffix, payload, status=200):
        return method, suffix, MockResponse(payload, status)

    def __call__(self, method, url, **options):
        if not self.script:
            raise AssertionError("Unexpected network request")
        wanted_method, suffix, response = self.script.pop(0)
        assert method == wanted_method, (method, wanted_method)
        assert url.startswith((API_ORIGIN, "https://accounts.feishu.cn/")), url
        assert unquote(url).endswith(suffix), (url, suffix)
        assert options.get("allow_redirects") is False
        assert options.get("stream") is True
        self.sent.append((method, url, options))
        return response

    def done(self):
        assert not self.script, "Expected requests not completed."


def grant(actor=OWNER, *, write=False):
    scopes = frozenset((*READ_SCOPES, *((WRITE_SCOPE,) if write else ())))
    return FeishuGrant(_ACCESS, None, 1_000, None, scopes, actor)


def token_answer(*, write=False, offline=False, picker=False, access=_ACCESS, refresh=_REFRESH):
    scopes = [*READ_SCOPES, *((WRITE_SCOPE,) if write else ()), *((OFFLINE_SCOPE,) if offline else ()),
              *((PICKER_SCOPE,) if picker else ())]
    payload = {"code": 0, "access_token": access, "token_type": "Bearer",
               "expires_in": 1800, "scope": " ".join(scopes)}
    if offline:
        payload.update(refresh_token=refresh, refresh_token_expires_in=1500)
    return payload


def view_permission(allowed=True):
    return FakeWire.expected("GET", f"/{BOOK}/members/auth", envelope({"auth_result": allowed}))


def inspect_steps(*, actor=OWNER, rows=7, columns=3):
    def tab(tab_id, **fields):
        return {"sheet_id": tab_id, "title": TAB_NAME, "hidden": False, "resource_type": "sheet",
                "grid_properties": {"row_count": rows, "column_count": columns}, **fields}
    return [
        view_permission(),
        FakeWire.expected("POST", "/metas/batch_query", envelope({"metas": [
            {"doc_token": BOOK, "doc_type": "sheet", "owner_id": actor, "title": DOC_TITLE}
        ]})),
        FakeWire.expected("GET", f"/{BOOK}/sheets/query", envelope({"sheets": [
            tab(TAB), {**tab("hidden1"), "hidden": True}, {**tab("badres1"), "resource_type": "bitable"},
        ]})),
    ]


def range_response(addr, rows, *, revision=21, token=BOOK):
    return FakeWire.expected("GET", f"/values/{TAB}!{addr}", envelope({
        "revision": revision, "spreadsheetToken": token, "valueRange": {
            "range": f"{TAB}!{addr}", "revision": revision, "majorDimension": "ROWS", "values": rows,
        },
    }))


class FeishuOAuthTests(unittest.TestCase):

    def provider(self, wire=None, **options):
        return FeishuProvider("cli_mock123", _SECRET, request=wire, now=lambda: 100, **options)

    def test_link_only_reads_identity_from_real_feishu_sheets_url_shape(self):
        self.assertEqual(parse_sheet_url(f"https://mock.feishu.cn/sheets/{BOOK}?sheet={TAB}"), (BOOK, TAB))
        for bad in (
            f"http://feishu.cn/sheets/{BOOK}", f"https://feishu.cn.evil.invalid/sheets/{BOOK}",
            f"https://mock.feishu.cn/wiki/{BOOK}", f"https://mock.feishu.cn/base/{BOOK}",
            f"https://mock.feishu.cn@other.invalid/sheets/{BOOK}",
            f"https://mock.feishu.cn:8080/sheets/{BOOK}", f"https://mock.feishu.cn/sheets/{BOOK}%2Fx",
        ):
            with self.subTest(bad=bad), self.assertRaises(FeishuRemoteError) as raised:
                parse_sheet_url(bad)
            self.assertEqual(raised.exception.code, "feishu_link")

    def test_oauth_authorization_uses_pkce_and_read_only_default(self):
        provider = self.provider()
        verifier = make_pkce()
        parts = urlsplit(provider.authorization_url(_STATE, verifier))
        self.assertTrue(AUTHORIZE_URL.endswith(parts.path))
        self.assertEqual(parts.netloc, "accounts.feishu.cn")
        query = parse_qs(parts.query)
        self.assertEqual(set(query["scope"][0].split()), set(READ_SCOPES))
        self.assertEqual(query["redirect_uri"], [DEFAULT_REDIRECT])
        self.assertEqual(query["response_type"], ["code"])
        self.assertEqual(query["state"], [_STATE])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        self.assertEqual(query["code_challenge"], [challenge])
        # The consent link never embeds the verifier or app secret.
        self.assertNotIn(verifier, parts.query)
        self.assertNotIn(_SECRET, parts.query)
        write = parse_qs(urlsplit(provider.authorization_url(_STATE, verifier, write=True)).query)
        self.assertEqual(set(write["scope"][0].split()), {*READ_SCOPES, WRITE_SCOPE})
        self.assertNotIn(OFFLINE_SCOPE, write["scope"][0])

    def test_unconfigured_and_foreign_redirect_do_not_create_a_link(self):
        with self.assertRaisesRegex(FeishuRemoteError, "not configured"):
            FeishuProvider().authorization_url(_STATE, _VERIFIER)
        with self.assertRaisesRegex(FeishuRemoteError, "not configured"):
            FeishuProvider("cli_mock123", _SECRET, "https://other.invalid/api/data-sources/feishu/callback").authorization_url(
                _STATE, _VERIFIER)

    def test_exchange_v3_checks_granted_scopes_and_reads_authenticated_open_id(self):
        wire = FakeWire(FakeWire.expected("POST", "/oauth/v3/token", token_answer()),
                        FakeWire.expected("GET", "/authen/v1/user_info", envelope({"open_id": OWNER})))
        result = self.provider(wire).exchange("authCode", _VERIFIER)
        self.assertEqual(result.open_id, OWNER)
        self.assertEqual(result.expires_at, 1900)
        self.assertIsNone(result.refresh_token)
        self.assertNotIn(_ACCESS, repr(result))
        self.assertNotIn(OWNER, repr(result))
        first, second = wire.sent
        self.assertEqual(first[1], OAUTH_TOKEN_URL)
        self.assertEqual(first[2]["data"]["scope"], " ".join(READ_SCOPES))
        self.assertEqual(first[2]["data"]["code_verifier"], _VERIFIER)
        self.assertEqual(second[2]["headers"]["Authorization"], f"Bearer {_ACCESS}")
        wire.done()

    def test_default_read_exchange_rejects_a_write_scope_even_if_provider_grants_it(self):
        wire = FakeWire(FakeWire.expected("POST", "/oauth/v3/token", token_answer(write=True)))
        with self.assertRaises(FeishuRemoteError) as raised:
            self.provider(wire).exchange("authCode", _VERIFIER)
        self.assertEqual(raised.exception.code, "feishu_scope")
        wire.done()

    def test_refresh_is_optional_and_rotates_token_with_unchanged_identity(self):
        wire = FakeWire(
            FakeWire.expected("POST", "/oauth/v3/token", token_answer(offline=True)),
            FakeWire.expected("GET", "/authen/v1/user_info", envelope({"open_id": OWNER})),
            FakeWire.expected("POST", "/oauth/v3/token", token_answer(offline=True, access="new-access",
                                                                     refresh="new-refresh")),
            FakeWire.expected("GET", "/authen/v1/user_info", envelope({"open_id": OWNER})),
        )
        p = self.provider(wire, offline=True)
        old = p.exchange("authCode", _VERIFIER)
        new = p.refresh(old)
        self.assertEqual(new.open_id, OWNER)
        self.assertEqual(new.refresh_token, "new-refresh")
        self.assertEqual(wire.sent[2][2]["data"]["grant_type"], "refresh_token")
        self.assertEqual(wire.sent[2][2]["data"]["refresh_token"], _REFRESH)
        wire.done()

    def test_picker_requires_explicit_optional_scope_and_filters_non_sheet_entries(self):
        denied_wire = FakeWire()
        with self.assertRaises(FeishuRemoteError):
            self.provider(denied_wire, picker=True).list_workbooks(grant())
        denied_wire.done()
        wire = FakeWire(FakeWire.expected("GET", "/drive/v1/files", envelope({"files": [
            {"type": "sheet", "token": BOOK, "name": DOC_TITLE},
            {"type": "bitable", "token": "secretbase", "name": "irrelevant"},
        ]})))
        picker_grant = FeishuGrant(_ACCESS, None, 1_000, None,
                                  frozenset((*READ_SCOPES, PICKER_SCOPE)), OWNER)
        choices = self.provider(wire, picker=True).list_workbooks(picker_grant)
        self.assertEqual([(item.token, item.title) for item in choices], [(BOOK, DOC_TITLE)])
        wire.done()


class FeishuSourcePermissionTests(unittest.TestCase):

    def provider(self, wire):
        return FeishuProvider("cli_mock123", _SECRET, request=wire, now=lambda: 100)

    def test_owner_and_shared_role_use_verified_metadata_and_open_id(self):
        for actor, expected in ((OWNER, "owner"), (OTHER, "collaborator")):
            with self.subTest(role=expected):
                wire = FakeWire(*inspect_steps())
                book = self.provider(wire).inspect(grant(actor), BOOK)
                self.assertEqual(book.title, DOC_TITLE)
                self.assertEqual(book.role, expected)
                self.assertEqual([(row.id, row.name) for row in book.tabs], [(TAB, TAB_NAME)])
                self.assertEqual(wire.sent[1][2]["params"], {"user_id_type": "open_id"})
                self.assertEqual(wire.sent[1][2]["json"]["request_docs"], [{"doc_token": BOOK, "doc_type": "sheet"}])
                wire.done()

    def test_no_access_is_denied_before_metadata_or_sheet_calls(self):
        wire = FakeWire(view_permission(False))
        with self.assertRaises(FeishuRemoteError) as raised:
            self.provider(wire).inspect(grant(), BOOK)
        self.assertEqual((raised.exception.status, raised.exception.code), (403, "feishu_forbidden"))
        wire.done()

    def test_vendor_body_never_leaks_credentials_or_forbidden_detail(self):
        wire = FakeWire(FakeWire.expected("GET", f"/{BOOK}/members/auth",
                                          {"code": 1310213, "msg": f"{_SECRET} {_ACCESS}"}, 400))
        with self.assertRaises(FeishuRemoteError) as raised:
            self.provider(wire).inspect(grant(), BOOK)
        self.assertEqual(raised.exception.status, 403)
        self.assertNotIn(_SECRET, str(raised.exception))
        self.assertNotIn(_ACCESS, str(raised.exception))
        wire.done()

    def test_bounded_read_only_uses_selected_tab_preserves_inside_empty_and_formatted_values(self):
        source = [["SKU", "Quantity", "Latest ETA"], ["00042", 20, "2026-12-02 15:10"], [],
                  ["00043", "8", "2026-12-03 09:00"]]
        wire = FakeWire(*inspect_steps(), range_response("A1:C7", source))
        provider = self.provider(wire)
        work = provider.inspect(grant(OTHER), BOOK)
        with self.assertRaises(FeishuRemoteError):
            provider.read_sheet(grant(OTHER), work, "hidden1")
        result = provider.read_sheet(grant(OTHER), work, TAB)
        self.assertEqual(result.id, TAB)
        self.assertEqual(result.name, TAB_NAME)
        self.assertEqual(result.rows, tuple(tuple(row) for row in source))
        self.assertEqual(wire.sent[-1][2]["params"]["valueRenderOption"], "FormattedValue")
        wire.done()

    def test_read_fails_on_revision_changed_across_pages_or_wrong_sheet_response(self):
        wire = FakeWire(*inspect_steps(rows=305), range_response("A1:C300", [["SKU"]], revision=21),
                        range_response("A301:C305", [["late"]], revision=22))
        provider = self.provider(wire)
        workbook = provider.inspect(grant(), BOOK)
        with self.assertRaises(FeishuRemoteError) as raised:
            provider.read_sheet(grant(), workbook, TAB)
        self.assertEqual((raised.exception.status, raised.exception.code), (409, "feishu_changed"))
        wire.done()
        wire = FakeWire(*inspect_steps(), range_response("A1:C7", [["SKU"]], token=NOT_BOOK))
        provider = self.provider(wire)
        workbook = provider.inspect(grant(), BOOK)
        with self.assertRaises(FeishuRemoteError):
            provider.read_sheet(grant(), workbook, TAB)
        wire.done()

    def test_provider_does_not_write_with_read_grant_or_collaborator_edit_grant(self):
        wire = FakeWire()
        with self.assertRaises(FeishuRemoteError) as raised:
            self.provider(wire).compare_write(grant(), BOOK, TAB, cell="B2", expected="before", value="after")
        self.assertEqual(raised.exception.code, "feishu_scope")
        wire.done()
        wire = FakeWire(*inspect_steps())
        with self.assertRaises(FeishuRemoteError) as raised:
            self.provider(wire).compare_write(grant(OTHER, write=True), BOOK, TAB, cell="B2",
                                              expected="before", value="after")
        self.assertEqual(raised.exception.code, "feishu_owner_required")
        self.assertTrue(all(m != "PUT" for m, _, _ in wire.sent))
        wire.done()

    def test_owner_write_compares_exact_row_value_and_header_then_verifies_one_cell(self):
        wire = FakeWire(
            *inspect_steps(), view_permission(),
            range_response("B2:B2", [["before"]]), range_response("A2:A2", [["fixture-container"]]),
            range_response("B1:B1", [["Latest ETA"]]), range_response("B2:B2", [["before"]]),
            FakeWire.expected("PUT", f"/{BOOK}/values", envelope({
                "updatedRange": f"{TAB}!B2:B2", "updatedCells": 1, "spreadsheetToken": BOOK,
            })),
            range_response("B2:B2", [["after"]], revision=22),
        )
        receipt = self.provider(wire).compare_write(
            grant(write=True), BOOK, TAB, cell="B2", expected="before", value="after",
            identity_cell="A2", expected_identity="fixture-container", header_cell="B1",
            expected_header="Latest ETA")
        self.assertEqual((receipt.cell, receipt.previous, receipt.value, receipt.revision), ("B2", "before", "after", 22))
        self.assertEqual(wire.sent[3][2]["params"]["action"], "edit")
        self.assertEqual(wire.sent[-2][2]["json"], {"valueRange": {"range": f"{TAB}!B2:B2", "values": [["after"]]}})
        self.assertEqual(wire.sent[-1][2]["params"]["valueRenderOption"], "UnformattedValue")
        wire.done()

    def test_value_or_row_changed_after_preview_no_put_and_formula_overwrite_blocked(self):
        for label, steps, kwargs in (
            ("changed", [range_response("B2:B2", [["another"]])], {}),
            ("formula", [range_response("B2:B2", [["before"]]), range_response("B2:B2", [["=A4"]])], {}),
            ("row changed", [range_response("B2:B2", [["before"]]), range_response("A2:A2", [["new-container"]])],
             {"identity_cell": "A2", "expected_identity": "stale-container"}),
        ):
            with self.subTest(label=label):
                wire = FakeWire(*inspect_steps(), view_permission(), *steps)
                with self.assertRaises(FeishuRemoteError) as raised:
                    self.provider(wire).compare_write(grant(write=True), BOOK, TAB, cell="B2",
                                                      expected="before", value="after", **kwargs)
                self.assertEqual(raised.exception.code, "feishu_changed")
                self.assertTrue(all(m != "PUT" for m, *_ in wire.sent))
                wire.done()

    def test_unverified_write_does_not_retry_and_does_not_report_success(self):
        wire = FakeWire(
            *inspect_steps(), view_permission(), range_response("B2:B2", [["before"]]),
            range_response("B2:B2", [["before"]]),
            FakeWire.expected("PUT", f"/{BOOK}/values", {"code": 10, "msg": "temporary"}, 503),
        )
        with self.assertRaises(FeishuRemoteError) as raised:
            self.provider(wire).compare_write(grant(write=True), BOOK, TAB, cell="B2", expected="before", value="after")
        self.assertEqual(raised.exception.code, "feishu_write_unverified")
        self.assertEqual(sum(method == "PUT" for method, *_ in wire.sent), 1)
        wire.done()

    def test_revoked_after_a_successful_put_is_reported_as_unverified(self):
        wire = FakeWire(
            *inspect_steps(), view_permission(),
            range_response("B2:B2", [["before"]]), range_response("B2:B2", [["before"]]),
            FakeWire.expected("PUT", f"/{BOOK}/values", envelope({
                "updatedRange": f"{TAB}!B2:B2", "updatedCells": 1, "spreadsheetToken": BOOK,
            })),
            FakeWire.expected("GET", f"/values/{TAB}!B2:B2", {"code": 1063002}, 403),
        )
        with self.assertRaises(FeishuRemoteError) as raised:
            self.provider(wire).compare_write(grant(write=True), BOOK, TAB, cell="B2",
                                              expected="before", value="after")
        self.assertEqual(raised.exception.code, "feishu_write_unverified")
        self.assertEqual(sum(method == "PUT" for method, *_ in wire.sent), 1)
        wire.done()
