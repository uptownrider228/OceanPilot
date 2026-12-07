"""Local per-browser source catalog; credentials are memory-only, uploads are private files."""

from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from tempfile import NamedTemporaryFile
from threading import RLock
from time import time

from feature_flags import feishu_integration_enabled
from source_business import BusinessSnapshot, SourceRows, container_number
from internal_logistics import LedgerUnavailable, lookup_key
from safecube_client import SANDBOX_NUMBERS
from source_files import (MAX_UPLOAD_BYTES as UPLOAD_LIMIT, SourceFileError, edit_records, export_records,
                          describe_sheet, discover_sheet, mapping_signature, normalize_sheet, parse_upload,
                          populated_fields, preview_sheet, sheet_headers, statistics)
from source_feishu import FeishuProvider, FeishuRemoteError, parse_sheet_url

PURPOSES = ("ledger", "tracker")
PROFILE_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
MAX_DRAFTS = 4
MAX_PROPOSALS = 8
MAX_VERSIONS = 50
MAX_ACTIVE_SHEETS = 32
MAX_BATCH_SHEETS = 24
PHASE_DIR = Path(__file__).resolve().parent / ".phase07b"
SOURCE_LABELS = {"feishu": "Feishu Sheets", "xlsx": "XLSX upload", "csv": "CSV upload", "demo": "Sandbox demo dataset"}
_CONTAINER = re.compile(r"[A-Z0-9]{8,15}")
_VERSION_FILE = re.compile(r"[A-Za-z0-9_-]{22}")


class SourceProblem(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _identifier():
    return token_urlsafe(16)


def _atomic(path, data):
    with NamedTemporaryFile(dir=path.parent, prefix=".saving-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _json_save(path, value):
    _atomic(path, json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())


def _read(path, default):
    return json.loads(path.read_text("utf-8")) if path.exists() else default


def _file_error(error):
    return SourceProblem(422, getattr(error, "code", "invalid_spreadsheet"), str(error))


def _remote_error(error):
    # Do not forward a raw upstream response, token, account identifier or upstream request body.
    if error.code == "feishu_write_unverified":
        return SourceProblem(502, "feishu_write_unverified",
                             "Feishu may have applied the update, but verification failed. Check the original worksheet before trying again.")
    allowed = {
        400: ("invalid_feishu_resource", "The Feishu workbook, tab, or consent response is invalid."),
        401: ("feishu_reconnect_required", "Reconnect your Feishu account before accessing this source."),
        403: ("feishu_access_denied", "Your authorized Feishu identity does not have the required document permission."),
        404: ("feishu_resource_not_found", "Feishu did not return this document or sheet for your account."),
        409: ("feishu_target_changed", "The target changed. Review a new proposal before trying again."),
        429: ("feishu_rate_limit", "Feishu rate limited this operation. Try again later."),
        503: ("feishu_unavailable", "Feishu is unavailable. Check the app setup and retry."),
        504: ("feishu_timeout", "The Feishu request timed out."),
    }
    status = error.status if error.status in allowed else 502
    code, detail = allowed.get(status, ("feishu_failed", "Feishu did not complete the requested operation."))
    return SourceProblem(status, code, detail)


@dataclass
class Source:
    id: str
    purpose: str
    kind: str
    name: str
    sheet_name: str
    status: str
    connected_at: str
    last_sync_at: str | None
    stats: dict
    mapping: dict
    revision: int = 1
    owner_role: str | None = None
    workbook_token: str | None = None
    sheet_id: str | None = None
    identity_fingerprint: str | None = None
    header_row: int = 1
    headers: list[str] | None = None
    issues: list[dict] | None = None
    structure: str | None = None
    workbook_id: str | None = None
    file_fingerprint: str | None = None

    def field_metadata(self):
        available = set(self.stats.get("available_fields", ()))
        headers = self.headers or []
        canonical = {"quantity_unit": "unit", "store": "store_name", "vessel": "vessel_name",
                     "pol": "port_of_loading", "pod": "port_of_discharge", "ledger_container_number": "container_number",
                     "ledger_original_eta": "eta_original", "original_eta": "eta_original",
                     "ledger_latest_eta": "eta_latest", "latest_eta": "eta_latest"}
        return [{"key": key, "canonical_key": canonical.get(key, key), "column": index,
                 "original_header": headers[index] if index < len(headers) else "",
                 "status": "available" if key in available else "empty"}
                for key, index in sorted(self.mapping.items(), key=lambda item: item[1])]

    def custom_labels(self):
        return {f["key"]: f["original_header"] or f"Column {f['column'] + 1}" for f in self.field_metadata()
                if f["key"].startswith("custom_")}

    def view(self):
        return {"id": self.id, "purpose": self.purpose, "kind": self.kind,
                "name": self.name, "sheet_name": self.sheet_name, "status": self.status,
                "connected_at": self.connected_at, "last_sync_at": self.last_sync_at,
                "stats": self.stats, "mapping": self.mapping, "header_row": self.header_row, "revision": self.revision,
                "owner_role": self.owner_role, "fields": self.field_metadata(), "issues": self.issues or [],
                "workbook_id": self.workbook_id,
                "access": ("read_only" if self.kind in ("feishu", "demo") else "read_write")}


@dataclass
class Draft:
    id: str
    name: str
    kind: str
    created: float
    sheets: tuple
    raw: bytes | None = None
    remote: object | None = None
    fingerprint: str | None = None
    file_fingerprint: str | None = None

    def view(self):
        views = [{"id": sheet.id, "name": sheet.name, **(discover_sheet(sheet) if self.raw is not None else {})}
                 for sheet in self.sheets]
        recommended = [entry["id"] for entry in views if entry.get("business_suitable")]
        return {"draft_id": self.id, "name": self.name, "kind": self.kind,
                "suggested_sheet_id": recommended[0] if len(recommended) == 1 else None, "sheets": views}


@dataclass
class Proposal:
    id: str
    source_id: str
    generation: int
    revision: int
    expiry: float
    doc: str
    sheet: str
    number: str
    field: str
    old: object
    new: object
    cell: str
    identity_cell: str
    identity_value: object
    header_value: object
    fingerprint: str
    at: str
    write_grant: object | None = None
    status: str = "pending"

    def view(self, write_available=False):
        return {"id": self.id, "document_name": self.doc, "sheet_name": self.sheet, "role": "owner",
                "access": "read_only", "container_number": self.number, "field": self.field,
                "old_value": self.old, "new_value": self.new, "cell": self.cell,
                "data_source": "User-specified value (not Sandbox)",
                "data_updated_at": self.at, "requires_write_authorization": not write_available,
                "expires_at": datetime.fromtimestamp(self.expiry, timezone.utc).isoformat()}


def _demo_rows(purpose):
    if purpose == "tracker":
        return [{"container_number": "ZZZZ0000000", "store": "演示门店", "source_row": 2},
                {"container_number": "ZZZZ100000", "store": "演示门店", "source_row": 3}]
    return [{"contract_number": "DEMO-001", "sku": "0001", "product_name": "演示商品",
             "quantity": 2, "quantity_unit": "CTN", "store": "演示门店",
             "ledger_container_number": "ZZZZ0000000", "source_row": 2}]


class SourceProfile:
    def __init__(self, path, provider, *, feishu_enabled=None):
        self.path, self.provider = path, provider
        self.feishu_enabled = feishu_integration_enabled() if feishu_enabled is None else feishu_enabled
        self.path.mkdir(mode=0o700, exist_ok=True)
        if self.path.is_symlink():
            raise RuntimeError("Invalid profile storage")
        self._lock = RLock()
        metadata = _read(path / "profile.json", {})
        # Persisted 0.7 profiles used purpose as the manifest key. Values carry
        # their own immutable ID, so upgrade in memory without rewriting old data.
        sources = [Source(**value) for value in metadata.get("sources", {}).values()]
        self._sources = {source.id: source for source in sources}
        self.demo_enabled = bool(metadata.get("demo"))
        self._demo_at = metadata.get("demo_at")
        self._feishu_identity = metadata.get("feishu_identity")
        self.generation = int(metadata.get("generation", 0))
        self._drafts, self._oauth, self._proposals = {}, {}, {}
        self._grant = None
        targets = metadata.get("monitoring_targets", {})
        self._monitoring = {mode: list(dict.fromkeys(n for n in targets.get(mode, []) if container_number(n) == n))
                            for mode in ("uploaded", "demo")}
        self._business_cache = None
        for source in self._sources.values():
            if source.kind == "feishu":
                source.status = "reconnect_required"

    def _save(self):
        _json_save(self.path / "profile.json", {
            "sources": {key: asdict(source) for key, source in self._sources.items()},
            "demo": self.demo_enabled, "demo_at": self._demo_at, "generation": self.generation,
            "feishu_identity": self._feishu_identity,
            "monitoring_targets": self._monitoring,
        })

    def _version_path(self, source, revision=None):
        return self.path / (source.id + f".v{source.revision if revision is None else revision}.json")

    def _original_path(self, source):
        if source.workbook_id is not None:
            return self.path / ("workbook-" + source.workbook_id + ".original")
        return self.path / (source.id + ".original")

    def _sources_for(self, purpose):
        return tuple(source for source in self._sources.values()
                     if source.purpose == purpose and (source.kind != "feishu" or self.feishu_enabled))

    def _active(self, *, include_online=True):
        if self.demo_enabled:
            return tuple(self._demo_source(purpose) for purpose in PURPOSES)
        return tuple(source for source in self._sources.values()
                     if source.kind != "feishu" or (include_online and self.feishu_enabled))

    def _require_feishu(self):
        if not self.feishu_enabled:
            raise SourceProblem(404, "source_not_found", "This data source is not available.")

    def _validate_source(self, source_id):
        if not _VERSION_FILE.fullmatch(source_id):
            raise SourceProblem(404, "source_not_found", "Data source not found in this browser profile.")
        source = next((item for item in self._sources.values() if item.id == source_id), None)
        if source is None or (source.kind == "feishu" and not self.feishu_enabled):
            raise SourceProblem(404, "source_not_found", "Data source not found in this browser profile.")
        return source

    def _prune(self):
        deadline = time()
        self._drafts = {k: d for k, d in self._drafts.items() if d.created + 900 > deadline}
        self._oauth = {k: d for k, d in self._oauth.items() if d[1] > deadline}
        self._proposals = {k: p for k, p in self._proposals.items() if p.expiry > deadline}

    def _commit_sources(self, additions, remove_ids):
        """Commit a whole import with one manifest swap. Don't mix generations on errors."""
        before = self._sources
        removed = [source for source in before.values() if source.id in remove_ids]
        updated = {source.id: source for source in before.values() if source.id not in remove_ids}
        updated.update((source.id, source) for source in additions)
        if len(updated) > MAX_ACTIVE_SHEETS:
            raise SourceProblem(422, "too_many_active_sheets", "At most 32 worksheets may be active in one workspace.")
        self._sources = updated
        previous_targets = self._monitoring["uploaded"]
        self._monitoring["uploaded"] = []
        self.generation += 1
        try:
            self._save()
        except OSError:
            self.generation -= 1
            self._monitoring["uploaded"] = previous_targets
            self._sources = before
            raise
        self._business_cache = None
        self._proposals.clear()
        for source in removed:
            if source.kind in ("xlsx", "csv"):
                try:
                    self._purge(source)
                except OSError:
                    pass  # The manifest is committed; retired files are not read.

    def _replace(self, source):
        # Keep the previous single-sheet HTTP API replace-by-purpose semantics
        # only while the role is unambiguous. Batch APIs always use explicit IDs.
        previous = [v for v in self._sources.values() if v.purpose == source.purpose]
        if len(previous) > 1:
            raise SourceProblem(409, "source_selection_required",
                                "Select the worksheet(s) to replace explicitly.")
        self._commit_sources([source], {v.id for v in previous})

    def _purge(self, source):
        if source.workbook_id is None or not any(
                value.id != source.id and value.workbook_id == source.workbook_id for value in self._sources.values()):
            self._original_path(source).unlink(missing_ok=True)
        for item in self.path.glob(source.id + ".v*.json"):
            item.unlink(missing_ok=True)

    def _fingerprint(self, grant):
        return sha256((self.path.name + ":" + grant.open_id).encode()).hexdigest()

    def _refresh_grant(self):
        self._require_feishu()
        if not self._grant:
            raise SourceProblem(401, "feishu_reconnect_required", "Connect or reconnect your Feishu account first.")
        if self._grant.expires_at <= time() + 15:
            try:
                self._grant = self.provider.refresh(self._grant)
            except FeishuRemoteError as error:
                self._grant = None
                raise _remote_error(error) from None
        return self._grant

    def describe(self):
        with self._lock:
            self._prune()
            configured = self.feishu_enabled and self.provider.configured
            authorized = self.feishu_enabled and self._grant is not None and (self._grant.expires_at > time() or bool(self._grant.refresh_token))
            sources = []
            for source in self._sources.values():
                if source.kind == "feishu" and not self.feishu_enabled:
                    continue
                view = {**source.view(), "active": not self.demo_enabled}
                if source.kind == "feishu" and (not authorized or
                       self._fingerprint(self._grant) != source.identity_fingerprint or
                       source.status == "reconnect_required"):
                    view.update(status="reconnect_required", owner_role=None)
                sources.append(view)
            if self.demo_enabled:
                sources = [{**self._demo_source(purpose).view(), "active": True} for purpose in PURPOSES] + sources
            snapshot = self._business_locked(None, include_online=False)
            missing = {meta["source_id"] for meta in snapshot.source_metadata if meta["status"] == "unavailable"}
            for view in sources:
                if view["id"] in missing:
                    view["status"] = "unavailable"
            check = snapshot.validation()
            return {"sources": sources, "feishu_enabled": self.feishu_enabled, "generation": self.generation,
                    "feishu": {"enabled": self.feishu_enabled, "configured": configured,
                               "authorized": bool(authorized), "write_enabled": False},
                    "demo_enabled": self.demo_enabled, "validation": check,
                    "monitoring_selection": self._selected_monitoring()}

    def _demo_source(self, purpose):
        return Source("demo-" + purpose, purpose, "demo", "OceanPilot Sandbox Demo", purpose, "connected",
                      self._demo_at or now(), None, statistics(purpose, _demo_rows(purpose)), {})

    def set_demo(self, enabled):
        with self._lock:
            if enabled != self.demo_enabled:
                self.demo_enabled = enabled
                self._demo_at = now()
                self.generation += 1
                self._proposals.clear()
                self._save()
            return self.describe()

    def upload(self, filename, raw):
        if not 0 < len(raw) <= UPLOAD_LIMIT:
            raise SourceProblem(413, "upload_size", "Upload a nonempty file no larger than 8 MiB.")
        try:
            workbook = parse_upload(filename, raw)
        except SourceFileError as error:
            raise _file_error(error) from None
        with self._lock:
            self._prune()
            if len(self._drafts) >= MAX_DRAFTS:
                self._drafts.pop(next(iter(self._drafts)))
            draft = Draft(_identifier(), workbook.name, workbook.kind, time(), workbook.all_sheets, raw=raw,
                          file_fingerprint=sha256(raw).hexdigest())
            self._drafts[draft.id] = draft
            return draft.view()

    def oauth_start(self, write, proposal_id=None):
        with self._lock:
            self._require_feishu()
            self._prune()
            if not self.provider.configured:
                raise SourceProblem(503, "feishu_not_configured", "This deployment still needs a Feishu OAuth app configured by its operator.")
            if write:
                proposal = self._proposal(proposal_id)
                if proposal.status != "pending":
                    raise SourceProblem(409, "proposal_not_pending", "This change is no longer pending.")
                source = self._validate_source(proposal.source_id)
                _, _, workbook = self._remote_sheet(source)
                if workbook.role != "owner":
                    raise SourceProblem(403, "owner_required", "Only a verified document owner may request writing consent.")
            key, verifier = token_urlsafe(32), token_urlsafe(48)
            if len(self._oauth) >= 4:
                self._oauth.pop(next(iter(self._oauth)))
            try:
                url = self.provider.authorization_url(key, verifier, write=write)
            except FeishuRemoteError as error:
                raise _remote_error(error) from None
            self._oauth[key] = (verifier, time() + 300, write, proposal_id)
            return {"url": url}

    def oauth_complete(self, state, code, denied=False):
        with self._lock:
            self._require_feishu()
            self._prune()
            pending = self._oauth.pop(state, None)
            if not pending or denied or not code:
                raise SourceProblem(403, "oauth_denied", "Feishu authorization was not completed.")
            verifier, _, write, proposal_id = pending
            try:
                grant = self.provider.exchange(code, verifier, write=write)
            except FeishuRemoteError as error:
                raise _remote_error(error) from None
            if write:
                proposal = self._proposal(proposal_id)
                if proposal.status != "pending" or not compare_digest(self._fingerprint(grant), proposal.fingerprint):
                    raise SourceProblem(403, "owner_identity_changed", "Use the same Feishu owner account for this approval.")
                proposal.write_grant = grant
            else:
                fingerprint = self._fingerprint(grant)
                if self._feishu_identity is not None and not compare_digest(self._feishu_identity, fingerprint):
                    raise SourceProblem(403, "feishu_profile_identity_mismatch",
                                        "Use a separate browser profile for a different Feishu account.")
                if self._feishu_identity is None:
                    self._feishu_identity = fingerprint
                    self._save()
                self._grant = grant

    def inspect(self, url):
        with self._lock:
            self._require_feishu()
            self._prune()
            grant = self._refresh_grant()
            try:
                token, suggested = parse_sheet_url(url)
                workbook = self.provider.inspect(grant, token)
            except FeishuRemoteError as error:
                raise _remote_error(error) from None
            if len(self._drafts) >= MAX_DRAFTS:
                self._drafts.pop(next(iter(self._drafts)))
            draft = Draft(_identifier(), workbook.title, "feishu", time(), workbook.tabs,
                          remote=workbook, fingerprint=self._fingerprint(grant))
            self._drafts[draft.id] = draft
            return {**draft.view(), "suggested_sheet_id": suggested, "owner_role": workbook.role, "access": "read_only"}

    def _select(self, draft_id, sheet_id):
        self._prune()
        draft = self._drafts.get(draft_id)
        if not draft:
            raise SourceProblem(404, "draft_not_found", "Upload or inspect the workbook again, then select a sheet.")
        if not any(s.id == sheet_id for s in draft.sheets):
            raise SourceProblem(404, "sheet_not_found", "The selected worksheet does not exist in this workbook.")
        if draft.kind != "feishu":
            return draft, next(s for s in draft.sheets if s.id == sheet_id), None
        grant = self._refresh_grant()
        if not compare_digest(self._fingerprint(grant), draft.fingerprint):
            raise SourceProblem(403, "feishu_identity_changed", "Inspect the workbook again using this Feishu account.")
        try:
            workbook = self.provider.inspect(grant, draft.remote.token)
            return draft, self.provider.read_sheet(grant, workbook, sheet_id), workbook
        except FeishuRemoteError as error:
            raise _remote_error(error) from None

    def _mapping_reuse(self, sheet, purpose, mapping, reuse_source_id):
        if reuse_source_id is None:
            return mapping
        if mapping is not None:
            raise SourceProblem(422, "invalid_field_mapping", "Either reuse a mapping or provide an explicit mapping.")
        prior = self._validate_source(reuse_source_id)
        if (prior.kind not in ("xlsx", "csv") or prior.purpose != purpose
                or prior.structure is None or prior.structure != mapping_signature(sheet)):
            raise SourceProblem(422, "mapping_structure_changed",
                                "The worksheet fields or column order changed. Review the new mapping.")
        return prior.mapping

    def preview(self, draft_id, sheet_id, purpose, mapping, reuse_source_id=None):
        with self._lock:
            _, sheet, workbook = self._select(draft_id, sheet_id)
            try:
                selected = self._mapping_reuse(sheet, purpose, mapping, reuse_source_id)
                preview = preview_sheet(sheet, purpose, selected)
            except SourceFileError as error:
                raise _file_error(error) from None
            preview["mapping_reused"] = reuse_source_id is not None
            if workbook is not None:
                preview.update(owner_role=workbook.role, access="read_only")
            return preview

    @staticmethod
    def _source_of(draft, sheet, purpose, normalized):
        return Source(_identifier(), purpose, draft.kind, draft.name, sheet.name, "connected",
                      now(), now(), normalized.stats, normalized.mapping, sheet_id=sheet.id,
                      header_row=describe_sheet(sheet)["header_row"], headers=sheet_headers(sheet), issues=normalized.issues,
                      structure=mapping_signature(sheet), workbook_id=draft.id if draft.raw is not None else None,
                      file_fingerprint=draft.file_fingerprint)

    def _persist_upload(self, draft, prepared, remove_ids):
        if len(self._sources) - len(remove_ids) + len(prepared) > MAX_ACTIVE_SHEETS:
            raise SourceProblem(422, "too_many_active_sheets", "At most 32 worksheets may be active in one workspace.")
        identities = {(s.file_fingerprint, s.sheet_id) for s in self._sources.values() if s.id not in remove_ids}
        if any((source.file_fingerprint, source.sheet_id) in identities for source, _ in prepared):
            raise SourceProblem(409, "sheet_already_connected", "This exact version of the worksheet is already imported.")
        original = self._original_path(prepared[0][0])
        created_original = not original.exists()
        try:
            if created_original:
                _atomic(original, draft.raw)
            for source, records in prepared:
                _json_save(self._version_path(source), records)
            self._commit_sources([source for source, _ in prepared], remove_ids)
        except (OSError, SourceProblem) as error:
            for source, _ in prepared:
                self._version_path(source).unlink(missing_ok=True)
            if created_original:
                original.unlink(missing_ok=True)
            if isinstance(error, SourceProblem):
                raise
            raise SourceProblem(503, "upload_storage_failed",
                                "The local file could not be saved. The previous sources are unchanged.") from None

    def connect_batch(self, draft_id, selections, replace_source_ids=()):
        with self._lock:
            self._prune()
            draft = self._drafts.get(draft_id)
            if draft is None:
                raise SourceProblem(404, "draft_not_found", "Upload the workbook again, then select worksheets.")
            if draft.raw is None:
                raise SourceProblem(422, "local_batch_only", "Batch import accepts only uploaded XLSX or CSV.")
            if not selections or len(selections) > MAX_BATCH_SHEETS:
                raise SourceProblem(422, "invalid_sheet_selection", "Select between one and 24 worksheets.")
            desired = {s["sheet_id"] for s in selections}
            if len(desired) != len(selections) or len(set(replace_source_ids)) != len(replace_source_ids):
                raise SourceProblem(422, "duplicate_sheet_selection", "Select each worksheet to import or replace only once.")
            replaced = {self._validate_source(source_id).id for source_id in replace_source_ids}
            sheets = {sheet.id: sheet for sheet in draft.sheets}
            prepared = []
            for value in selections:
                sheet = sheets.get(value["sheet_id"])
                if sheet is None:
                    raise SourceProblem(404, "sheet_not_found", "The selected worksheet does not exist in this workbook.")
                purpose = value["purpose"]
                try:
                    mapping = self._mapping_reuse(sheet, purpose, value.get("mapping"), value.get("reuse_source_id"))
                    normalized = normalize_sheet(sheet, purpose, mapping)
                except SourceFileError as error:
                    raise _file_error(error) from None
                prepared.append((self._source_of(draft, sheet, purpose, normalized), normalized.records))
            self._persist_upload(draft, prepared, replaced)
            return {"sources": [source.view() for source, _ in prepared], "generation": self.generation}

    def connect(self, draft_id, sheet_id, purpose, mapping):
        if purpose not in PURPOSES:
            raise SourceProblem(422, "invalid_purpose", "Choose a Shipment Ledger or Container Tracker.")
        with self._lock:
            draft, sheet, workbook = self._select(draft_id, sheet_id)
            try:
                normalized = normalize_sheet(sheet, purpose, mapping)
            except SourceFileError as error:
                raise _file_error(error) from None
            source = self._source_of(draft, sheet, purpose, normalized)
            if workbook is None:
                previous = [value for value in self._sources.values() if value.purpose == purpose]
                if len(previous) > 1:
                    raise SourceProblem(409, "source_selection_required",
                                        "Select the worksheet(s) to replace explicitly.")
                self._persist_upload(draft, [(source, normalized.records)], {old.id for old in previous})
                return source.view()
            else:
                if any(item.kind == "feishu" and item.purpose != purpose and
                       (item.workbook_token, item.sheet_id) == (workbook.token, sheet_id)
                       for item in self._sources.values()):
                    raise SourceProblem(409, "sheet_already_connected", "Choose a different tab for the other business purpose.")
                source.owner_role, source.workbook_token, source.sheet_id = workbook.role, workbook.token, sheet_id
                source.identity_fingerprint = draft.fingerprint
            self._replace(source)
            self._drafts.pop(draft_id, None)
            return source.view()

    def _remote_sheet(self, source, grant=None):
        self._require_feishu()
        grant = self._refresh_grant() if grant is None else grant
        if not compare_digest(self._fingerprint(grant), source.identity_fingerprint):
            raise SourceProblem(403, "feishu_identity_changed", "Reconnect with the original Feishu identity or replace this source.")
        try:
            workbook = self.provider.inspect(grant, source.workbook_token)
            sheet = self.provider.read_sheet(grant, workbook, source.sheet_id)
            return grant, sheet, workbook
        except FeishuRemoteError as error:
            raise _remote_error(error) from None

    def _rows(self, source):
        if source.kind == "demo":
            return _demo_rows(source.purpose)
        if source.kind in ("xlsx", "csv"):
            try:
                records = json.loads(self._version_path(source).read_text("utf-8"))
                if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
                    raise ValueError("invalid import version")
            except (OSError, ValueError):
                raise SourceProblem(503, "source_unavailable", "The imported file version could not be read.") from None
            return records
        try:
            _, sheet, workbook = self._remote_sheet(source)
            normalized = normalize_sheet(sheet, source.purpose, source.mapping)
        except SourceFileError as error:
            source.status = "error"
            raise _file_error(error) from None
        except SourceProblem as error:
            source.status = "reconnect_required" if error.status in (401, 403) else "error"
            raise
        source.owner_role, source.last_sync_at, source.status = workbook.role, now(), "connected"
        source.name, source.sheet_name, source.stats = workbook.title, sheet.name, normalized.stats
        self._save()
        return normalized.records

    def read(self, purpose, generation=None):
        with self._lock:
            if generation is not None and generation != self.generation:
                raise LedgerUnavailable("source_changed")
            choices = (self._demo_source(purpose),) if self.demo_enabled else self._sources_for(purpose)
            if not choices:
                raise LedgerUnavailable("source_required")
            if len(choices) > 1:
                raise LedgerUnavailable("source_ambiguous")
            source = choices[0]
            try:
                return self._rows(source), source.kind
            except SourceProblem as error:
                raise LedgerUnavailable("source_access_lost" if error.status in (401, 403, 404) else "source_unavailable") from None

    @staticmethod
    def _source_descriptor(source, rows):
        available = populated_fields(source.purpose, rows) if rows is not None else []
        return {
            "source_id": source.id, "name": source.name, "sheet_name": source.sheet_name,
            "purpose": source.purpose, "kind": source.kind, "revision": source.revision,
            "status": "available" if rows is not None else "unavailable", "header_row": source.header_row,
            "mapping": dict(source.mapping), "headers": list(source.headers or []),
            "mapped_fields": sorted(source.mapping), "available_fields": sorted(available),
            "record_count": len(rows) if rows is not None else None,
        }

    def _business_locked(self, generation, *, include_online=True):
        if generation is not None and generation != self.generation:
            raise LedgerUnavailable("source_changed")
        active = self._active(include_online=include_online)
        cacheable = all(src.kind != "feishu" for src in active)
        signature = (self.generation, tuple((src.id, src.revision) for src in active))
        if cacheable and self._business_cache is not None and self._business_cache[0] == signature:
            return self._business_cache[1]
        values = {purpose: [] for purpose in PURPOSES}
        metadata = []
        for source in active:
            try:
                rows = self._rows(source)
            except SourceProblem:
                rows = None
            metadata.append(self._source_descriptor(source, rows))
            if rows is not None:
                values[source.purpose].append(
                    SourceRows(source.kind, source.name, source.sheet_name, rows, source.id, source.revision,
                               source.purpose, dict(source.mapping), tuple(source.headers or ()), source.header_row))
        snapshot = BusinessSnapshot(ledgers=values["ledger"], trackers=values["tracker"], source_metadata=metadata)
        if cacheable and len(snapshot.sources) == len(active):
            self._business_cache = signature, snapshot
        return snapshot

    def agent_source_metadata(self, generation):
        """Legacy tool compatibility; new engine receives one atomic inventory."""
        with self._lock:
            if generation != self.generation:
                raise LedgerUnavailable("source_changed")
            return [{"purpose": source.purpose, "kind": source.kind, "fields": sorted(source.mapping)}
                    for source in self._active()]

    def query_inventory(self, generation=None):
        with self._lock:
            snapshot = self._business_locked(generation)
            readable = {source.source_id: source for source in snapshot.sources}
            return {
                "generation": self.generation, "snapshot": snapshot,
                "monitor_numbers": tuple(self._selected_monitoring()),
                "sources": [{**source, "rows": readable[source["source_id"]].rows
                             if source["source_id"] in readable else []} for source in snapshot.source_metadata],
            }

    def business_snapshot(self, generation=None):
        with self._lock:
            return self._business_locked(generation)

    def business_views(self):
        try:
            return self.business_snapshot().views()
        except LedgerUnavailable:
            raise SourceProblem(503, "source_unavailable", "The selected data source could not be read.") from None

    def _selected_monitoring(self):
        return list(self._monitoring["demo" if self.demo_enabled else "uploaded"])

    def monitoring_selection(self, generation):
        with self._lock:
            if generation != self.generation:
                raise LedgerUnavailable("source_changed")
            return self._selected_monitoring()

    def select_monitoring(self, generation, numbers):
        with self._lock:
            snapshot = self._business_locked(generation)
            normalized = list(dict.fromkeys(container_number(n) for n in numbers))
            if any(not n or n not in snapshot.inventory or snapshot.inventory[n]["has_conflict"]
                   or snapshot.inventory[n]["multiple_movements"] for n in normalized):
                raise SourceProblem(422, "unknown_monitoring_container",
                                    "Choose monitoring targets without a container conflict or ambiguous voyage.")
            mode = "demo" if self.demo_enabled else "uploaded"
            previous = self._monitoring[mode]
            self._monitoring[mode] = normalized
            try:
                self._save()
            except OSError:
                self._monitoring[mode] = previous
                raise SourceProblem(503, "upload_storage_failed", "The monitoring selection was not saved.") from None
            return normalized

    def refresh(self, source_id):
        with self._lock:
            source = self._validate_source(source_id)
            self._rows(source)
            if source.kind != "feishu":
                source.last_sync_at = now()
                self._save()
            return source.view()

    def disconnect(self, source_id):
        with self._lock:
            source = self._validate_source(source_id)
            self._commit_sources([], {source.id})
            if not any(s.kind == "feishu" for s in self._sources.values()):
                self._grant = None
                self._drafts = {key: draft for key, draft in self._drafts.items() if draft.kind != "feishu"}
                self._oauth.clear()

    def download(self, source_id, kind, original):
        with self._lock:
            source = self._validate_source(source_id)
            if source.kind not in ("xlsx", "csv"):
                raise SourceProblem(403, "file_download_only", "Download is available for uploaded files only.")
            if original:
                try:
                    raw = self._original_path(source).read_bytes()
                except OSError:
                    raise SourceProblem(503, "source_unavailable", "The original workbook could not be read.") from None
                return raw, source.kind, "original"
            return export_records(source.purpose, self._rows(source), kind, custom_labels=source.custom_labels()), kind, f"v{source.revision}"

    def edit(self, source_id, operations, *, generation=None, expected_revision=None):
        with self._lock:
            if generation is not None and generation != self.generation:
                raise SourceProblem(409, "source_changed", "The data source changed. Start a new chat.")
            source = self._validate_source(source_id)
            if self.demo_enabled:
                raise SourceProblem(403, "demo_read_only", "Exit Sandbox demo mode before editing a source.")
            if source.kind not in ("xlsx", "csv"):
                raise SourceProblem(403, "local_edit_only", "Only uploaded files can be edited through this operation.")
            if expected_revision is not None and expected_revision != source.revision:
                raise SourceProblem(409, "source_changed", "The file version changed. Review before editing again.")
            if source.revision >= MAX_VERSIONS:
                raise SourceProblem(409, "version_cap", "Download this file and replace it to start a new version history.")
            try:
                values = edit_records(source.purpose, self._rows(source), operations, custom_labels=source.custom_labels())
            except SourceFileError as error:
                raise _file_error(error) from None
            self._write_version(source, values)
            return source.view()

    def filter_export(self, source_id, row_ids, kind):
        with self._lock:
            source = self._validate_source(source_id)
            if source.kind not in ("xlsx", "csv"):
                raise SourceProblem(403, "local_edit_only", "Filter exports are available for uploaded files only.")
            rows = self._rows(source)
            selected = [row for row in rows if row.get("source_row") in row_ids]
            if not selected or len(selected) != len(set(row_ids)):
                raise SourceProblem(422, "rows_not_found", "Choose existing rows for the filtered download.")
            return export_records(source.purpose, selected, kind, custom_labels=source.custom_labels())

    def _write_version(self, source, values):
        old = source.revision
        _json_save(self._version_path(source, old + 1), values)
        previous_stats = source.stats
        source.revision += 1
        source.stats = statistics(source.purpose, values)
        try:
            self._save()
        except OSError:
            source.revision = old
            source.stats = previous_stats
            self._version_path(source, old + 1).unlink(missing_ok=True)
            raise SourceProblem(503, "upload_storage_failed", "The updated worksheet could not be saved.") from None
        self._business_cache = None

    def find_source(self, purpose, generation=None):
        with self._lock:
            if generation is not None and self.generation != generation:
                raise SourceProblem(409, "source_changed", "The data source changed. Start a new chat.")
            if self.demo_enabled:
                raise SourceProblem(403, "demo_read_only", "The separate Sandbox demo is read-only. Exit demo mode to edit a connected source.")
            choices = self._sources_for(purpose)
            if not choices:
                raise SourceProblem(422, "source_required", "Upload the required spreadsheet first.")
            if len(choices) != 1:
                raise SourceProblem(409, "source_selection_required", "Select an exact worksheet in Data Sources for this edit.")
            return deepcopy(choices[0])

    def _audit(self, proposal, result):
        path = self.path / "audit.jsonl"
        record = {"at": now(), "source_id": proposal.source_id, "document": proposal.doc,
                  "sheet": proposal.sheet, "container": proposal.number, "cell": proposal.cell,
                  "field": proposal.field, "before": proposal.old, "after": proposal.new,
                  "proposal_id": proposal.id, "result": result}
        if path.exists() and path.stat().st_size >= 4 * 1024 * 1024:
            path.replace(self.path / "audit.previous.jsonl")
        descriptor = os.open(path, os.O_APPEND | os.O_WRONLY | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def _cell(index, line):
        name, col = "", index + 1
        while col:
            col, n = divmod(col - 1, 26)
            name = chr(65 + n) + name
        return f"{name}{line}"

    @staticmethod
    def _plain_value(field, value):
        if type(value) is not str or not value.strip() or len(value) > 120 or value.lstrip()[0] in "=@+-" or any(ord(c) < 32 for c in value):
            raise SourceProblem(422, "invalid_cell_value", "Supply one plain ETA or transport status value.")
        if field == "eta":
            try:
                eta = datetime.fromisoformat(value)
                if eta.utcoffset() is None:
                    raise ValueError
            except (ValueError, OverflowError):
                raise SourceProblem(422, "eta_timezone_required", "Use an ISO 8601 ETA with an explicit timezone.") from None
        return value

    def propose(self, source_id, number, field, value, *, generation=None):
        self._require_feishu()
        if field not in ("eta", "transport_status") or not _CONTAINER.fullmatch(number.upper()):
            raise SourceProblem(422, "invalid_write_target", "Use one exact container number and its ETA or transport status.")
        if number.upper() in SANDBOX_NUMBERS:
            raise SourceProblem(403, "sandbox_write_blocked", "Official Sandbox targets are never written to a business workbook.")
        value = self._plain_value(field, value)
        with self._lock:
            if generation is not None and generation != self.generation:
                raise SourceProblem(409, "source_changed", "The data source changed. Start a new chat.")
            self._prune()
            if self.demo_enabled:
                raise SourceProblem(403, "demo_read_only", "Exit Sandbox demo mode before proposing any business edit.")
            source = self._validate_source(source_id)
            if source.kind != "feishu" or source.purpose != "tracker":
                raise SourceProblem(403, "tracker_required", "Choose a connected Feishu Container Tracker.")
            grant, sheet, book = self._remote_sheet(source)
            if book.role != "owner":
                raise SourceProblem(403, "owner_required", "Collaborators have read-only access in OceanPilot.")
            index, id_index = source.mapping.get(field), source.mapping.get("container_number")
            if index is None or id_index is None:
                raise SourceProblem(422, "field_not_mapped", "Map this field and the container number in the connected tracker.")
            try:
                rows = normalize_sheet(sheet, "tracker", source.mapping).records
            except SourceFileError as error:
                raise _file_error(error) from None
            matches = [row for row in rows if lookup_key(row.get("container_number")) == lookup_key(number)]
            if len(matches) != 1:
                raise SourceProblem(409, "target_not_unique", "The container must identify exactly one current row.")
            line = matches[0]["source_row"]
            raw = sheet.rows[line - 1]
            old = raw[index] if index < len(raw) else None
            if old == value:
                raise SourceProblem(409, "no_change", "The requested value already matches the cell.")
            if len(self._proposals) >= MAX_PROPOSALS:
                raise SourceProblem(429, "too_many_proposals", "Cancel or finish an existing proposal first.")
            proposal = Proposal(_identifier(), source.id, self.generation, source.revision, time() + 600,
                                book.title, sheet.name, matches[0]["container_number"], field, old,
                                value, self._cell(index, line), self._cell(id_index, line), raw[id_index],
                                sheet.rows[0][index], self._fingerprint(grant), now())
            self._proposals[proposal.id] = proposal
            self._audit(proposal, "proposed")
            return proposal.view()

    def _proposal(self, proposal_id):
        self._prune()
        proposal = self._proposals.get(proposal_id)
        if proposal is None:
            raise SourceProblem(404, "proposal_not_found", "The proposal expired or does not belong to this browser profile.")
        return proposal

    def proposal(self, proposal_id):
        with self._lock:
            self._require_feishu()
            proposal = self._proposal(proposal_id)
            if proposal.status != "pending":
                raise SourceProblem(409, "proposal_not_pending", "This change is no longer pending.")
            return proposal.view(proposal.write_grant is not None and proposal.write_grant.expires_at > time())

    def decision(self, proposal_id, allow):
        with self._lock:
            self._require_feishu()
            p = self._proposal(proposal_id)
            if p.status != "pending":
                raise SourceProblem(409, "proposal_not_pending", "This change was already resolved.")
            if not allow:
                p.status, p.write_grant = "cancelled", None
                self._audit(p, "cancelled")
                return {"status": "cancelled", "detail": "Cancelled. No cells were written."}
            if not p.write_grant or p.write_grant.expires_at <= time() + 10:
                return {"status": "authorization_required",
                        "detail": "Authorize this change with your Feishu owner account, then review and confirm again.",
                        "proposal": p.view()}
            source = self._validate_source(p.source_id)
            if (p.generation, p.revision) != (self.generation, source.revision):
                p.status, p.write_grant = "stale", None
                self._audit(p, "stale")
                raise SourceProblem(409, "source_changed", "The target source changed. Review a new proposal.")
            grant, p.write_grant, p.status = p.write_grant, None, "consumed"
            self._audit(p, "attempting")
            try:
                _, sheet, book = self._remote_sheet(source, grant)
                if book.role != "owner":
                    raise SourceProblem(403, "owner_required", "The account is no longer the document owner.")
                rows = normalize_sheet(sheet, "tracker", source.mapping).records
                matches = [row for row in rows if lookup_key(row.get("container_number")) == lookup_key(p.number)]
                if (len(matches) != 1 or self._cell(source.mapping[p.field], matches[0]["source_row"]) != p.cell
                        or sheet.name != p.sheet):
                    raise SourceProblem(409, "feishu_target_changed", "The mapped row or sheet has changed. Review a new proposal.")
                self.provider.compare_write(grant, source.workbook_token, source.sheet_id,
                                            cell=p.cell, expected=p.old, value=p.new,
                                            identity_cell=p.identity_cell, expected_identity=p.identity_value,
                                            header_cell=re.sub(r"[0-9]+$", "1", p.cell), expected_header=p.header_value)
            except FeishuRemoteError as error:
                self._audit(p, "failed_or_unverified")
                raise _remote_error(error) from None
            except SourceFileError as error:
                self._audit(p, "stale")
                raise _file_error(error) from None
            except SourceProblem:
                self._audit(p, "blocked")
                raise
            self._audit(p, "verified")
            source.revision += 1
            source.last_sync_at = now()
            self._save()
            return {"status": "written", "detail": "The authorized cell was written and read back successfully."}


class SourceCatalog:
    def __init__(self, path=None, provider=None, *, feishu_enabled=None):
        self.feishu_enabled = feishu_integration_enabled() if feishu_enabled is None else feishu_enabled
        self.path = Path(path or os.environ.get("OCEANPILOT_DATA_DIR") or PHASE_DIR).expanduser()
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise RuntimeError("Invalid source storage")
        self.provider = provider if self.feishu_enabled and provider is not None else (
            FeishuProvider.from_env() if self.feishu_enabled else None)
        self._lock = RLock()
        self._profiles = {}

    def get(self, cookie, *, create=True):
        with self._lock:
            if not isinstance(cookie, str) or not PROFILE_PATTERN.fullmatch(cookie) or not (self.path / cookie).is_dir():
                if not create:
                    return None, None, False
                cookie, is_new = token_urlsafe(32), True
            else:
                is_new = False
            if cookie not in self._profiles:
                if len(self._profiles) >= 32:
                    raise SourceProblem(429, "profile_capacity", "This local process has reached its browser-profile limit.")
                self._profiles[cookie] = SourceProfile(self.path / cookie, self.provider, feishu_enabled=self.feishu_enabled)
            return cookie, self._profiles[cookie], is_new
