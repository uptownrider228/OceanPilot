"""The hand-labeled corpus checks the real importer/query engine independently of any LLM."""

from tempfile import TemporaryDirectory
import unittest

from data_query import QueryEngine
from evaluation.evaluate import cases, includes
from evaluation.fixtures import sources
from source_catalog import SourceCatalog


class OfflineCorpusTests(unittest.TestCase):
    def test_structured_answers_with_the_real_importer(self):
        with TemporaryDirectory() as directory:
            catalog = SourceCatalog(directory, feishu_enabled=False)
            data = cases()
            profiles = {key: sources(catalog, key) for key in {case["profile"] for case in data}}
            checked = 0
            for case in data:
                if case.get("external"):
                    continue  # External network is a separately graded live test.
                with self.subTest(case=case["id"]):
                    snapshot = profiles[case["profile"]].query_inventory()
                    engine = QueryEngine(snapshot["snapshot"], sources=snapshot["sources"],
                                         generation=snapshot["generation"], monitor_numbers=snapshot["monitor_numbers"])
                    action = getattr(engine, case["tool"])
                    args = case.get("args", {})
                    if case["tool"] == "aggregate_records" and args == {"metric": "distinct_count"}:
                        result = [action(**args, field=name) for name in ("contract_number", "invoice_number")]
                        self.assertTrue(all(includes(value, case["matches"]) for value in result), result)
                    else:
                        result = action(**args)
                        self.assertTrue(includes(result, case["matches"]), result)
                    checked += 1
            self.assertGreaterEqual(checked, 40)


if __name__ == "__main__":
    unittest.main()
