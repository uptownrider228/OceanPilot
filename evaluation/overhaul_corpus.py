"""Frozen, independently authored synthetic conversations for the architecture comparison."""
from io import BytesIO
import json
from pathlib import Path

# Identifiers/places are conspicuously synthetic; no developer or visitor file is read.
SKU = """Contract No.,Invoice No.,Store ID,Store Name,Container No.,SKU,Product Name,Quantity,Unit,Vessel,Loading No.,Line ID
PO-A,INV-A,S01,North Quay,ABCU1234567,0007,Tea bags,5,PCS,Ocean Lily,L-A,001
PO-A,INV-A,S02,Bay Point,WXYZ1234567,0008,Paper box,2,CTN,Ocean Reed,L-B,002
PO-B,INV-B,S01,North Quay,ABCU1234567,0007,Tea bags,4,PCS,Ocean Lily,L-A,003
"""
TRACK = """Container No.,Store ID,Store Name,Vessel,Voyage,Contract No.,Loading No.,ETA,Transport Status
ABCU1234567,S01,North Quay,Ocean Lily,V-01,PO-A,L-A,2027-04-03,Booked
WXYZ1234567,S02,Bay Point,Ocean Reed,V-02,PO-A,L-B,2027-04-10,Planned
ZZZZ0000000,S03,Cape Point,Ocean Cedar,V-03,PO-C,L-C,2027-04-18,Planned
"""
BLANK = """Contract No.,Store Name,Container No.,SKU,Product Name,Quantity,Unit
PO-Z,Test Depot,,0009,Sample bottles,2,PCS
"""
MISSING = """Container No.,Vessel,Voyage
ABCU1234567,Ocean Lily,V-01
"""
CONFLICT_SKU = """Contract No.,Loading No.,Container No.,SKU,Product Name
QA-CX,QA-LX,ABCU1234567,0009,Sample bottles
"""
CONFLICT_TRACK = """Contract No.,Loading No.,Container No.,Vessel,Voyage
QA-CX,QA-LX,WXYZ1234567,Ocean Reed,VA-3
"""
UNCERTAIN_SKU = """Contract No.,Loading No.,Container No.,SKU,Product Name
QA-TWIN,GROUP-N,,0101,Round labels
QA-TWIN,GROUP-S,,0102,Flat labels
"""
UNCERTAIN_TRACK = """Contract No.,Loading No.,Container No.,Vessel
QA-TWIN,,ABCU1234567,Ocean Lily
"""
FILL_SKU = """Contract No.,Loading No.,Container No.,SKU,Product Name
QA-FILL,GROUP-K,,0110,Spare clasps
"""
FILL_TRACK = """Contract No.,Loading No.,Container No.,Vessel
QA-FILL,GROUP-K,WXYZ1234567,Ocean Reed
"""
MIXED = """Contract No.,SKU,Product Name,Quantity,Unit,Store Name
QA-MIX,0005,Sample dye,2,CTN,East Pier
QA-MIX,0005,Sample dye,4,PCS,East Pier
QA-MIX,0005,Sample dye,7,PCS,East Pier
"""
SCENARIOS = {
    "empty": [], "sku": [("ledger", SKU)], "tracker": [("tracker", TRACK)],
    "both": [("ledger", SKU), ("tracker", TRACK)], "blank": [("ledger", BLANK)],
    "missing": [("tracker", MISSING)],
    "conflict": [("ledger", CONFLICT_SKU), ("tracker", CONFLICT_TRACK)],
    "uncertain": [("ledger", UNCERTAIN_SKU), ("tracker", UNCERTAIN_TRACK)],
    "fill": [("ledger", FILL_SKU), ("tracker", FILL_TRACK)], "mixed": [("ledger", MIXED)],
    "refresh": [("ledger", SKU)],
    "workbook": [],
}
TOKENS = frozenset(("ABCU1234567", "WXYZ1234567", "ZZZZ0000000", "TLLU5555555", "OOLU6666666",
                    "PO-A", "PO-B", "PO-C", "PO-Z", "INV-A", "INV-B", "QA-TWIN", "QA-FILL", "QA-CX",
                    "QA-MIX", "QA-NOVA", "QA-LIME", "QA-ZETA", "Ocean Lily", "Ocean Reed", "Ocean Cedar",
                    "Ocean Jade", "North Quay", "Bay Point", "Cape Point", "Test Depot", "East Pier",
                    "新港店", "云湾店", "验证旗舰店", "0005", "0007", "0008", "0009", "0101", "0102",
                    "0110", "0042", "0043", "0050", "2027-04-03", "2027-04-10", "2027-04-18"))
IGNORE_SHEET_MARK = "DO-NOT-IMPORT-SHEET"
REPLACEMENT = """Contract No.,Store ID,Store Name,Container No.,SKU,Product Name,Quantity,Unit
QA-ZETA,S99,验证旗舰店,TLLU5555555,0050,Shipping labels,6,PCS
"""


def _workbook():
    from openpyxl import Workbook
    workbook = Workbook()
    first = workbook.active
    first.title = "月份一"
    for row in [
        ("合同号", "发票号", "目的门店", "柜号", "SKU", "商品名称", "数量", "数量单位", "装柜编号"),
        ("QA-NOVA", "QA-INVOICE-5", "新港店", "TLLU5555555", "0042", "合成邮袋", 3, "PCS", "QA-L1"),
    ]:
        first.append(row)
    second = workbook.create_sheet("月份二")
    for row in [
        ("Contract No.", "Commercial Invoice No.", "Store Name", "Container No.", "Product Code",
         "Product Name", "Quantity", "Unit", "Loading No."),
        ("QA-LIME", "QA-INVOICE-6", "云湾店", "OOLU6666666", "0043", "合成绑带", 8, "PCS", "QA-L2"),
    ]:
        second.append(row)
    tracker = workbook.create_sheet("运输")
    for row in [
        ("集装箱号", "目的门店", "船名", "航次", "合同号", "装柜编号"),
        ("TLLU5555555", "新港店", "Ocean Jade", "QA-V1", "QA-NOVA", "QA-L1"),
    ]:
        tracker.append(row)
    instructions = workbook.create_sheet("READ ME")
    instructions.append(("SKU", "Product Name"))
    instructions.append((IGNORE_SHEET_MARK, IGNORE_SHEET_MARK))
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _csv(profile, name, grain, data):
    staged = profile.upload(name, data.encode())
    return profile.connect(staged["draft_id"], staged["sheets"][0]["id"], grain, None)


def init_profile(catalog, fixture):
    _, profile, _ = catalog.get(None)
    for index, (grain, data) in enumerate(SCENARIOS[fixture], 1):
        _csv(profile, f"synthetic-{index}.csv", grain, data)
    if fixture == "workbook":
        draft = profile.upload("synthetic-multiple-sheets.xlsx", _workbook())
        profile.connect_batch(draft["draft_id"], [
            {"sheet_id": sheet["id"], "purpose": purpose}
            for sheet, purpose in zip(draft["sheets"], ("ledger", "ledger", "tracker"))
        ])
    return profile


def replace_fixture(profile):
    _csv(profile, "synthetic-replacement.csv", "ledger", REPLACEMENT)


def load_corpus(subset):
    root = Path(__file__).parent
    return [(kind, scenario) for kind in ("dev", "holdout") if subset in ("paired", kind)
            for scenario in json.loads((root / f"overhaul_{kind}.json").read_text("utf-8"))]
