"""Immutable fabricated business rows for outcome validation."""
from io import BytesIO

HEAD = "Contract No.,Invoice No.,Store ID,Store Name,Container No.,Item Code,Product Name,Quantity,Unit,Loading No.,Line ID"
LINES = HEAD + """
CX-M61,IX-U91,R-1,Amber Dock,ZZZZ0000000,0041,Glass couplers,4,CTN,LOAD-LUNA,001
CX-M61,IX-U91,R-1,Amber Dock,ZZZZ0000000,0182,Safety clips,3,PCS,LOAD-LUNA,002
CX-N72,IX-V92,R-1,Amber Dock,ZZZZ0000000,0182,Safety clips,7,PCS,LOAD-LUNA,003
CX-N72,IX-V93,R-2,Juniper Depot,ZZZZ1000001,0182,Safety clips,2,SET,LOAD-STEM,004
CX-Q83,IX-W94,R-3,Copper Pier,ZZZZ0000002,0316,Gasket tape,12,PCS,LOAD-WAVE,005
"""
TRACK = """Container No.,Store Name,Store ID,Vessel,Contract No.,Loading No.,Voyage,ETA,Transport Status
ZZZZ0000000,Amber Dock,R-1,Ledger Amber,CX-M61,LOAD-LUNA,V-A,2027-06-08,Booked
ZZZZ1000001,Juniper Depot,R-2,Ledger Juniper,CX-N72,LOAD-STEM,V-J,2027-06-11,Draft
ZZZZ0000002,Copper Pier,R-3,Ledger Copper,CX-Q83,LOAD-WAVE,V-C,2027-06-21,Planned
"""
BLANK = HEAD + "\nCX-Blank,IX-B1,R-5,Granite Yard,,0099,Bolt sacks,5,PCS,LOAD-Empty,011\n"
MISSING = "Container No.,Vessel,ETA\nZZZZ0000000,Ledger Amber,2027-06-08\n"
LINK_LINES = HEAD + """
CX-Fill,IX-F1,R-6,Mica Hub,,0311,Tool bands,6,PCS,LOAD-Link,061
CX-Two,IX-T2,R-7,Indigo Shed,,0312,Label cards,5,PCS,LOAD-North,062
CX-Two,IX-T2,R-7,Indigo Shed,,0313,Bracket cups,8,PCS,LOAD-South,063
CX-Diff,IX-D3,R-8,Aster Rail,ZZZZ0000002,0314,Bay pins,1,PCS,LOAD-Different,064
"""
LINK_TRACK = """Container No.,Store Name,Store ID,Vessel,Contract No.,Loading No.
ZZZZ0000000,Mica Hub,R-6,Ledger Amber,CX-Fill,LOAD-Link
ZZZZ1000001,Indigo Shed,R-7,Ledger Juniper,CX-Two,
ZZZZ1000001,Aster Rail,R-8,Ledger Juniper,CX-Diff,LOAD-Different
"""
REPLACEMENT = HEAD + "\nCX-New,IX-NEW,R-9,Willow Room,ZZZZ1000001,0998,Parcel trays,13,CTN,LOAD-WILLOW,097\n"
PROFILES = {"dual": (("ledger", LINES), ("tracker", TRACK)), "sku": (("ledger", LINES),),
            "tracker": (("tracker", TRACK),), "blank": (("ledger", BLANK),),
            "missing": (("tracker", MISSING),), "link": (("ledger", LINK_LINES), ("tracker", LINK_TRACK)),
            "empty": (), "book": ()}


def _book():
    from openpyxl import Workbook
    b = Workbook()
    page = b.active
    page.title = "样本甲表"
    page.append(("Contract No.", "Commercial Invoice", "Destination Store", "Container No.", "Item Code", "Product Name", "Quantity", "Unit"))
    page.append(("CX-A2", "REF-A8", "桦港门店", "ZZZZ0000000", "0003", "微型接头", 7, "PCS"))
    page = b.create_sheet("Sample English")
    page.append(("合同号", "发票号", "目的门店", "集装箱号", "商品编码", "商品名称", "数量", "计量单位"))
    page.append(("CX-B7", "REF-B9", "岬湾门店", "ZZZZ1000001", "0004", "测试钢套", 3, "SET"))
    page = b.create_sheet("Notes")
    page.append(("SKU", "Product Name"))
    page.append(("NOT-SELECTED", "NOT-SELECTED"))
    f = BytesIO()
    b.save(f)
    b.close()
    return f.getvalue()


def _add(profile, purpose, rows, name):
    data = profile.upload(name, rows.encode())
    return profile.connect(data["draft_id"], data["sheets"][0]["id"], purpose, None)


def prepare(catalog, scenario):
    _, profile, _ = catalog.get(None)
    for i, (purpose, rows) in enumerate(PROFILES[scenario], 1):
        _add(profile, purpose, rows, f"synthetic-input-{i}.csv")
    if scenario == "book":
        staged = profile.upload("two-tabs-fabricated.xlsx", _book())
        profile.connect_batch(staged["draft_id"], [
            {"sheet_id": s["id"], "purpose": "ledger"} for s in staged["sheets"][:2]
        ])
    return profile


def replace(profile):
    return _add(profile, "ledger", REPLACEMENT, "synthetic-input-updated.csv")
