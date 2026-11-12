"""snippets 子命令：S2 正文片段检索，以及用批量查询补齐所属论文的元数据。"""

import json
import unittest

from harness import S2, CliTestCase, Reply, fixture

QUERY = "transformers struggle with length generalization"
CORPUS_IDS = ["CorpusId:267658105", "CorpusId:281254238", "CorpusId:285659601"]
SNIPPET_URL = S2 + "snippet/search"
BATCH_URL = S2 + "paper/batch"


class SnippetsTest(CliTestCase):
    def test_snippets_carry_text_section_kind_score_and_enriched_paper_fields(self):
        self.net.add(SNIPPET_URL, fixture("s2_snippets_length.json"))
        self.net.add(BATCH_URL, fixture("s2_batch_length.json"))

        code, out, err = self.cli("snippets", QUERY)

        self.assertEqual((code, err), (0, ""))
        result = json.loads(out)
        self.assertEqual(list(result), ["source", "count", "results"])
        self.assertEqual((result["source"], result["count"]), ("s2", 3))
        title, abstract, body = result["results"]
        self.assertEqual(
            title,
            {
                "title": "Transformers Can Achieve Length Generalization But Not Robustly",
                "authors": ["Yongchao Zhou", "Uri Alon", "Xin-Yun Chen", "Xue-Zhi Wang", "Rishabh Agarwal", "Denny Zhou"],
                "year": 2024,
                "venue": "arXiv.org",
                "doi": "10.48550/arxiv.2402.09371",
                "arxiv_id": "2402.09371",
                "s2_id": "8f490b938586d8e1b892304dd5209b2295c93ed7",
                "dblp_key": "journals/corr/abs-2402-09371",
                "citation_counts": {"s2": 97},
                "text": "Transformers Can Achieve Length Generalization But Not Robustly",
                "kind": "title",
                "score": 0.8581359423274973,
            },
        )
        self.assertEqual((abstract["kind"], abstract["year"], abstract["venue"]), ("abstract", 2025, "International Conference on Learning Representations"))
        self.assertTrue(abstract["text"].startswith("We study the problem of length generalization (LG) in transformers"))
        self.assertNotIn("section", abstract)
        self.assertEqual((body["kind"], body["section"]), ("body", "Mechanistic interpretability"))
        self.assertEqual((body["s2_id"], body["citation_counts"]), ("f93dceea42de01239d8b2e3a9b612ff8cbe2904a", {"s2": 4}))
        self.assertTrue(body["text"].endswith("(Jelassi et al., 2023)."))

        search, batch = self.net.requests
        self.assertEqual((search.method, search.path), ("GET", "/graph/v1/snippet/search"))
        self.assertEqual(search.query["query"], QUERY)
        self.assertEqual(search.query["limit"], "20")
        self.assertEqual(search.query["fields"], "snippet.text,snippet.section,snippet.snippetKind")
        self.assertNotIn("year", search.query)
        self.assertEqual((batch.method, batch.path), ("POST", "/graph/v1/paper/batch"))
        self.assertEqual(json.loads(batch.body), {"ids": CORPUS_IDS})
        self.assertEqual(batch.headers["content-type"], "application/json")
        self.assertTrue({"paperId", "externalIds", "year", "venue", "citationCount"} <= set(batch.query["fields"].split(",")))

    def test_limit_and_year_are_passed_to_the_snippet_search(self):
        for year in ("2024", "2023-2025"):
            with self.subTest(year):
                self.net.add(SNIPPET_URL, fixture("s2_snippets_length.json"))
                self.net.add(BATCH_URL, fixture("s2_batch_length.json"))

                code, out, err = self.cli("snippets", QUERY, "--limit", "3", "--year", year)

                self.assertEqual(code, 0, err)
                search = self.net.requests[-2]
                self.assertEqual((search.query["limit"], search.query["year"]), ("3", year))

    def test_paper_missing_from_the_batch_lookup_keeps_the_snippet_fields(self):
        batch = json.loads(fixture("s2_batch_length.json"))
        batch[1] = None
        self.net.add(SNIPPET_URL, fixture("s2_snippets_length.json"))
        self.net.add(BATCH_URL, json.dumps(batch).encode())

        code, out, err = self.cli("snippets", QUERY)

        self.assertEqual((code, err), (0, ""))
        result = json.loads(out)
        self.assertNotIn("errors", result)
        first, missing, last = result["results"]
        self.assertEqual((first["year"], last["year"]), (2024, 2026))
        missing.pop("text")
        self.assertEqual(
            missing,
            {
                "title": "Quantitative Bounds for Length Generalization in Transformers",
                "authors": ["Zachary Izzo", "Eshaan Nichani", "J. Lee"],
                "s2_id": "CorpusId:281254238",
                "kind": "abstract",
                "score": 0.680378228912433,
            },
        )

    def test_each_paper_is_looked_up_once(self):
        snippets = json.loads(fixture("s2_snippets_length.json"))
        snippets["data"].append(snippets["data"][0])
        self.net.add(SNIPPET_URL, json.dumps(snippets).encode())
        self.net.add(BATCH_URL, fixture("s2_batch_length.json"))

        code, out, err = self.cli("snippets", QUERY)

        self.assertEqual((code, err), (0, ""))
        results = json.loads(out)["results"]
        self.assertEqual([r["s2_id"] for r in results][-1], "8f490b938586d8e1b892304dd5209b2295c93ed7")
        self.assertEqual(json.loads(self.net.requests[1].body), {"ids": CORPUS_IDS})

    def test_no_snippets_gives_empty_results_without_a_batch_lookup(self):
        self.net.add(SNIPPET_URL, fixture("s2_snippets_empty.json"))

        code, out, err = self.cli("snippets", QUERY, "--year", "2030")

        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {"source": "s2", "count": 0, "results": []})
        self.assertEqual(len(self.net.requests), 1)

    def test_batch_lookup_sends_at_most_500_ids_per_request(self):
        snippets = json.loads(fixture("s2_snippets_length.json"))
        item = snippets["data"][0]
        snippets["data"] = [{**item, "paper": {**item["paper"], "corpusId": str(n)}} for n in range(1, 502)]
        self.net.add(SNIPPET_URL, json.dumps(snippets).encode())
        self.net.add(BATCH_URL, json.dumps([None] * 500).encode(), b'[{"paperId": "1111111111111111111111111111111111111111"}]')

        code, out, err = self.cli("snippets", QUERY, "--limit", "501")

        self.assertEqual((code, err), (0, ""))
        results = json.loads(out)["results"]
        self.assertEqual((len(results), results[0]["s2_id"], results[-1]["s2_id"]), (501, "CorpusId:1", "1" * 40))
        self.assertEqual(results[-1]["title"], "Transformers Can Achieve Length Generalization But Not Robustly")  # 批量结果缺的字段保留
        first, second = (json.loads(r.body)["ids"] for r in self.net.requests[1:])
        self.assertEqual((len(first), first[0], second), (500, "CorpusId:1", ["CorpusId:501"]))

    def test_limit_above_the_snippet_search_cap_is_an_argument_error(self):
        code, out, err = self.cli("snippets", QUERY, "--limit", "1001")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("--limit", err)
        self.assertIn("1000", err)
        self.assertEqual(self.net.requests, [])


class SnippetsFailureTest(CliTestCase):
    def test_snippet_search_failure_is_an_error(self):
        cases = {
            "HTTP error": Reply(fixture("s2_403.json"), status=403),
            "2xx that is not a snippet list": b'{"error": "unexpected"}',
            "2xx with a malformed snippet": b'{"data": [{"score": 0.5, "paper": {"corpusId": "1"}}]}',
            "2xx with a malformed corpus id": b'{"data": [{"score": 0.5, "paper": {"corpusId": null}, "snippet": {"text": "t"}}]}',
        }
        for name, reply in cases.items():
            with self.subTest(name):
                self.net.add(SNIPPET_URL, reply)

                code, out, err = self.cli("snippets", QUERY)

                self.assertEqual((code, out), (1, ""))
                self.assertRegex(err, r"\Aerror: s2: [^\n]+\n\Z")
        self.assertTrue(all(r.path == "/graph/v1/snippet/search" for r in self.net.requests))


class SnippetsEnrichmentFailureTest(CliTestCase):
    def test_snippets_are_returned_with_errors_when_the_batch_lookup_fails(self):
        cases = {
            "rate limited": [Reply(fixture("s2_429.json"), status=429)] * 4,
            "2xx that is not a list": [b'{"error": "unexpected"}'],
            "list of the wrong length": [b"[null]"],
        }
        for name, replies in cases.items():
            with self.subTest(name):
                self.net.add(SNIPPET_URL, fixture("s2_snippets_length.json"))
                self.net.add(BATCH_URL, *replies)

                code, out, err = self.cli("snippets", QUERY)

                self.assertEqual(code, 0, err)
                self.assertRegex(err, r"\Awarning: [^\n]*s2[^\n]*\n\Z")
                result = json.loads(out)
                self.assertEqual(list(result), ["source", "count", "results", "errors"])
                self.assertEqual(list(result["errors"]), ["s2"])
                self.assertIn("补齐", result["errors"]["s2"])
                self.assertEqual(result["count"], 3)
                self.assertEqual(
                    result["results"][0],
                    {
                        "title": "Transformers Can Achieve Length Generalization But Not Robustly",
                        "authors": ["Yongchao Zhou", "Uri Alon", "Xin-Yun Chen", "Xue-Zhi Wang", "Rishabh Agarwal", "Denny Zhou"],
                        "s2_id": "CorpusId:267658105",
                        "text": "Transformers Can Achieve Length Generalization But Not Robustly",
                        "kind": "title",
                        "score": 0.8581359423274973,
                    },
                )
                self.assertEqual([r["s2_id"] for r in result["results"]], CORPUS_IDS)


if __name__ == "__main__":
    unittest.main()
