import unittest

from source_business import BusinessSnapshot, SourceRows


def ledger(rows):
    return SourceRows("xlsx", "ledger.xlsx", "Business", [
        {"source_row": i, **row} for i, row in enumerate(rows, start=2)])


def tracker(rows):
    return SourceRows("csv", "tracker.csv", "CSV", [
        {"source_row": i, **row} for i, row in enumerate(rows, start=2)])


class BusinessRules(unittest.TestCase):
    def test_unit_totals_and_many_to_many_container_voyages(self):
        snapshot = BusinessSnapshot(ledger([
            {"sku": "0002", "store": "A", "contract_number": "K1", "quantity": 0.1,
             "quantity_unit": "ctn", "ledger_container_number": "ABCU1234567"},
            {"sku": "0002", "store": "B", "contract_number": "K1", "quantity": 0.2,
             "quantity_unit": "CTN", "ledger_container_number": "DEFU1234567"},
            {"sku": "0002", "store": "C", "contract_number": "K2", "quantity": 5,
             "quantity_unit": "piece", "ledger_container_number": "ABCU1234567"},
            {"sku": "0002", "store": "C", "contract_number": "K2", "quantity": 17,
             "quantity_unit": None, "ledger_container_number": None},
        ]), tracker([
            {"container_number": "ABCU1234567", "vessel": "SHIP 1", "voyage_number": "one", "eta": "2026-08-11"},
            {"container_number": "ABCU1234567", "vessel": "SHIP 2", "voyage_number": "two", "eta": "2027-02-04"},
        ]))
        views = snapshot.views()
        row = views["by_sku"]["groups"][0]
        self.assertEqual(row["quantity_by_unit"], {"ctn": "0.3", "piece": "5"})
        self.assertEqual(row["quantity_unit_missing_rows"], 1)
        self.assertEqual(views["by_contract"]["count"], 2)
        self.assertEqual(views["by_vessel"]["count"], 2)
        self.assertEqual(snapshot.scope_boxes(*snapshot.scope("contract_number", "K1")),
                         ["ABCU1234567", "DEFU1234567"])
        reused = snapshot.inventory["ABCU1234567"]
        self.assertEqual(reused["store"], "A / C")
        self.assertTrue(reused["multiple_movements"])
        self.assertIsNone(reused["eta"])
        self.assertEqual(len(reused["records"]["observations"]), 2)

    def test_loading_conflict_blocks_supplement_and_automation_even_past_display_limit(self):
        large = [dict(contract_number=f"K{i}", loading_number=f"G{i}", ledger_container_number=f"ABCU{i:07}")
                 for i in range(170)]
        small = [dict(contract_number=f"K{i}", loading_number=f"G{i}", container_number=f"DEFU{i:07}")
                 for i in range(170)]
        large.append(dict(contract_number="K169", loading_number="G169", sku="aaa"))
        snapshot = BusinessSnapshot(ledger(large), tracker(small))
        self.assertEqual(snapshot.counts["conflict"], 170)
        self.assertNotEqual(snapshot.items[-1]["container_link_status"], "filled")
        self.assertEqual(snapshot.scope_boxes(*snapshot.scope("contract_number", "K169")), [])
        self.assertTrue(snapshot.validation()["issues_truncated"])
        self.assertEqual(len(snapshot.inventory), 340)
        self.assertTrue(snapshot.inventory["ABCU0000169"]["has_conflict"])

    def test_booking_and_invoice_semantics(self):
        snapshot = BusinessSnapshot(ledger([
            {"invoice_number": "I-100", "booking_number": "B-1", "sku": "0003"},
            {"contract_number": "I-100", "sku": "0004"},
        ]), tracker([
            {"invoice_number": "I-100", "booking_number": "B-1", "container_number": "ABCU1234567"},
        ]))
        self.assertEqual(snapshot.items[0]["container_link_status"], "filled")
        self.assertEqual(snapshot.items[0]["container_source_ref"]["file"], "tracker.csv")
        self.assertIsNone(snapshot.items[1]["ledger_container_number"])
        self.assertEqual(snapshot.views()["by_invoice"]["count"], 1)
        contract_rows, _ = snapshot.scope("contract_number", "I-100")
        self.assertEqual([r["sku"] for r in contract_rows], ["0004"])

    def test_tracker_blank_keeps_exact_ledger_claim_without_writing(self):
        raw = ledger([{"contract_number": "K1", "loading_number": "G1",
                       "ledger_container_number": "ABCU1234567"}])
        snapshot = BusinessSnapshot(raw, tracker([{"contract_number": "K1",
                                                   "loading_number": "G1", "container_number": None}]))
        self.assertEqual(snapshot.items[0]["container_link_status"], "ledger_only")
        self.assertEqual(snapshot.scope_boxes(*snapshot.scope("contract_number", "K1")), ["ABCU1234567"])
        self.assertNotIn("container_link_status", raw.rows[0])


if __name__ == "__main__":
    unittest.main()
