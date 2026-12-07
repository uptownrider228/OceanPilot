"""Delegated Feishu Sheets access. No CLI credentials, generic fetch, or implicit document."""

from __future__ import annotations

from base64 import urlsafe_b64encode
from dataclasses import dataclass, field
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
import secrets
from time import monotonic, time
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from dotenv import dotenv_values
import requests

from source_files import SheetData


AUTHORIZE_URL = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
OAUTH_TOKEN_URL = "https://accounts.feishu.cn/oauth/v3/token"
API_ORIGIN = "https://open.feishu.cn"
CALLBACK_PATH = "/api/data-sources/feishu/callback"
DEFAULT_REDIRECT = "http://127.0.0.1:5173" + CALLBACK_PATH
READ_SCOPES = ("sheets:spreadsheet:readonly", "drive:drive.metadata:readonly", "docs:permission.member:auth")
WRITE_SCOPE = "sheets:spreadsheet"
PICKER_SCOPE = "space:document:retrieve"
OFFLINE_SCOPE = "offline_access"
_MAX_ROWS, _MAX_COLUMNS, _MAX_CELLS = 10_000, 100, 180_000
_MAX_TABS, _MAX_RESPONSE = 150, 5 * 1024 * 1024
_RESOURCE = re.compile(r"[A-Za-z0-9_-]{2,128}\Z")
_BOOK_LINK = re.compile(r"/sheets/([A-Za-z0-9_-]{6,128})/?\Z")
_STATE = re.compile(r"[A-Za-z0-9_-]{32,128}\Z")
_VERIFIER = re.compile(r"[A-Za-z0-9_.~-]{43,128}\Z")
_A1 = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,5})\Z")
_OAUTH_CODE = re.compile(r"[A-Za-z0-9_-]{1,4096}\Z")
_APP_ID = re.compile(r"cli_[A-Za-z0-9]{3,128}\Z")
_EXPIRED_CODES = {20005, 99991661, 99991663, 99991664, 99991668, 99991671}
_FORBIDDEN_CODES = {20009, 20010, 20027, 20068, 1063002, 1063004, 1310213, 99991672, 99991679}
_NOT_FOUND_CODES = {1063005, 1310214, 1310249}


class FeishuRemoteError(Exception):
    """Only static, browser-safe error descriptions are exposed."""

    def __init__(self, status, message, code="feishu_error"):
        self.status, self.message, self.code = status, message, code
        super().__init__(message)


@dataclass(frozen=True)
class FeishuGrant:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    expires_at: float
    refresh_expires_at: float | None
    scopes: frozenset[str]
    open_id: str = field(repr=False)


@dataclass(frozen=True)
class FeishuTab:
    id: str
    name: str
    rows: int
    columns: int


@dataclass(frozen=True)
class FeishuWorkbook:
    token: str = field(repr=False)
    title: str
    role: str
    tabs: tuple[FeishuTab, ...]


@dataclass(frozen=True)
class FeishuBookChoice:
    token: str = field(repr=False)
    title: str


@dataclass(frozen=True)
class FeishuWriteReceipt:
    cell: str
    previous: str | int | float | bool | None
    value: str | int | float | bool
    revision: int | None


def _err(status, message, code):
    return FeishuRemoteError(status, message, code)


def _invalid():
    return _err(502, "Feishu returned an unexpected response. No response details were disclosed.", "feishu_protocol")


def _reauth():
    return _err(401, "Reconnect your Feishu account to continue.", "feishu_reauth")


def _required_scope():
    return _err(403, "Feishu did not grant the requested permissions.", "feishu_scope")


def make_pkce():
    return secrets.token_urlsafe(48)


def parse_sheet_url(url):
    """Read a token from a direct Sheets URL only; never fetch that URL."""
    if not isinstance(url, str) or len(url) > 1500 or any(ch in url for ch in ("\r", "\n", "\t", "\\")):
        raise _err(422, "Paste a direct Feishu Sheets link.", "feishu_link")
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
        port = parts.port
        query = parse_qs(parts.query, max_num_fields=40)
    except ValueError:
        raise _err(422, "Paste a valid Feishu Sheets link.", "feishu_link") from None
    match = _BOOK_LINK.fullmatch(parts.path)
    if (parts.scheme != "https" or port not in (None, 443) or not host or
            (host != "feishu.cn" and not host.endswith(".feishu.cn")) or
            parts.username is not None or parts.password is not None or not match):
        raise _err(422, "Use a direct Feishu /sheets/ link, not Docs, Wiki, or Base.", "feishu_link")
    sheet = query.get("sheet", [])
    sheet_id = sheet[0] if len(sheet) == 1 and _RESOURCE.fullmatch(sheet[0]) else None
    return match[1], sheet_id


def _redirect_valid(url):
    try:
        parts = urlsplit(url)
        return (parts.scheme in ("http", "https") and parts.hostname in {"127.0.0.1", "localhost", "::1"}
                and (parts.port is None or 0 < parts.port <= 65535)
                and parts.path == CALLBACK_PATH and not parts.fragment and not parts.query
                and parts.username is None and parts.password is None)
    except (TypeError, ValueError):
        return False


def _id(value):
    if not isinstance(value, str) or not _RESOURCE.fullmatch(value):
        raise _err(422, "Invalid Feishu workbook or worksheet identifier.", "feishu_resource")
    return value


def _secret_token(value):
    return isinstance(value, str) and 1 <= len(value) <= 8192 and value.isascii() and not any(
        not (33 <= ord(ch) <= 126) for ch in value
    )


def _a1(cell):
    match = _A1.fullmatch(cell) if isinstance(cell, str) else None
    if not match:
        raise _err(422, "Invalid worksheet cell.", "feishu_cell")
    column = 0
    for ch in match[1]:
        column = column * 26 + ord(ch) - 64
    row = int(match[2])
    if column > _MAX_COLUMNS or row > _MAX_ROWS:
        raise _err(422, "The worksheet cell is outside the import limits.", "feishu_cell")
    return row, column


def _column(n):
    result = ""
    while n:
        n, i = divmod(n - 1, 26)
        result = chr(65 + i) + result
    return result


def _scalar(value):
    return value is None or type(value) in (str, bool, int) or type(value) is float and isfinite(value)


def _plain(value):
    """Discard links, mentions and structured objects; never interpret rich cell instructions."""
    if _scalar(value):
        return value
    if isinstance(value, list) and 0 < len(value) <= 100 and all(
        isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        for part in value
    ):
        return "".join(part["text"] for part in value)
    return None


def _same(value, expected):
    if value in (None, "") and expected in (None, ""):
        return True
    return type(value) is type(expected) and value == expected


def _safe_replacement(value):
    if value is None or not _scalar(value):
        return False
    if isinstance(value, str):
        return (0 < len(value) <= 1000 and not any(ord(ch) < 32 for ch in value)
                and not value.lstrip().startswith(("=", "+", "-", "@")))
    return type(value) in (int, float, bool)


def _title(value):
    if not isinstance(value, str) or not value.strip():
        raise _invalid()
    return value.strip()[:200]


class FeishuProvider:
    """Fixed-host OpenAPI client. Grant and caller-supplied local OAuth state are server-only."""

    def __init__(self, app_id="", app_secret="", redirect_uri=DEFAULT_REDIRECT, *,
                 offline=False, picker=False, request=None, now=time):
        self._app_id = app_id
        self._app_secret = app_secret
        self.redirect_uri = redirect_uri
        self.offline = bool(offline)
        self.picker = bool(picker)
        self._request = request
        self._now = now

    @property
    def configured(self):
        return bool(isinstance(self._app_id, str) and _APP_ID.fullmatch(self._app_id)
                    and _secret_token(self._app_secret) and _redirect_valid(self.redirect_uri))

    @classmethod
    def from_env(cls, path=None):
        base = dotenv_values(path or Path(__file__).with_name(".env"), interpolate=False)
        settings = {**base, **os.environ}

        def get(name, default=""):
            return (settings.get(name) or default).strip()

        return cls(get("FEISHU_OAUTH_APP_ID"), get("FEISHU_OAUTH_APP_SECRET"),
                   get("FEISHU_OAUTH_REDIRECT_URI", DEFAULT_REDIRECT),
                   offline=get("FEISHU_OAUTH_OFFLINE_ACCESS") == "1", picker=get("FEISHU_OAUTH_ENABLE_PICKER") == "1")

    def _configured(self):
        if not self.configured:
            raise _err(503, "Feishu OAuth is not configured. Add an app ID, app secret and the local callback URL.",
                       "feishu_not_configured")

    def _requested(self, write):
        if write:
            # Extra grant is scoped per decision and never refreshable or kept as the read grant.
            return (*READ_SCOPES, WRITE_SCOPE)
        return (*READ_SCOPES, *((PICKER_SCOPE,) if self.picker else ()),
                *((OFFLINE_SCOPE,) if self.offline else ()))

    def authorization_url(self, state, verifier, *, write=False):
        self._configured()
        if (not isinstance(state, str) or not _STATE.fullmatch(state)
                or not isinstance(verifier, str) or not _VERIFIER.fullmatch(verifier)):
            raise _err(422, "Invalid Feishu authorization state.", "feishu_oauth_state")
        challenge = urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
        return AUTHORIZE_URL + "?" + urlencode({
            "client_id": self._app_id, "response_type": "code", "redirect_uri": self.redirect_uri,
            "scope": " ".join(self._requested(write)), "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256", "prompt": "consent",
        })

    def _read_http(self, method, url, *, params=None, token=None, form=None, body=None):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        options = {
            "params": params, "headers": headers, "data": form, "json": body,
            "timeout": (4, 8), "stream": True, "allow_redirects": False,
        }

        def read(request):
            with request(method, url, **options) as response:
                data = bytearray()
                started = monotonic()
                for chunk in response.iter_content(chunk_size=65_536):
                    if monotonic() - started > 12:
                        raise _err(504, "Feishu did not respond in time.", "feishu_timeout")
                    data.extend(chunk)
                    if len(data) > _MAX_RESPONSE:
                        raise _err(422, "Feishu returned more data than this local workspace accepts.",
                                   "feishu_response_limit")
                try:
                    payload = json.loads(data)
                except (ValueError, RecursionError):
                    payload = None
                code = payload.get("code") if isinstance(payload, dict) else None
                status = response.status_code
                if status == 401 or type(code) is int and code in _EXPIRED_CODES:
                    raise _reauth()
                if status == 403 or type(code) is int and code in _FORBIDDEN_CODES:
                    raise _err(403, "Your Feishu account cannot access this resource or permission.",
                               "feishu_forbidden")
                if status == 404 or type(code) is int and code in _NOT_FOUND_CODES:
                    # Do not distinguish private from nonexistent by exposing provider diagnostics.
                    raise _err(403, "This Feishu Sheet is unavailable to the authorized account.", "feishu_forbidden")
                if status == 429 or code == 1063006:
                    raise _err(429, "Feishu is rate limiting requests. Please try again later.", "feishu_rate_limit")
                if not 200 <= status < 300 or not isinstance(payload, dict) or code != 0 or type(code) is not int:
                    if form is not None and status < 500:
                        raise _err(401, "Feishu did not complete authorization. Start with a new sign-in.",
                                   "feishu_oauth_exchange")
                    raise _invalid()
                return payload

        try:
            if self._request is not None:
                return read(self._request)
            with requests.Session() as conn:
                # No ambient per-process account, proxy, or credential configuration.
                conn.trust_env = False
                return read(conn.request)
        except requests.Timeout:
            raise _err(504, "Feishu did not respond in time.", "feishu_timeout") from None
        except requests.RequestException:
            raise _err(502, "The Feishu service could not be reached.", "feishu_network") from None

    def _grant(self, data, required, *, write):
        scopes_value = data.get("scope")
        scopes = frozenset(scopes_value.split()) if isinstance(scopes_value, str) else frozenset()
        if not set(required).issubset(scopes) or (not write and WRITE_SCOPE in scopes):
            raise _required_scope()
        access = data.get("access_token")
        expires = data.get("expires_in")
        if (not _secret_token(access) or type(expires) is not int or not 1 <= expires <= 86400
                or str(data.get("token_type", "")).casefold() != "bearer"):
            raise _invalid()
        refresh = data.get("refresh_token") if OFFLINE_SCOPE in required and not write else None
        refresh_expires = data.get("refresh_token_expires_in")
        if OFFLINE_SCOPE in required and (not _secret_token(refresh) or type(refresh_expires) is not int
                                           or not 1 <= refresh_expires <= 366 * 86400):
            raise _invalid()
        issued = self._now()
        payload = self._read_http("GET", API_ORIGIN + "/open-apis/authen/v1/user_info", token=access)
        info = payload.get("data")
        identity = info.get("open_id") if isinstance(info, dict) else None
        if not isinstance(identity, str) or not re.fullmatch(r"ou[-_][A-Za-z0-9_-]{3,125}", identity):
            raise _invalid()
        return FeishuGrant(access, refresh, issued + expires, issued + refresh_expires if refresh else None,
                           scopes, identity)

    def exchange(self, code, verifier, *, write=False):
        self._configured()
        if (not isinstance(code, str) or not _OAUTH_CODE.fullmatch(code)
                or not isinstance(verifier, str) or not _VERIFIER.fullmatch(verifier)):
            raise _err(422, "Invalid Feishu authorization callback.", "feishu_oauth_code")
        required = self._requested(write)
        payload = self._read_http("POST", OAUTH_TOKEN_URL, form={
            "grant_type": "authorization_code", "client_id": self._app_id, "client_secret": self._app_secret,
            "code": code, "redirect_uri": self.redirect_uri, "code_verifier": verifier, "scope": " ".join(required),
        })
        return self._grant(payload, required, write=write)

    def refresh(self, grant):
        self._configured()
        required = self._requested(False)
        if (not self.offline or WRITE_SCOPE in grant.scopes or not grant.refresh_token or
                not grant.refresh_expires_at or self._now() >= grant.refresh_expires_at):
            raise _reauth()
        payload = self._read_http("POST", OAUTH_TOKEN_URL, form={
            "grant_type": "refresh_token", "client_id": self._app_id, "client_secret": self._app_secret,
            "refresh_token": grant.refresh_token, "scope": " ".join(required),
        })
        refreshed = self._grant(payload, required, write=False)
        if refreshed.open_id != grant.open_id or refreshed.refresh_token == grant.refresh_token:
            raise _reauth()
        return refreshed

    def _api(self, grant, method, path, *, params=None, body=None):
        if self._now() >= grant.expires_at or not _secret_token(grant.access_token):
            raise _reauth()
        if not set(READ_SCOPES).issubset(grant.scopes):
            raise _required_scope()
        result = self._read_http(method, API_ORIGIN + "/open-apis/" + path, params=params,
                                 token=grant.access_token, body=body)
        payload = result.get("data")
        if not isinstance(payload, dict):
            raise _invalid()
        return payload

    def _check_acl(self, grant, book_token, action):
        payload = self._api(grant, "GET", f"drive/v1/permissions/{book_token}/members/auth",
                            params={"type": "sheet", "action": action})
        if payload.get("auth_result") is not True:
            raise _err(403, "You do not have the required permission for this Feishu Sheet.", "feishu_forbidden")

    def list_workbooks(self, grant):
        """Optional minimal-scope root-folder picker. Pasted links cover deeper/shared documents."""
        if not self.picker or PICKER_SCOPE not in grant.scopes:
            raise _required_scope()
        data = self._api(grant, "GET", "drive/v1/files",
                         params={"page_size": 100, "user_id_type": "open_id"})
        files = data.get("files")
        if not isinstance(files, list):
            raise _invalid()
        choices = []
        for item in files:
            if len(choices) == 100:
                break
            if (isinstance(item, dict) and item.get("type") == "sheet" and
                    isinstance(item.get("token"), str) and _RESOURCE.fullmatch(item["token"])
                    and isinstance(item.get("name"), str) and item["name"].strip()):
                choices.append(FeishuBookChoice(item["token"], _title(item["name"])))
        return tuple(choices)

    def inspect(self, grant, book_token):
        """Verified current account ACL + Drive owner Open ID + only visible ordinary worksheets."""
        token = _id(book_token)
        self._check_acl(grant, token, "view")
        meta = self._api(grant, "POST", "drive/v1/metas/batch_query", params={"user_id_type": "open_id"},
                         body={"request_docs": [{"doc_token": token, "doc_type": "sheet"}], "with_url": False})
        docs = meta.get("metas")
        if not isinstance(docs, list) or len(docs) != 1 or meta.get("failed_list"):
            raise _err(403, "Feishu did not return access and ownership metadata for this Sheet.", "feishu_forbidden")
        doc = docs[0]
        if (not isinstance(doc, dict) or doc.get("doc_type") != "sheet" or doc.get("doc_token") != token
                or not isinstance(doc.get("owner_id"), str) or not doc["owner_id"].strip()):
            raise _invalid()
        title = _title(doc.get("title"))
        role = "owner" if doc["owner_id"] == grant.open_id else "collaborator"
        data = self._api(grant, "GET", f"sheets/v3/spreadsheets/{token}/sheets/query")
        candidates = data.get("sheets")
        if not isinstance(candidates, list) or len(candidates) > _MAX_TABS:
            raise _err(422, "This workbook exceeds the local worksheet-count limit.", "feishu_sheet_limit")
        tabs = []
        for item in candidates:
            if not isinstance(item, dict):
                raise _invalid()
            if item.get("resource_type") != "sheet" or item.get("hidden") is not False:
                continue
            bounds = item.get("grid_properties")
            if not isinstance(bounds, dict):
                raise _invalid()
            rows, columns = bounds.get("row_count"), bounds.get("column_count")
            if type(rows) is not int or type(columns) is not int or rows < 1 or columns < 1:
                raise _invalid()
            tabs.append(FeishuTab(_id(item.get("sheet_id")), _title(item.get("title")), rows, columns))
        if not tabs or len({t.id for t in tabs}) != len(tabs):
            raise _err(422, "No accessible ordinary worksheets were found.", "feishu_no_worksheets")
        return FeishuWorkbook(token, title, role, tuple(tabs))

    @staticmethod
    def _tab(workbook, sheet_id):
        wanted = _id(sheet_id)
        tab = next((row for row in workbook.tabs if row.id == wanted), None)
        if tab is None:
            raise _err(403, "Select an accessible worksheet in this Feishu workbook.", "feishu_tab_access")
        return tab

    def _range(self, grant, token, tab_id, first, last, *, mode="FormattedValue"):
        start_row, start_col = _a1(first)
        last_row, last_col = _a1(last)
        if start_row > last_row or start_col > last_col:
            raise _invalid()
        val_range = quote(f"{tab_id}!{first}:{last}", safe="")
        data = self._api(grant, "GET", f"sheets/v2/spreadsheets/{token}/values/{val_range}",
                         params={"valueRenderOption": mode, "dateTimeRenderOption": "FormattedString",
                                 "user_id_type": "open_id"})
        if data.get("spreadsheetToken") not in (None, token):
            raise _invalid()
        values = data.get("valueRange")
        if not isinstance(values, dict) or values.get("majorDimension") not in (None, "ROWS"):
            raise _invalid()
        rows = values.get("values")
        echoed = values.get("range")
        if rows is None and not echoed:
            rows = []
        if not isinstance(rows, list) or len(rows) > last_row - start_row + 1:
            raise _invalid()
        if echoed:
            pre, bang, addresses = echoed.partition("!") if isinstance(echoed, str) else ("", "", "")
            cells = addresses.split(":")
            if pre != tab_id or not bang or len(cells) not in (1, 2):
                raise _invalid()
            if cells[0] != first:
                raise _invalid()
            echo_row, echo_col = _a1(cells[-1])
            if not start_row <= echo_row <= last_row or not start_col <= echo_col <= last_col:
                raise _invalid()
        elif rows:
            raise _invalid()
        width = last_col - start_col + 1
        if any(not isinstance(row, list) or len(row) > width for row in rows):
            raise _invalid()
        revision = values.get("revision", data.get("revision"))
        if type(revision) is not int or revision < 0:
            raise _invalid()
        if type(data.get("revision")) is int and data["revision"] != revision:
            raise _err(409, "The Feishu Sheet changed during reading. Refresh and try again.", "feishu_changed")
        return tuple(tuple(row) for row in rows), revision

    def read_sheet(self, grant, workbook, sheet_id):
        tab = self._tab(workbook, sheet_id)
        token = _id(workbook.token)
        if (tab.rows > _MAX_ROWS or tab.columns > _MAX_COLUMNS or tab.rows * tab.columns > _MAX_CELLS):
            raise _err(422, "This worksheet exceeds the local import limits. Choose a smaller worksheet.",
                       "feishu_sheet_limit")
        rows = []
        revision = None
        started = monotonic()
        batch_size = max(1, min(300, 6000 // tab.columns))
        for first in range(1, tab.rows + 1, batch_size):
            if monotonic() - started > 24:
                raise _err(504, "This worksheet took too long to read. Choose a smaller worksheet.", "feishu_timeout")
            last = min(tab.rows, first + batch_size - 1)
            grid, observed_revision = self._range(grant, token, tab.id, f"A{first}", f"{_column(tab.columns)}{last}")
            if revision is not None and observed_revision != revision:
                raise _err(409, "The Feishu Sheet changed during reading. Refresh and try again.", "feishu_changed")
            revision = observed_revision
            rows.extend(tuple(_plain(cell) for cell in row) for row in grid)
            rows.extend(() for _ in range(last - first + 1 - len(grid)))
        while rows and not any(value is not None and value != "" for value in rows[-1]):
            rows.pop()
        return SheetData(tab.id, tab.name, tuple(rows))

    def _read_cell(self, grant, token, tab_id, cell, *, mode="FormattedValue"):
        rows, revision = self._range(grant, token, tab_id, cell, cell, mode=mode)
        return (rows[0][0] if rows and rows[0] else None), revision

    def compare_write(self, grant, book_token, sheet_id, *, cell, expected, value,
                      identity_cell=None, expected_identity=None, header_cell=None, expected_header=None):
        """
        A one-cell write requires Owner + fresh edit ACL + separate write scope.
        Recheck prior value/row/header and verify the result. Feishu's values API
        has no documented atomic conditional write, so an external race still exists.
        """
        if WRITE_SCOPE not in grant.scopes:
            raise _required_scope()
        row, column = _a1(cell)
        if (row < 2 or not _scalar(expected) or not _safe_replacement(value)
                or identity_cell is not None and not _scalar(expected_identity)
                or header_cell is not None and not _scalar(expected_header)):
            raise _err(422, "The proposed Feishu cell change is not supported.", "feishu_cell")
        workbook = self.inspect(grant, book_token)
        tab = self._tab(workbook, sheet_id)
        if workbook.role != "owner":
            raise _err(403, "Only the verified Owner may approve an OceanPilot write.", "feishu_owner_required")
        self._check_acl(grant, workbook.token, "edit")
        if row > tab.rows or column > tab.columns:
            raise _err(409, "The target worksheet changed. Create a new proposal.", "feishu_changed")
        token = workbook.token

        def changed():
            return _err(409, "The Feishu target changed after preview. Create a new proposal.", "feishu_changed")

        checks = [(cell, expected), *(([(identity_cell, expected_identity)]) if identity_cell else ()),
                  *(([(header_cell, expected_header)]) if header_cell else ())]
        if identity_cell is not None and (_a1(identity_cell)[0] != row or identity_cell == cell):
            raise _err(422, "The record identity does not match the proposed row.", "feishu_cell")
        if header_cell is not None and _a1(header_cell) != (1, column):
            raise _err(422, "The header does not match the proposed column.", "feishu_cell")
        revision = None
        for address, anticipated in checks:
            current, current_revision = self._read_cell(grant, token, tab.id, address)
            if not _same(current, anticipated) or revision is not None and revision != current_revision:
                raise changed()
            revision = current_revision
        raw, latest_revision = self._read_cell(grant, token, tab.id, cell, mode="Formula")
        if latest_revision != revision or not _scalar(raw) or isinstance(raw, str) and raw.startswith("="):
            raise changed()
        def unverified():
            # Do not retry: a network loss after dispatch or an unverifiable response can
            # still mean the write happened. Surface uncertainty instead of writing twice.
            return _err(502, "Feishu did not verify the write. Check the worksheet before retrying.",
                        "feishu_write_unverified")

        try:
            receipt = self._api(grant, "PUT", f"sheets/v2/spreadsheets/{token}/values",
                                body={"valueRange": {"range": f"{tab.id}!{cell}:{cell}", "values": [[value]]}})
        except FeishuRemoteError as error:
            if error.status in (401, 403):
                raise
            raise unverified() from None
        try:
            if (type(receipt.get("updatedCells")) is not int or receipt["updatedCells"] != 1
                    or receipt.get("spreadsheetToken") not in (None, token)
                    or receipt.get("updatedRange") not in (f"{tab.id}!{cell}", f"{tab.id}!{cell}:{cell}")):
                raise _invalid()
            observed, applied_revision = self._read_cell(grant, token, tab.id, cell,
                                                         mode="UnformattedValue")
            if not _same(observed, value):
                raise _invalid()
        except FeishuRemoteError:
            # A lost grant during readback does not undo a PUT that was already acknowledged.
            raise unverified() from None
        return FeishuWriteReceipt(cell, expected, value, applied_revision)
