import json
import unittest

from agent_evidence import EvidenceCatalog, ViewSelection
from agent_response import model_receipt, prepare_draft, trailing_object


def slot(receipt, label):
    return next("[[" + fact["ref"] + "]]" for fact in receipt["facts"] if fact["label"] == label)


def draft(evidence, raw, receipts=(), prompt="query", language="en"):
    return prepare_draft(raw, evidence, receipts, prompt, language=language, clean=lambda value: value)


class EvidenceCatalogTest(unittest.TestCase):
    def test_scoped_distinct_count_preserves_filter_and_exact_atoms(self):
        catalog = EvidenceCatalog()
        scope = {"filters": [{"field": "store", "op": "eq", "value": "Example Shop"}]}
        receipt = catalog.add("aggregate_records", scope, {
            "data_status": "ok", "scope": "all", "matched_rows": 84, "field": "container_number",
            "metric": "distinct_count", "value": 1, "values": ["ABCD1234567"],
        })
        count = slot(receipt, "distinct_count.container_number")
        box = slot(receipt, "container_number.value[1]")
        self.assertEqual(draft(catalog, "One box: " + box, [receipt]).text, ("One box: ABCD1234567",))
        self.assertEqual(draft(catalog, "This store has " + count + " box.", [receipt]).text, ("This store has 1 box.",))
        self.assertEqual(receipt["filters"], scope["filters"])

    def test_missing_mapped_field_and_empty_mapped_field_remain_distinct(self):
        catalog = EvidenceCatalog()
        receipt = catalog.add("query_records", {}, {
            "data_status": "ok", "matched_rows": 2,
            "projection": ["container_number", "sku", "booking_number"],
            "records": [{"sku": "00017", "container_number": None}],
            "field_status": {"sku": "available", "container_number": "field_empty", "booking_number": "field_missing"},
        })
        answer = draft(catalog, "SKU " + slot(receipt, "row[1].sku") + "；" +
                       slot(receipt, "field_status.container_number"), [receipt], language="zh").text[0]
        self.assertIn("00017", answer)
        self.assertIn("已映射，但没有可用值", answer)
        self.assertEqual(receipt["field_status"]["booking_number"], "field_missing")

    def test_quantity_fact_remains_unit_specific(self):
        catalog = EvidenceCatalog()
        receipt = catalog.add("aggregate_records", {}, {
            "data_status": "ok", "field": "quantity", "metric": "sum",
            "quantity_by_unit": {"箱": "12.50", "件": "23"},
        })
        answer = draft(catalog, f"{slot(receipt, 'quantity.quantity_by_unit.箱')}，"
                       f"{slot(receipt, 'quantity.quantity_by_unit.件')}。", [receipt], language="zh")
        self.assertEqual(answer.text, ("12.50 箱，23 件。",))

    def test_views_are_allowlisted_and_unknown_view_does_not_discard_answer(self):
        catalog = EvidenceCatalog()
        receipt = catalog.add("query_records", {"filters": [{"field": "sku", "op": "eq", "value": "009"}]}, {
            "data_status": "ok", "projection": ["sku", "product_name"],
            "records": [{"sku": "009", "product_name": "Steel Cover"}], "has_product_view": True,
        })
        payload = {"answer": "商品明细如下。", "views": [
            {"result_id": "r1", "type": "ais"}, {"result_id": "r1", "type": "products"},
            {"result_id": "r9", "type": "products"},
        ]}
        result = draft(catalog, json.dumps(payload), [receipt])
        self.assertEqual(result.text, ("商品明细如下。",))
        self.assertEqual(result.suggestions, (ViewSelection("r1", ("products",)),))

    def test_broad_read_cannot_bind_to_a_narrow_view(self):
        catalog = EvidenceCatalog()
        receipt = catalog.add("query_records", {}, {
            "data_status": "ok", "projection": ["sku"], "records": [{"sku": "NORTH"}, {"sku": "DECOY"}],
            "has_product_view": True,
        })
        chosen = {"answer": "The requested details.", "views": [{"result_id": "r1", "type": "products"}]}
        self.assertEqual(draft(catalog, json.dumps(chosen), [receipt], "Show products for North.").suggestions, ())
        chosen["views"][0].update(scope="unfiltered", request_quote="all product rows")
        answer = draft(catalog, json.dumps(chosen), [receipt], "Show all product rows.")
        self.assertEqual(answer.suggestions, (ViewSelection("r1", ("products",)),))

    def test_map_appears_only_with_genuine_position_or_route(self):
        catalog = EvidenceCatalog()
        receipt = catalog.add("track_associated_vessel", {}, {
            "data_status": "ok", "vessel": {"name": "Example Vessel"},
            "sandbox_query_number": "ZZZZ0000000", "source": "Safecube Sandbox", "simulated": True,
        }, {"shipments": {"ZZZZ0000000": {
            "ais_position": {"latitude": -3.1, "longitude": 179.3, "source": "AIS"},
        }}})
        self.assertIn("ais", receipt["supports_views"])
        self.assertTrue(receipt["simulated"])

    def test_conflict_provenance_private_labels_resolve_locally_only(self):
        catalog = EvidenceCatalog()
        receipt = catalog.add("reconcile_records", {}, {"data_status": "ok", "counts": {"conflict": 1},
            "issues_total": 1, "issues": [{"status": "conflict", "field": "container_number",
                "ledger_value": "ABCD1234567", "tracker_value": "WXYZ1234567",
                "ledger": {"file": "/business/confidential.xlsx", "sheet": "Private", "row": 17}}]})
        self.assertNotIn("confidential", json.dumps(receipt))
        self.assertNotIn("Private", json.dumps(receipt))
        answer = draft(catalog, "文件：" + slot(receipt, "issue[1].ledger.file"), [receipt], language="zh")
        self.assertEqual(answer.text, ("文件：confidential.xlsx",))
        self.assertNotIn("confidential.xlsx", str(model_receipt(receipt)))

    def test_source_labels_require_reference_and_unknown_reference_marks_only_one_paragraph(self):
        catalog = EvidenceCatalog()
        receipt = catalog.add("inspect_data_sources", {}, {"data_status": "ok", "sources": [{
            "source_id": "94fe2-7ac", "purpose": "tracker", "kind": "xlsx", "name": "customer.xlsx",
            "sheet_name": "Private sheet", "status": "available", "available_fields": ["container_number"],
            "mapped_fields": ["container_number", "eta"], "empty_fields": ["eta"], "record_count": 2,
        }]})
        self.assertNotIn("customer.xlsx", json.dumps(receipt))
        self.assertEqual(receipt["sources"][0]["empty_fields"], ["eta"])
        answer = draft(catalog, "Loaded " + slot(receipt, "source[1].name") + ".\n\nThen [[f9000]].", [receipt])
        self.assertEqual(answer.text[0], "Loaded customer.xlsx.")
        self.assertEqual(answer.unsupported, {1})

    def test_public_explanation_is_not_a_numeric_fact_claim(self):
        catalog = EvidenceCatalog()
        answer = draft(catalog, "40HQ is a 40-foot high-cube container, often with an extra foot of height.")
        self.assertFalse(answer.unsupported)
        self.assertIn("40-foot", answer.text[0])

    def test_bounded_facts_do_not_include_private_rows_or_urls(self):
        catalog = EvidenceCatalog()
        fields = ["sku", "product_name", "note", "quantity", "contract_number", "invoice_number", "unit", "store"]
        receipt = catalog.add("query_records", {}, {"data_status": "ok", "projection": fields, "records": [
            {"sku": f"sku{x}", "product_name": "example", "note": "https://private.invalid",
             "quantity": x, "contract_number": "contract", "invoice_number": "invoice", "unit": "units", "store": "example"}
            for x in range(100)
        ]})
        self.assertLessEqual(len(receipt["facts"]), 88)
        self.assertTrue(receipt["facts_truncated"])
        self.assertNotIn("private.invalid", json.dumps(receipt))

    def test_json_optional_envelope_is_usable_but_plain_answer_is_normal(self):
        self.assertEqual(trailing_object('prelude\n```json\n{"answer":"ok"}\n```', "answer"), {"answer": "ok"})
        self.assertIsNone(trailing_object('{"answer":"A","answer":"B"}', "answer"))
        self.assertIsNone(trailing_object("Natural prose", "answer"))


if __name__ == "__main__":
    unittest.main()
