"""Synthetic workbooks and answer keys; no customer ledger is used for the evaluation."""

LEDGER = """Contract No.,Invoice No.,Store ID,Store Name,Container No.,SKU,Product Name,Quantity,Unit,Vessel,Loading No.,Line ID
PO-A,INV-A,S01,North Quay,ABCU1234567,0007,Tea bags,5,PCS,Ocean Lily,L-A,001
PO-A,INV-A,S02,Bay Point,WXYZ1234567,0008,Paper box,2,CTN,Ocean Reed,L-B,002
PO-B,INV-B,S01,North Quay,ABCU1234567,0007,Tea bags,4,PCS,Ocean Lily,L-A,003
"""
TRACKER = """Container No.,Store ID,Store Name,Vessel,Voyage,Contract No.,Loading No.,ETA,Transport Status
ABCU1234567,S01,North Quay,Ocean Lily,V-01,PO-A,L-A,2027-04-03,Booked
WXYZ1234567,S02,Bay Point,Ocean Reed,V-02,PO-A,L-B,2027-04-10,Planned
ZZZZ0000000,S03,Cape Point,Ocean Cedar,V-03,PO-C,L-C,2027-04-18,Planned
"""
BLANK = """Contract No.,Store Name,Container No.,SKU,Product Name,Quantity,Unit
PO-Z,Test Depot,,0009,Sample bottles,2,PCS
"""
NO_STORES = """Container No.,Vessel,Voyage
ABCU1234567,Ocean Lily,V-01
"""
CONFLICT_LEDGER = """Contract No.,Loading No.,Container No.,SKU,Product Name
QA-CX,QA-LX,ABCU1234567,0009,Sample bottles
"""
CONFLICT_TRACKER = """Contract No.,Loading No.,Container No.,Vessel,Voyage
QA-CX,QA-LX,WXYZ1234567,Ocean Reed,VA-3
"""
SCOPE_BOOKS = {
    "empty": [],
    "products": [("ledger", LEDGER)],
    "tracker": [("tracker", TRACKER)],
    "both": [("ledger", LEDGER), ("tracker", TRACKER)],
    "blank": [("ledger", BLANK)],
    "no_stores": [("tracker", NO_STORES)],
    "conflict": [("ledger", CONFLICT_LEDGER), ("tracker", CONFLICT_TRACKER)],
}


def sources(catalog, scenario):
    _, profile, _ = catalog.get(None)
    for index, (grain, csv) in enumerate(SCOPE_BOOKS[scenario], 1):
        staged = profile.upload(f"synthetic-{index}.csv", csv.encode())
        profile.connect(staged["draft_id"], staged["sheets"][0]["id"], grain, None)
    return profile
