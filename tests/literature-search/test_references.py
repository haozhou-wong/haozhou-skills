"""references 子命令：S2 和 OpenAlex 的参考文献、翻页与分批补全。"""

import json
import unittest

from harness import OPENALEX, S2, CliTestCase, Reply, fixture


class ReferencesS2Test(CliTestCase):
    def test_defaults_to_s2_and_keeps_entries_without_a_paper_id(self):
        self.net.add(S2, fixture("s2_llama2_references.json"))

        code, out, err = self.cli("references", "2307.09288v2")

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(list(result), ["source", "count", "results"])
        self.assertEqual((result["source"], result["count"]), ("s2", 3))
        self.assertEqual(result["results"][0]["s2_id"], "0d3b64836fb307a4352e9b942dce0e9e1dd16458")
        self.assertEqual(
            result["results"][2],
            {
                "title": "Vicuna: An open-source chatbot impressing gpt-4 with 90%* chatgpt quality, March 2023",
                "year": 2023,
                "venue": "URL https://lmsys.org/blog/2023-03-30-vicuna/",
            },
        )
        (req,) = self.net.requests
        self.assertEqual(req.path, "/graph/v1/paper/arXiv:2307.09288/references")
        self.assertEqual((req.query["offset"], req.query["limit"]), ("0", "50"))
        self.assertNotIn("abstract", req.query["fields"].split(","))

    def test_abstract_flag_requests_abstracts(self):
        self.net.add(S2, fixture("s2_llama2_references_abstract.json"))

        code, out, err = self.cli("references", "arXiv:2307.09288", "--abstract", "--limit", "2")

        self.assertEqual(code, 0, err)
        self.assertIn("abstract", self.net.requests[0].query["fields"].split(","))
        record = json.loads(out)["results"][0]
        self.assertTrue(record["abstract"].startswith("Statistical measures for group fairness in machine learning"))

    def test_pages_of_1000_until_there_is_no_next_page(self):
        item = json.loads(fixture("s2_llama2_references.json"))["data"][0]
        first = json.dumps({"offset": 0, "next": 1000, "data": [item] * 1000}).encode()
        last = json.dumps({"offset": 1000, "data": [item] * 131}).encode()
        self.net.add(S2, first, last)

        code, out, err = self.cli("references", "arXiv:2307.09288", "--limit", "12000")

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["count"], 1131)
        windows = [(r.query["offset"], r.query["limit"]) for r in self.net.requests]
        self.assertEqual(windows, [("0", "1000"), ("1000", "1000")])


class ReferencesOpenAlexTest(CliTestCase):
    def references(self, *argv):
        code, out, err = self.cli("references", *argv)
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(list(result), ["source", "count", "total", "results"])
        self.assertEqual(result["source"], "openalex")
        return result

    def test_reference_ids_of_the_seed_are_filled_in_as_records(self):
        self.net.add(OPENALEX, fixture("openalex_llama2_refs_seed.json"), fixture("openalex_llama2_references.json"))

        result = self.references("arXiv:2307.09288", "--source", "openalex", "--limit", "3")

        self.assertEqual((result["count"], result["total"]), (3, 61))
        self.assertEqual(
            [(r["openalex_id"], r["title"]) for r in result["results"]],
            [
                ("W2493916176", "Enriching Word Vectors with Subword Information"),
                ("W2612431505", "TriviaQA: A Large Scale Distantly Supervised Challenge Dataset for Reading Comprehension"),
                ("W2736601468", "Proximal Policy Optimization Algorithms"),
            ],
        )
        self.assertNotIn("abstract", result["results"][0])
        seed, batch = self.net.requests
        self.assertEqual(seed.path, "/works/arXiv:2307.09288")
        self.assertEqual(seed.query["select"], "id,referenced_works")
        self.assertEqual(batch.query["filter"], "openalex:W2493916176|W2612431505|W2736601468")
        self.assertEqual(batch.query["per-page"], "3")
        self.assertNotIn("abstract_inverted_index", batch.query["select"].split(","))

    def test_seed_without_references_needs_no_batch(self):
        self.net.add(OPENALEX, fixture("openalex_bitnet_refs_seed.json"))

        result = self.references("W4392271821")

        self.assertEqual((result["count"], result["total"], result["results"]), (0, 0, []))
        self.assertEqual(len(self.net.requests), 1)

    def test_ids_are_filled_in_100_at_a_time(self):
        seed = {"id": "https://openalex.org/W1", "referenced_works": [f"https://openalex.org/W{i}" for i in range(1000, 1250)]}
        page = json.loads(fixture("openalex_llama2_references.json"))

        def batch(n):
            return json.dumps({**page, "meta": {**page["meta"], "count": n}, "results": (page["results"] * n)[:n]}).encode()

        self.net.add(OPENALEX, json.dumps(seed).encode(), batch(100), batch(50))

        result = self.references("W1", "--limit", "150")

        self.assertEqual((result["count"], result["total"]), (150, 250))
        filters = [r.query["filter"].split(":", 1)[1].split("|") for r in self.net.requests[1:]]
        self.assertEqual(filters, [[f"W{i}" for i in range(1000, 1100)], [f"W{i}" for i in range(1100, 1150)]])


class ReferencesErrorTest(CliTestCase):
    def test_usage_errors_exit_2_without_requests(self):
        cases = [
            ("2307.09288", "--year", "2023"),
            ("2307.09288", "--sort", "date"),
            ("W4384918448", "--source", "s2"),
            ("CorpusId:259950998", "--source", "openalex"),
            ("2307.09288", "--limit", "-1"),
        ]
        for argv in cases:
            with self.subTest(argv):
                code, out, err = self.cli("references", *argv)

                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("error:", err)
        self.assertEqual(self.net.requests, [])

    def test_2xx_that_is_not_a_reference_list_is_a_failure(self):
        seed = fixture("openalex_llama2_refs_seed.json")
        cases = [
            ("s2", [(S2, b"[]")], ()),
            ("s2", [(S2, b'{"offset": 0, "data": [{"citedPaper": "Attention Is All You Need"}]}')], ()),
            ("openalex", [(OPENALEX, b'{"id": "https://openalex.org/W4384918448", "referenced_works": "W1"}')], ("--source", "openalex")),
            ("openalex", [(OPENALEX, seed), (OPENALEX, b'{"meta": {"count": 1}, "results": {}}')], ("--source", "openalex")),
        ]
        for source, replies, argv in cases:
            with self.subTest(replies[-1][1]):
                for prefix, body in replies:
                    self.net.add(prefix, body)

                code, out, err = self.cli("references", "arXiv:2307.09288", *argv)

                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertRegex(err, rf"\Aerror: {source}: [^\n]+\n\Z")

    def test_default_source_failure_does_not_fall_back_to_openalex(self):
        self.net.add(S2, Reply(fixture("s2_404.json"), status=404))

        code, out, err = self.cli("references", "arXiv:2399.99999")

        self.assertEqual(code, 1)
        self.assertRegex(err, r"\Aerror: s2: [^\n]*404[^\n]*\n\Z")
        self.assertEqual(len(self.net.requests), 1)


if __name__ == "__main__":
    unittest.main()
