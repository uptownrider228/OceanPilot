"""Bounded, local spreadsheet providers and a common business normalization contract.

A provider returns a single rectangular sheet with its raw header and physical row positions.
Feishu, CSV and XLSX share the mapping/validation path. No formula or external link is executed.
"""

import csv
import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time
from io import BytesIO, StringIO
import re
import unicodedata
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml import ElementTree as SafeXML
from defusedxml.common import DefusedXmlException
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils.cell import column_index_from_string
from openpyxl.utils.exceptions import IllegalCharacterError, InvalidFileException

from internal_logistics import UNMATCHED_CONTAINERS, _quantity, _text, get_ledger_summary, lookup_key
from safecube_client import SANDBOX_NUMBERS


MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_ROWS = 5_000
MAX_COLS = 128
MAX_SHEETS = 24
_MAX_EXPANDED = 40 * 1024 * 1024
_MAX_ZIP_ENTRIES = 384
_MAX_CELLS = 250_000
_SAMPLE_ROWS = 8
_MAX_CELL_TEXT = 3_000
_MAX_ISSUES = 25
_FORMATTED_CONTAINER = re.compile(r"[A-Z]{4} ?[0-9]{6}[- ]?[0-9]")
_ZERO_PAD = re.compile(r"0{2,32}")
_EXCEL_COORD = re.compile(r"([A-Z]{1,3})([0-9]{1,8})")
_DATE_PREFIX = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(.*)$")
_DANGEROUS_CSV = frozenset("=+-@")
_BOM_UTF16 = (b"\xff\xfe", b"\xfe\xff")
_HEADER_SCAN_ROWS = 12
_CUSTOM_FIELD = re.compile(r"custom_([0-9]{1,3})\Z")
_MAX_DISCOVERY_ROWS = 3

# key: (label, aliases); exported labels are also recognised as import headers.
_COMMON = {
    "shipment_id": ("Shipment ID", ("运输单号", "出运单号", "发运单号", "运输任务编号", "shipment number", "shipment reference", "transport order id")),
    "store_id": ("Store ID", ("门店号", "门店编号", "店铺编号", "门店代码", "目的门店编号", "destination store id", "store code", "shop id")),
    "forwarder": ("Freight forwarder", ("货代", "货运代理", "货代公司", "货运代理公司", "freight forwarder name", "forwarding agent")),
    "atd": ("ATD", ("实际离港时间", "实际出港时间", "实际开船时间", "实际发船时间", "actual departure", "actual time of departure")),
    "ata": ("ATA", ("实际到港时间", "实际抵港时间", "实际到港日期", "actual arrival", "actual time of arrival")),
    "contract_number": ("Contract number", ("合同号", "合同编号", "业务合同号", "contract", "contract id", "contract no", "contract #")),
    "invoice_number": ("Invoice number", ("发票号", "发票编号", "商业发票号", "invoice", "invoice id", "invoice no", "invoice #", "commercial invoice number")),
    "contract_or_invoice_number": ("Contract / Invoice reference", ("合同号/发票号", "发票号/合同号", "合同/发票号", "contract / invoice", "contract/invoice no", "contract or invoice", "invoice or contract")),
    "loading_number": ("Loading reference", ("装柜编号", "装柜号", "装柜计划号", "装柜批次", "装柜计划编号", "装柜分组", "loading number", "loading no", "loading id", "loading plan no", "loading plan id", "stuffing reference", "stuffing no")),
    "booking_number": ("Booking number", ("订舱号", "订舱编号", "booking", "booking no", "booking reference")),
    "bill_of_lading_number": ("Bill of lading number", ("提单号", "提单编号", "海运提单号", "bill of lading", "b/l no", "bl no", "bl number", "bol number")),
    "store": ("Destination store", ("目的门店", "收货门店", "门店", "门店名称", "目的店铺", "门店名", "store", "store name", "destination shop")),
    "carrier": ("Carrier", ("船公司", "承运人", "承运商", "shipping line", "carrier name")),
    "vessel": ("Vessel", ("船名", "船舶", "vessel name", "ship name")),
    "voyage_number": ("Voyage", ("航次", "航次号", "航次编号", "voyage number", "voyage no")),
    "pol": ("POL", ("起运港", "装货港", "port of loading", "loading port")),
    "pod": ("POD", ("卸货港", "目的港", "port of discharge", "discharge port", "destination port")),
    "transport_status": ("Transport status", ("运输状态", "物流状态", "集装箱状态", "status", "shipment status")),
    "data_updated_at": ("Data updated at", ("承运人数据更新时间", "数据更新时间", "更新时间", "last updated", "updated at")),
    "shipment_date": ("Shipment date", ("出运日期", "出货日期", "发运日期", "出运时间", "ship date", "shipping date", "date shipped")),
    "etd": ("ETD", ("预计离港时间", "预计开船时间", "预计发船时间", "预计离港日期", "estimated departure", "estimated time of departure")),
    "note": ("Note", ("备注", "最新查询结果", "最近查询结果", "notes")),
}
_CONTAINER_LABEL = ("Container number", ("集装箱号", "集装箱号码", "集装箱编号", "箱号", "柜号", "容器编号", "集装箱号（手填）",
                                         "柜号（手填）", "container", "container id", "container no", "container #", "box number", "cntr no"))
_LEDGER = {
    "contract_number": _COMMON["contract_number"],
    "line_id": ("Shipment line ID", ("明细行编号", "出运明细编号", "出运明细行号", "物流明细行编号", "shipment line number", "order line id")),
    "sku": ("SKU", ("货号", "物料号", "产品编码", "商品编码", "物料编码", "库存编码", "商品编号", "material number", "material code", "sku code", "item code", "item sku", "item number", "product code", "product sku")),
    "product_name": ("Product name", ("中文品名", "商品名称", "货物名称", "货品名称", "品名", "物料名称", "产品名称", "product", "item name", "description")),
    "quantity": ("Quantity", ("数量", "商品数量", "出运数量", "发货数量", "qty", "shipping qty", "shipped quantity")),
    "quantity_unit": ("Quantity unit", ("数量单位", "单位", "计量单位", "unit", "uom", "unit of measure")),
    "store": _COMMON["store"],
    "ledger_container_number": _CONTAINER_LABEL,
    "ledger_original_eta": ("Original ETA", ("原始预计到港时间", "最初预计到港时间", "initial eta", "original arrival time")),
    "ledger_latest_eta": ("Latest ETA", ("最新预计到港时间", "最新预计到港日期", "revised eta", "updated eta")),
    "eta": ("ETA", ("预计到港时间", "预计到港", "estimated arrival", "arrival time", "estimated time of arrival")),
    **{key: value for key, value in _COMMON.items() if key not in {"contract_number", "store"}},
}
_TRACKER = {
    "container_number": _CONTAINER_LABEL,
    **{key: value for key, value in _COMMON.items() if key not in {"transport_status", "data_updated_at", "note"}},
    "transport_status": _COMMON["transport_status"],
    "original_eta": ("Original ETA", ("原始预计到港时间", "最初预计到港时间", "initial eta", "original arrival time")),
    "latest_eta": ("Latest ETA", ("最新预计到港时间", "最新预计到港日期", "revised eta", "updated eta")),
    "eta": ("ETA", ("预计到港时间", "预计到港", "estimated arrival", "arrival time", "estimated time of arrival")),
    "data_updated_at": _COMMON["data_updated_at"],
    "note": _COMMON["note"],
}
_FIELDS = {"ledger": _LEDGER, "tracker": _TRACKER}
_REFERENCES = frozenset({"contract_number", "invoice_number", "contract_or_invoice_number",
                         "loading_number", "booking_number", "bill_of_lading_number", "shipment_id"})
_ROW_IDENTITIES = {
    "ledger": _REFERENCES | {"sku", "product_name", "store", "store_id", "line_id", "ledger_container_number"},
    "tracker": _REFERENCES | {"container_number", "store", "store_id", "vessel"},
}
_TIMES = frozenset({"ledger_original_eta", "ledger_latest_eta", "original_eta", "latest_eta", "eta",
                    "data_updated_at", "shipment_date", "etd", "atd", "ata"})
_IDENTIFIER_FIELDS = _REFERENCES | {"container_number", "ledger_container_number", "sku", "voyage_number", "store_id", "line_id"}


class SourceFileError(ValueError):
    """Domain error with a stable code and a browser-safe description."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SheetData:
    id: str
    name: str
    rows: tuple[tuple, ...]
    hidden: bool = False


@dataclass(frozen=True)
class WorkbookData:
    name: str
    kind: str
    sheets: tuple[SheetData, ...]
    hidden_sheets: tuple[SheetData, ...] = ()

    @property
    def all_sheets(self):
        return tuple(sorted((*self.sheets, *self.hidden_sheets), key=lambda sheet: int(sheet.id.split("-")[-1])))

    def sheet(self, sheet_id):
        for sheet in self.sheets:
            if sheet.id == sheet_id:
                return sheet
        raise SourceFileError("unknown_sheet", "Choose a worksheet from this workbook.")


@dataclass(frozen=True)
class NormalizedData:
    records: list[dict]
    mapping: dict[str, int]
    stats: dict
    issues: list[dict]

    @property
    def valid(self):
        return not any(issue["severity"] == "error" for issue in self.issues)


def _filename(filename):
    if type(filename) is not str:
        raise SourceFileError("invalid_filename", "Choose an XLSX or CSV file.")
    stem = filename.replace("\\", "/").rsplit("/", 1)[-1]
    stem = re.sub(r"[\x00-\x1f\x7f]", "", stem).strip()
    if not 1 <= len(stem) <= 180 or "." not in stem:
        raise SourceFileError("invalid_filename", "Choose an XLSX or CSV file.")
    return stem


def provider_kind(filename):
    kind = _filename(filename).rsplit(".", 1)[-1].lower()
    if kind not in {"xlsx", "csv"}:
        raise SourceFileError("unsupported_file", "Only .xlsx and .csv files are accepted.")
    return kind


def parse_upload(filename, payload):
    name = _filename(filename)
    kind = provider_kind(name)
    if not isinstance(payload, bytes) or not payload:
        raise SourceFileError("empty_file", "The file is empty.")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise SourceFileError("file_too_large", "Upload limit: 8 MiB.")
    if kind == "csv":
        return WorkbookData(name, kind, CsvProvider.parse(payload))
    visible, hidden = XlsxProvider.parse(payload, discover_hidden=True)
    return WorkbookData(name, kind, visible, hidden)


def _sheet_bounds(row_index, columns):
    if row_index > MAX_ROWS + 1 or columns > MAX_COLS:
        raise SourceFileError("sheet_too_large", "A sheet may contain up to 5,000 data rows and 128 columns.")


def _raw_text(value):
    clean = _text(value)
    if clean is not None and len(clean) > _MAX_CELL_TEXT:
        raise SourceFileError("cell_too_long", "A source cell exceeds the 3,000 character limit.")
    return clean


class CsvProvider:
    @staticmethod
    def _decode(payload):
        if payload.startswith(_BOM_UTF16):
            encodings = ("utf-16",)
        else:
            encodings = ("utf-8-sig", "gb18030")
        for encoding in encodings:
            try:
                return payload.decode(encoding, errors="strict")
            except UnicodeError:
                continue
        raise SourceFileError("csv_encoding", "Use UTF-8, UTF-16 with BOM, or GB18030 for CSV.")

    @classmethod
    def parse(cls, payload):
        decoded = cls._decode(payload)
        if "\x00" in decoded or any(ord(ch) < 32 and ch not in "\t\n\r" for ch in decoded):
            raise SourceFileError("invalid_csv", "The CSV contains unsupported binary or control characters.")
        # A bounded set of logical rows handles a title above the header without
        # mistaking quoted commas, line breaks or multibyte text for delimiters.
        widths = {}
        for delimiter in ",;\t":
            try:
                candidate = csv.reader(StringIO(decoded, newline=""), delimiter=delimiter, strict=True)
                counts = Counter(len(row) for _, row in zip(range(_HEADER_SCAN_ROWS), candidate) if len(row) > 1)
                widths[delimiter] = max(((count, width) for width, count in counts.items()), default=(0, 0))
            except csv.Error:
                widths[delimiter] = (0, 0)
        delimiter = max(widths, key=widths.get)
        rows = []
        cells = 0
        try:
            reader = csv.reader(StringIO(decoded, newline=""), delimiter=delimiter, strict=True)
            for index, row in enumerate(reader, 1):
                _sheet_bounds(index, len(row))
                cells += len(row)
                if cells > _MAX_CELLS:
                    raise SourceFileError("sheet_too_large", "The CSV has too many cells.")
                for cell in row:
                    if len(cell) > _MAX_CELL_TEXT:
                        raise SourceFileError("cell_too_long", "A source cell exceeds the 3,000 character limit.")
                rows.append(tuple(row))
        except csv.Error:
            raise SourceFileError("invalid_csv", "The CSV contains invalid quoting or a malformed record.") from None
        return (SheetData("sheet-1", "CSV", tuple(rows)),)


class XlsxProvider:
    @staticmethod
    def _preflight(payload):
        """Inspect archive/XML before passing the finite workbook to openpyxl."""
        with ZipFile(BytesIO(payload)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if (not entries or len(entries) > _MAX_ZIP_ENTRIES or len(names) != len(entries)
                    or sum(entry.file_size for entry in entries) > _MAX_EXPANDED):
                raise SourceFileError("xlsx_archive_limit", "The Excel archive exceeds supported size or file-count limits.")
            if "[Content_Types].xml" not in names or not any(name.startswith("xl/") for name in names):
                raise SourceFileError("invalid_xlsx", "The file is not a valid XLSX workbook.")
            count = 0
            for entry in entries:
                name = entry.filename.casefold()
                if ("vbaproject" in name or name.startswith("xl/macrosheets/") or
                        entry.flag_bits & 1 or name.startswith("xl/embeddings/")):
                    raise SourceFileError("unsupported_xlsx", "Encrypted, macro or embedded-object Excel files are not accepted.")
                if not name.endswith((".xml", ".rels")):
                    continue
                sheet_file = name.startswith("xl/worksheets/") and "/_rels/" not in name
                with archive.open(entry) as stream:
                    for event, element in SafeXML.iterparse(stream, events=("start", "end"), forbid_dtd=True,
                                                            forbid_entities=True, forbid_external=True):
                        if not sheet_file:
                            if event == "end":
                                element.clear()
                            continue
                        local = element.tag.rsplit("}", 1)[-1]
                        if event == "start" and local == "row":
                            idx = str(element.get("r", "1"))
                            if not idx.isdecimal() or len(idx) > 8:
                                raise SourceFileError("invalid_xlsx", "The workbook has malformed row references.")
                            _sheet_bounds(int(idx), 1)
                        if event == "start" and local == "c":
                            count += 1
                            if count > _MAX_CELLS:
                                raise SourceFileError("sheet_too_large", "The workbook has too many cells.")
                            coord = element.get("r")
                            if coord:
                                match = _EXCEL_COORD.fullmatch(coord)
                                if not match:
                                    raise SourceFileError("invalid_xlsx", "The workbook has malformed cell references.")
                                _sheet_bounds(int(match[2]), column_index_from_string(match[1]))
                        if event == "end":
                            element.clear()

    @staticmethod
    def _cell(cell):
        if getattr(cell, "data_type", None) in {"e", "f"}:
            return None
        value = cell.value
        if isinstance(value, (datetime, date, time)):
            return value.isoformat()
        if isinstance(value, str):
            if len(value) > _MAX_CELL_TEXT:
                raise SourceFileError("cell_too_long", "A source cell exceeds the 3,000 character limit.")
            return value
        if type(value) in (int, float):
            # A numeric Excel cell with pure zero placeholders represents a padded ID. Do not
            # use pandas/stringifying the underlying integer, which loses display leading zeros.
            fmt = getattr(cell, "number_format", "") or ""
            first = fmt.split(";", 1)[0]
            if _ZERO_PAD.fullmatch(first) and value >= 0 and _text(value) is not None and int(value) == value:
                return str(int(value)).zfill(len(first))
            return value
        return value if type(value) is bool else None

    @classmethod
    def parse(cls, payload, *, discover_hidden=False):
        workbook = None
        try:
            cls._preflight(payload)
            workbook = load_workbook(BytesIO(payload), read_only=True, data_only=True, keep_links=False)
            sheets, hidden, total = [], [], 0
            if len(workbook.worksheets) > MAX_SHEETS:
                raise SourceFileError("too_many_sheets", "Choose a workbook with no more than 24 worksheets.")
            for index, source in enumerate(workbook.worksheets, 1):
                is_hidden = source.sheet_state != "visible"
                if is_hidden and not discover_hidden:
                    continue
                source.reset_dimensions()
                rows = []
                for row_number, row in enumerate(source.iter_rows(max_col=MAX_COLS), 1):
                    _sheet_bounds(row_number, len(row))
                    values = [cls._cell(cell) for cell in row]
                    while values and values[-1] is None:
                        values.pop()
                    rows.append(tuple(values))
                total += len(rows)
                if total > MAX_ROWS * 4:
                    raise SourceFileError("sheet_too_large", "The workbook contains too many rows across worksheets.")
                (hidden if is_hidden else sheets).append(SheetData(f"sheet-{index}", source.title, tuple(rows), is_hidden))
            if not sheets:
                raise SourceFileError("no_visible_sheets", "No visible worksheets are available in this workbook.")
            return (tuple(sheets), tuple(hidden)) if discover_hidden else tuple(sheets)
        except SourceFileError:
            raise
        except (BadZipFile, InvalidFileException, ParseError, DefusedXmlException, OSError,
                KeyError, ValueError, TypeError, IndexError, AttributeError, RuntimeError, OverflowError):
            raise SourceFileError("invalid_xlsx", "The XLSX archive is invalid or contains unsupported XML.") from None
        finally:
            if workbook is not None:
                workbook.close()


def _fields_for(purpose):
    try:
        return _FIELDS[purpose]
    except (KeyError, TypeError):
        raise SourceFileError("invalid_purpose", "Choose Shipment Ledger or Container Tracker.") from None


def _header_key(value):
    return "".join(ch for ch in lookup_key(value) if ch.isalnum())


_LABELS = {
    purpose: {key: {_header_key(v) for v in (label, key, *aliases)}
              for key, (label, aliases) in fields.items()}
    for purpose, fields in _FIELDS.items()
}


# Product Code is a common SKU heading, but prefer a separately declared
# SKU when both exist. The product-level code may denote a different grain.
_SKU_FALLBACK_HEADERS = frozenset({_header_key("Product Code")})


def _detected_fields(headers, purpose):
    named = {_header_key(value) for value in headers}
    return {key for key, labels in _LABELS[purpose].items() if named & labels}


def _header_index(sheet):
    candidates = [(index, row) for index, row in enumerate(sheet.rows[:_HEADER_SCAN_ROWS])
                  if any(_header_key(value) for value in row)]
    if not candidates:
        return 0
    first_index, first = candidates[0]
    if max(len(_detected_fields(first, purpose)) for purpose in _FIELDS) >= 2:
        return first_index
    # A single potential field may be a title; promote only a convincing header
    # with at least two known fields. Fall back to the first non-blank row for manual mappings.
    for index, row in candidates[1:]:
        if max(len(_detected_fields(row, purpose)) for purpose in _FIELDS) >= 2:
            return index
    return first_index


def describe_sheet(sheet):
    """Offer a suggestion from column semantics; descriptions and SKU audits stay unclassified."""
    index = _header_index(sheet)
    row = sheet.rows[index] if sheet.rows else ()
    ledger, tracker = _detected_fields(row, "ledger"), _detected_fields(row, "tracker")
    ledger_signals = {"sku", "product_name", "quantity", "quantity_unit"}
    shipment_context = _REFERENCES | {"store", "store_id", "ledger_container_number", "carrier", "vessel",
                                      "ledger_original_eta", "ledger_latest_eta", "eta", "shipment_date"}
    if ledger & ledger_signals:
        suggested = "ledger" if ledger & shipment_context or "quantity" in ledger else None
    elif "container_number" in tracker or (
            tracker & _REFERENCES and tracker & {"voyage_number", "eta", "latest_eta", "original_eta", "vessel", "transport_status", "etd"}):
        suggested = "tracker"
    else:
        suggested = None
    return {"suggested_purpose": suggested, "header_row": index + 1}


def sheet_headers(sheet, *, limit=_MAX_CELL_TEXT):
    index = _header_index(sheet)
    width = max((len(row) for row in sheet.rows), default=0)
    cells = list(sheet.rows[index]) if sheet.rows else []
    cells.extend([None] * (width - len(cells)))
    return [(_raw_text(value) or "")[:limit] for value in cells]


def mapping_signature(sheet):
    """Same ordered semantic header/width; never approve by sheet name or index alone."""
    headers = sheet_headers(sheet)
    return hashlib.sha256(json.dumps([lookup_key(header) for header in headers], ensure_ascii=False)
                          .encode("utf-8")).hexdigest()


def discover_sheet(sheet):
    hint = describe_sheet(sheet)
    headers = sheet_headers(sheet, limit=240)
    rows = (row for row in sheet.rows[hint["header_row"]:] if any(value not in (None, "") for value in row))
    sample, count = [], 0
    for row in rows:
        count += 1
        if len(sample) < _MAX_DISCOVERY_ROWS:
            sample.append([_sample(value) for value in row[:len(headers)]])
    return {**hint, "headers": headers, "sample_rows": sample, "row_count": count,
            "hidden": sheet.hidden, "business_suitable": bool(hint["suggested_purpose"] and count and not sheet.hidden)}


def _custom_mapping(key, index):
    match = _CUSTOM_FIELD.fullmatch(key) if isinstance(key, str) else None
    return bool(match and int(match[1]) == index and type(index) is int)


def _mapping_for(headers, purpose, supplied, issues, samples=()):
    definitions = _fields_for(purpose)
    named = [_header_key(value) for value in headers]
    if supplied is not None:
        if not isinstance(supplied, dict) or any((key not in definitions and not _custom_mapping(key, index))
                                                or type(index) is not int or not 0 <= index < len(headers)
                                                for key, index in supplied.items()):
            raise SourceFileError("invalid_field_mapping", "Each mapping must reference a column from this sheet.")
        proposed = dict(supplied)
        container = "ledger_container_number" if purpose == "ledger" else "container_number"
        known_container = _LABELS[purpose][container]
        refs = {key: _LABELS[purpose][key] for key in _REFERENCES | {"store_id"}}
        for key, index in proposed.items():
            recognized_refs = {ref for ref, labels in refs.items() if named[index] in labels}
            if (key == container and recognized_refs) or (key in _REFERENCES and named[index] in known_container):
                issues.add("error", "mismapped_identifier",
                           "A container number and an internal reference are different fields.", field=key)
            elif key in ("contract_number", "invoice_number") and recognized_refs - {
                    key, "contract_or_invoice_number"}:
                issues.add("error", "mismapped_identifier",
                           "A contract number and an invoice or other reference are different fields.", field=key)
            elif ((key == "store" and named[index] in _LABELS[purpose]["store_id"])
                    or (key == "store_id" and named[index] in _LABELS[purpose]["store"])):
                issues.add("error", "mismapped_identifier", "Store name and store ID are different fields.", field=key)
    else:
        proposed = {}
        for key, (label, _) in definitions.items():
            labels = _LABELS[purpose][key]
            candidates = [i for i, value in enumerate(named) if value and value in labels]
            if len(candidates) == 1:
                proposed[key] = candidates[0]
            elif len(candidates) > 1:
                if key == "sku":
                    direct = [index for index in candidates if named[index] not in _SKU_FALLBACK_HEADERS]
                    if len(direct) == 1 and len(direct) < len(candidates):
                        proposed[key] = direct[0]
                        issues.add("warning", "ambiguous_header",
                                   "Use the separate SKU column; confirm whether Product Code is a different identifier.",
                                   field=key)
                        continue
                # Cell types can disambiguate equivalent declared headers, but
                # never assign a new field from values alone or guess when both fit.
                likely = []
                if key in _TIMES | {"container_number", "ledger_container_number", "quantity"}:
                    for index in candidates:
                        values = [row[index] for row in samples if len(row) > index and _raw_text(row[index])]
                        if values and all(_canonical_value(key, value) is not None for value in values):
                            likely.append(index)
                if len(likely) == 1:
                    proposed[key] = likely[0]
                    issues.add("warning", "sample_disambiguation",
                               f"Sample values suggest this column for {label}; confirm it.", field=key)
                else:
                    issues.add("warning", "ambiguous_header", f"Select the correct column for {label}.", field=key)
    if not _ROW_IDENTITIES[purpose] & proposed.keys():
        issues.add("error", "missing_field", "Map at least one shipment or product identifier to import this worksheet.")
    if len(set(proposed.values())) != len(proposed):
        issues.add("error", "duplicate_column", "Each column may only be mapped to one field.")
    return proposed


class _Issues:
    def __init__(self):
        self.content = []
        self.skipped = 0

    def add(self, severity, code, message, *, row=None, field=None):
        issue = {"severity": severity, "code": code, "message": message}
        if row is not None:
            issue["row"] = row
        if field is not None:
            issue["field"] = field
        if len(self.content) < _MAX_ISSUES or severity == "error":
            self.content.append(issue)
        else:
            self.skipped += 1

    def result(self):
        if self.skipped:
            return [*self.content, {"severity": "warning", "code": "more_warnings",
                                   "message": f"{self.skipped} additional validation warnings were omitted."}]
        return self.content


def _date_value(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    original = _raw_text(value)
    if not original:
        return None
    raw = unicodedata.normalize("NFKC", original)
    prefix = _DATE_PREFIX.fullmatch(raw)
    if prefix:
        year, month, day = (int(part) for part in prefix.group(1, 2, 3))
        raw = f"{year:04d}-{month:02d}-{day:02d}{prefix[4]}".strip()
    # Explicit base calendar date is required. Ambiguous regional formats and unformatted
    # Excel serial numbers are never guessed; Excel formatted temporal cells are handled above.
    if not re.match(r"^\d{4}-\d\d-\d\d(?:[T ]|$)", raw):
        return None
    try:
        if len(raw) == 10:
            return date.fromisoformat(raw).isoformat()
        return datetime.fromisoformat(raw).isoformat()
    except ValueError:
        return None


def _canonical_value(key, raw):
    if key == "quantity":
        return _quantity(raw)
    if key in _TIMES:
        return _date_value(raw)
    text = _raw_text(raw)
    if key in {"container_number", "ledger_container_number"} and text:
        formatted = unicodedata.normalize("NFKC", text).upper()
        # Common display formats such as MSCU 123456-7 are accepted only within a
        # mapped container column; internal reference columns never feed this conversion.
        if _FORMATTED_CONTAINER.fullmatch(formatted):
            return formatted.replace(" ", "").replace("-", "")
        return formatted if formatted in SANDBOX_NUMBERS else None
    return text


def populated_fields(purpose, records):
    fields = _fields_for(purpose)
    available = set()
    for row in records:
        available.update(key for key in fields if key not in available and row.get(key) not in (None, ""))
        available.update(key for key, value in row.get("custom_fields", {}).items()
                         if _CUSTOM_FIELD.fullmatch(key) and value not in (None, ""))
    return [key for key in fields if key in available] + sorted(available - fields.keys())


def statistics(purpose, records):
    records = list(records)
    container = "ledger_container_number" if purpose == "ledger" else "container_number"
    values = lambda name: {lookup_key(r.get(name)) for r in records if lookup_key(r.get(name))}
    summary = get_ledger_summary(records) if purpose == "ledger" else {
        "tracker_row_count": len(records), "contract_count": len(values("contract_number")),
        "store_count": len(values("store")),
    }
    return {**summary,
            "unique_container_count": len({number for row in records
                                          if (number := _canonical_value(container, row.get(container))) is not None}),
            "missing_container_count": sum(_canonical_value(container, row.get(container)) is None for row in records),
            "invalid_container_count": sum(row.get("container_number_raw") is not None for row in records),
            "source_container_label_count": len(values("container_number_raw")),
            "product_detail_count": sum(bool(row.get("sku") or row.get("product_name")) for row in records)
                if purpose == "ledger" else 0,
            "invoice_count": len(values("invoice_number")),
            "untyped_reference_count": len(values("contract_or_invoice_number")),
            "available_fields": populated_fields(purpose, records)}


def _prepare(sheet, purpose, mapping):
    fields = _fields_for(purpose)
    if not isinstance(sheet, SheetData):
        raise SourceFileError("invalid_sheet", "Select a valid worksheet.")
    issues = _Issues()
    width = max((len(row) for row in sheet.rows), default=0)
    _sheet_bounds(len(sheet.rows), width)
    header_index = _header_index(sheet)
    headers = list(sheet.rows[header_index]) if sheet.rows else []
    headers.extend([None] * (width - len(headers)))
    if not width:
        issues.add("error", "empty_sheet", "The selected sheet is empty.")
    chosen = _mapping_for(headers, purpose, mapping, issues,
                          sheet.rows[header_index + 1:header_index + 1 + _HEADER_SCAN_ROWS])
    sku_label, sku_aliases = _LEDGER["sku"]
    # Generic Product Code can be an optional extra on a tracker explicitly
    # chosen by the user; unlike a declared SKU it doesn't settle the row grain.
    sku_headers = {_header_key(label) for label in (sku_label, *sku_aliases)} - _SKU_FALLBACK_HEADERS
    if purpose == "tracker" and any(_header_key(cell) in sku_headers for cell in headers):
        issues.add("error", "wrong_granularity", "Select Shipment Ledger for an SKU-level worksheet.")
    if mapping is None and "contract_or_invoice_number" in chosen:
        issues.add("warning", "untyped_reference",
                   "This combined label does not distinguish contract and invoice numbers. Confirm its meaning or keep it untyped.",
                   field="contract_or_invoice_number")
    records, tracker_occurrences = [], set()
    container = "ledger_container_number" if purpose == "ledger" else "container_number"
    placeholders = {lookup_key(value) for value in UNMATCHED_CONTAINERS}
    if not any(issue["severity"] == "error" for issue in issues.content):
        for i, row in enumerate(sheet.rows[header_index + 1:], header_index + 2):
            values = {}
            originals = {}
            for key in fields:
                index = chosen.get(key)
                raw_value = row[index] if index is not None and index < len(row) else None
                originals[key] = raw_value
                values[key] = _canonical_value(key, raw_value)
            if not any(value is not None for value in values.values()) and not any(_raw_text(value) for value in originals.values()):
                continue
            raw_number = _raw_text(originals[container])
            if raw_number and values[container] is not None and raw_number != values[container]:
                values["source_container_input"] = raw_number
            if raw_number and values[container] is None and lookup_key(raw_number) not in placeholders:
                values["container_number_raw"] = raw_number
                issues.add("warning", "invalid_container", "Unrecognized container number. Kept as a source value only.",
                           row=i, field=container)
            if not any(values.get(key) for key in _ROW_IDENTITIES[purpose]) and not values.get("container_number_raw"):
                issues.add("warning", "missing_identity", "Row has no shipment or product identifier; excluded.", row=i)
                continue
            for field in _TIMES & fields.keys():
                if values[field] is None and _raw_text(originals[field]) is not None:
                    issues.add("warning", "invalid_date", "Date could not be interpreted unambiguously; value left empty.",
                               row=i, field=field)
            if purpose == "ledger":
                raw_qty = _raw_text(originals["quantity"])
                if values["quantity"] is None and raw_qty is not None:
                    values["quantity_raw"] = raw_qty
                    issues.add("warning", "invalid_quantity", "Quantity is not numeric; left empty.", row=i, field="quantity")
            elif values[container] is not None:
                if values[container] in tracker_occurrences:
                    issues.add("warning", "duplicate_container",
                               "Repeated container. All underlying rows are kept; a repeat may represent a different shipment.",
                               row=i, field=container)
                tracker_occurrences.add(values[container])
            extra = {key: _sample_for_storage(row[index]) for key, index in chosen.items()
                     if _custom_mapping(key, index) and index < len(row)}
            records.append({"source_row": i, **values, **({"custom_fields": extra} if extra else {})})
        if not records:
            issues.add("error", "no_records", "No business rows were identified. Check the worksheet and field mapping.")
    normalized = NormalizedData(records, chosen, statistics(purpose, records), issues.result())
    return normalized, headers, header_index


def normalize_sheet(sheet, purpose, mapping=None):
    normalized, _, _ = _prepare(sheet, purpose, mapping)
    if not normalized.valid:
        first = next(issue for issue in normalized.issues if issue["severity"] == "error")
        raise SourceFileError(first["code"], first["message"])
    return normalized


def _sample_for_storage(value):
    if isinstance(value, str):
        return value[:_MAX_CELL_TEXT]
    return _sample(value)


def _sample(value):
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if type(value) in (int, float, bool):
        return value if type(value) is bool or _text(value) is not None else None
    if isinstance(value, str):
        return value[:240]
    return None


def preview_sheet(sheet, purpose, mapping=None):
    normalized, headers, header_index = _prepare(sheet, purpose, mapping)
    sample = []
    for row in sheet.rows[header_index + 1:]:
        if any(_raw_text(value) for value in row):
            sample.append([_sample(row[index]) if index < len(row) else None for index in range(len(headers))])
        if len(sample) == _SAMPLE_ROWS:
            break
    return {
        "sheet_id": sheet.id, "sheet_name": sheet.name,
        **describe_sheet(sheet),
        "columns": [{"index": index, "label": ((_raw_text(value) or "")[:240] or f"Column {index + 1}")}
                    for index, value in enumerate(headers)],
        "sample": sample, "mapping": normalized.mapping, "stats": normalized.stats, "issues": normalized.issues,
        "fields": ([{"key": key, "label": label, "required": False}
                    for key, (label, _) in _fields_for(purpose).items()] +
                   [{"key": f"custom_{i}", "label": (_raw_text(value) or f"Column {i + 1}")[:240],
                     "required": False, "custom": True, "column": i} for i, value in enumerate(headers)]),
        "valid": normalized.valid,
    }


def _edit_values(values, fields):
    if (not isinstance(values, dict) or not values
            or any(key not in fields or (value is not None and type(value) not in (str, int, float))
                   for key, value in values.items())):
        raise SourceFileError("invalid_edit", "Edits must use supported fields and scalar values.")
    result = {}
    for key, raw in values.items():
        if key in _IDENTIFIER_FIELDS and raw is not None and type(raw) is not str:
            raise SourceFileError("invalid_edit_identifier", "Provide identifier fields as text to preserve leading zeros.")
        value = _canonical_value(key, raw)
        if value is None and _raw_text(raw) and (key in _TIMES or key == "quantity"):
            raise SourceFileError("invalid_edit_value", f"Provide a valid {fields[key][0]} value.")
        if value is None and _raw_text(raw) and key in {"container_number", "ledger_container_number"}:
            raise SourceFileError("invalid_container", "Enter a valid container number or leave it blank.")
        result[key] = value
    return result


def edit_records(purpose, records, operations, *, allow_destructive=False, custom_labels=None):
    fields = {**_fields_for(purpose), **{key: (label, ()) for key, label in (custom_labels or {}).items()}}
    container = "ledger_container_number" if purpose == "ledger" else "container_number"
    if not isinstance(operations, list) or not 1 <= len(operations) <= 250:
        raise SourceFileError("invalid_edit", "Provide between 1 and 250 edit operations.")
    rows = {r["source_row"]: dict(r) for r in records}
    next_row = max(rows, default=1) + 1
    valid_keys = {
        "update": {"action", "source_row", "values"}, "add": {"action", "values"},
        "delete": {"action", "source_rows"}, "keep": {"action", "source_rows"}, "clear": {"action"},
    }
    for op in operations:
        action = op.get("action") if isinstance(op, dict) else None
        if not isinstance(action, str) or action not in valid_keys or set(op) != valid_keys[action]:
            raise SourceFileError("invalid_edit", "Unsupported edit operation.")
        if action in {"delete", "clear", "keep"} and not allow_destructive:
            raise SourceFileError("confirmation_required", "Removing records requires explicit confirmation.")
        if action == "update":
            row = op["source_row"]
            if type(row) is not int or row not in rows:
                raise SourceFileError("row_not_found", "The edited row does not exist in this version.")
            values = _edit_values(op["values"], fields)
            extras = {key: value for key, value in values.items() if _CUSTOM_FIELD.fullmatch(key)}
            rows[row].update({key: value for key, value in values.items() if key not in extras})
            if extras:
                rows[row]["custom_fields"] = {**rows[row].get("custom_fields", {}), **extras}
            if "quantity" in values:
                rows[row].pop("quantity_raw", None)
            if container in values:
                rows[row].pop("container_number_raw", None)
                rows[row].pop("source_container_input", None)
        elif action == "add":
            values = _edit_values(op["values"], fields)
            if (purpose == "tracker" and len(values) == 1 and values.get(container) and
                    any(row.get(container) == values[container] for row in rows.values())):
                raise SourceFileError("duplicate_container", "Add a shipment reference or voyage for a repeated container.")
            extras = {key: value for key, value in values.items() if _CUSTOM_FIELD.fullmatch(key)}
            rows[next_row] = {"source_row": next_row, **dict.fromkeys(_fields_for(purpose)),
                              **{key: value for key, value in values.items() if key not in extras},
                              **({"custom_fields": extras} if extras else {})}
            next_row += 1
        elif action == "clear":
            rows.clear()
        else:
            source_rows = op["source_rows"]
            if (not isinstance(source_rows, list) or
                    any(type(row) is not int or row not in rows for row in source_rows)):
                raise SourceFileError("row_not_found", "An edited row does not exist in this version.")
            chosen = set(source_rows)
            rows = {row: value for row, value in rows.items() if (row in chosen) == (action == "keep")}
    if len(rows) > MAX_ROWS:
        raise SourceFileError("sheet_too_large", "A sheet may contain up to 5,000 data rows.")
    for row in rows.values():
        if not any(row.get(key) for key in _ROW_IDENTITIES[purpose]) and not row.get("container_number_raw"):
            raise SourceFileError("missing_identity", "Every row needs a shipment or product identifier.")
    return list(rows.values())


def _csv_safe(value):
    if isinstance(value, str):
        significant = unicodedata.normalize("NFKC", value).lstrip("\ufeff \t\n\r")
        if (significant and significant[0] in _DANGEROUS_CSV) or value.startswith(("\t", "\n", "\r")):
            return "'" + value
    return value


def export_records(purpose, records, kind, *, custom_labels=None):
    fields = {**_fields_for(purpose), **{key: (label, ()) for key, label in (custom_labels or {}).items()}}
    container = "ledger_container_number" if purpose == "ledger" else "container_number"

    def value_of(row, key):
        value = row.get("custom_fields", {}).get(key) if _CUSTOM_FIELD.fullmatch(key) else row.get(key)
        return row.get("container_number_raw") if key == container and value is None else value

    headings = [label for label, _ in fields.values()]
    if kind == "csv":
        out = StringIO(newline="")
        writer = csv.writer(out)
        writer.writerow(headings)
        writer.writerows([_csv_safe(value_of(row, key)) for key in fields] for row in records)
        return out.getvalue().encode("utf-8-sig")
    if kind != "xlsx":
        raise SourceFileError("unsupported_file", "Choose XLSX or CSV for download.")
    out = BytesIO()
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Shipment Ledger" if purpose == "ledger" else "Container Tracker")
    sheet.append(headings)
    for row in records:
        output = []
        for key in fields:
            value = value_of(row, key)
            if isinstance(value, str):
                try:
                    cell = WriteOnlyCell(sheet, value)
                except IllegalCharacterError:
                    raise SourceFileError("invalid_export_value", "A cell contains invalid control characters.") from None
                # Store as a literal OOXML string, not a formula or an error code.
                cell.data_type = "s"
                if key in _IDENTIFIER_FIELDS:
                    cell.number_format = "@"
                output.append(cell)
            else:
                output.append(value)
        sheet.append(output)
    workbook.save(out)
    return out.getvalue()
