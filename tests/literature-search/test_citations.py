"""citations 子命令：OpenAlex 和 S2 的施引文献、翻页、过滤与排序。"""

import json
import os
import unittest

from harness import OPENALEX, S2, CliTestCase, Reply, fixture

FINANCE_SURVEY = {
    "title": "A Survey of Large Language Models for Financial Applications: Progress, Prospects and Challenges",
    "authors": ["Yuqi Nie", "Yaxuan Kong", "Xiaowen Dong", "John M. Mulvey", "H. Vincent Poor", "Qingsong Wen", "Stefan Zohren"],
    "year": 2024,
    "doi": "10.48550/arxiv.2406.11903",
    "arxiv_id": "2406.11903",
    "openalex_id": "W4399836596",
    "citation_counts": {"openalex": 301},
}


class CitationsOpenAlexTest(CliTestCase):
    def test_arxiv_id_is_resolved_to_an_openalex_id_before_filtering(self):
        self.net.add(OPENALEX, fixture("openalex_bitnet_id.json"), fixture("openalex_bitnet_citations.json"))

        code, out, err = self.cli("citations", "arXiv:2402.17764v1")

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(list(result), ["source", "count", "total", "results"])
        self.assertEqual((result["source"], result["count"], result["total"]), ("openalex", 2, 266))
        self.assertEqual(result["results"][0], FINANCE_SURVEY)
        self.assertNotIn("abstract", result["results"][1])
        lookup, page = self.net.requests
        self.assertEqual(lookup.path, "/works/arXiv:2402.17764")
        self.assertEqual(page.path, "/works")
        self.assertEqual(page.query["filter"], "cites:W4392271821")
        self.assertEqual(page.query["sort"], "cited_by_count:desc")
        self.assertEqual(page.query["per-page"], "50")
        self.assertEqual(page.query["page"], "1")
        self.assertNotIn("abstract_inverted_index", page.query["select"].split(","))

    def test_openalex_id_is_filtered_on_directly(self):
        self.net.add(OPENALEX, fixture("openalex_bitnet_citations.json"))

        code, out, err = self.cli("citations", "https://openalex.org/W4392271821")

        self.assertEqual(code, 0, err)
        (page,) = self.net.requests
        self.assertEqual(page.query["filter"], "cites:W4392271821")

    def test_year_and_sort(self):
        cases = [
            (("--year", "2024"), "cites:W4392271821,publication_year:2024", "cited_by_count:desc"),
            (("--year", "2024-2025", "--sort", "date"), "cites:W4392271821,publication_year:2024-2025", "publication_date:desc"),
            (("--sort", "citations"), "cites:W4392271821", "cited_by_count:desc"),
        ]
        for argv, filters, sort in cases:
            with self.subTest(argv):
                self.net.add(OPENALEX, fixture("openalex_bitnet_citations.json"))

                code, out, err = self.cli("citations", "W4392271821", *argv)

                self.assertEqual(code, 0, err)
                self.assertEqual(self.net.requests[-1].query["filter"], filters)
                self.assertEqual(self.net.requests[-1].query["sort"], sort)

    def test_abstract_is_requested_and_restored_with_the_flag(self):
        self.net.add(OPENALEX, fixture("openalex_bitnet_citations_abstract.json"))

        code, out, err = self.cli("citations", "W4392271821", "--abstract")

        self.assertEqual(code, 0, err)
        self.assertIn("abstract_inverted_index", self.net.requests[0].query["select"].split(","))
        abstract = json.loads(out)["results"][0]["abstract"]
        self.assertTrue(abstract.startswith("Recent advances in large language models (LLMs) have unlocked novel opportunities for"))
        self.assertTrue(abstract.endswith(" of LLMs in the financial sector."))


def openalex_page(n, count, next_cursor=None):
    """用真实样例里的记录拼出 n 条结果的一页。给出 next_cursor 时按游标翻页的响应拼。"""
    name = "openalex_bitnet_citations_cursor.json" if next_cursor is not None else "openalex_bitnet_citations.json"
    body = json.loads(fixture(name))
    body["meta"]["count"] = count
    if next_cursor is not None:
        body["meta"]["next_cursor"] = next_cursor or None
    body["results"] = (body["results"] * n)[:n]
    return json.dumps(body).encode()


class CitationsOpenAlexPagingTest(CliTestCase):
    def citations(self, *argv):
        code, out, err = self.cli("citations", "W4392271821", *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_pages_of_200_until_the_limit_is_reached(self):
        self.net.add(OPENALEX, openalex_page(200, 470), openalex_page(200, 470), openalex_page(200, 470))

        result = self.citations("--limit", "450")

        self.assertEqual((result["count"], result["total"]), (450, 470))
        self.assertEqual([(r.query["page"], r.query["per-page"]) for r in self.net.requests], [("1", "200"), ("2", "200"), ("3", "200")])

    def test_stops_when_results_run_out(self):
        self.net.add(OPENALEX, openalex_page(200, 400), openalex_page(200, 400))

        result = self.citations("--limit", "1000")

        self.assertEqual((result["count"], result["total"]), (400, 400))
        self.assertEqual(len(self.net.requests), 2)

    def test_limit_beyond_10000_without_a_key_pages_by_number(self):
        # OpenAlex 不带 key 时游标翻到第二页返回 401
        self.net.add(OPENALEX, openalex_page(200, 470), openalex_page(200, 470), openalex_page(70, 470))

        result = self.citations("--limit", "20000")

        self.assertEqual((result["count"], result["total"]), (470, 470))
        self.assertEqual([r.query["page"] for r in self.net.requests], ["1", "2", "3"])
        self.assertNotIn("cursor", self.net.requests[0].query)

    def test_more_than_10000_results_without_a_key_fail_after_the_first_page(self):
        self.net.add(OPENALEX, openalex_page(200, 15000))

        code, out, err = self.cli("citations", "W4392271821", "--limit", "20000")

        self.assertEqual((code, out), (1, ""))
        self.assertRegex(err, r"\Aerror: openalex: [^\n]*10000[^\n]*OPENALEX_API_KEY[^\n]*\n\Z")
        self.assertIn(".env", err)
        self.assertEqual(len(self.net.requests), 1)

    def test_limit_beyond_10000_with_a_key_pages_by_cursor(self):
        os.environ["OPENALEX_API_KEY"] = "openalex-secret-value"
        self.net.add(OPENALEX, openalex_page(200, 270, next_cursor="abc"), openalex_page(70, 270, next_cursor=""))

        result = self.citations("--limit", "10001")

        self.assertEqual((result["count"], result["total"]), (270, 270))
        first, second = self.net.requests
        self.assertEqual((first.query["cursor"], first.query["per-page"]), ("*", "200"))
        self.assertEqual(second.query["cursor"], "abc")
        self.assertNotIn("page", first.query)


class CitationsS2Test(CliTestCase):
    def test_source_s2_uses_the_citations_endpoint_without_total(self):
        self.net.add(S2, fixture("s2_bitnet_citations.json"))

        code, out, err = self.cli("citations", "2402.17764", "--source", "s2", "--year", "2024-2025", "--limit", "2")

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(list(result), ["source", "count", "results"])
        self.assertEqual((result["source"], result["count"]), ("s2", 2))
        self.assertEqual(
            result["results"][0],
            {
                "title": "Reservoir Computing inspired Matrix Multiplication-free Language Model",
                "authors": ["Takumi Shiratsuchi", "Yuichiro Tanaka", "H. Tamukoh"],
                "year": 2025,
                "venue": "arXiv.org",
                "doi": "10.48550/arxiv.2512.23145",
                "arxiv_id": "2512.23145",
                "s2_id": "2ae23c806c02e2eb652ec2087b0e104e296432d1",
                "dblp_key": "journals/corr/abs-2512-23145",
                "citation_counts": {"s2": 0},
            },
        )
        (req,) = self.net.requests
        self.assertEqual(req.path, "/graph/v1/paper/arXiv:2402.17764/citations")
        self.assertEqual(req.query["publicationDateOrYear"], "2024:2025")
        self.assertEqual((req.query["offset"], req.query["limit"]), ("0", "2"))
        self.assertNotIn("abstract", req.query["fields"].split(","))

    def test_s2_id_goes_to_s2(self):
        self.net.add(S2, fixture("s2_bitnet_citations.json"))

        code, out, err = self.cli("citations", "CorpusId:268091268", "--limit", "2")

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["source"], "s2")
        self.assertEqual(self.net.requests[0].path, "/graph/v1/paper/CorpusId:268091268/citations")
        self.assertNotIn("publicationDateOrYear", self.net.requests[0].query)


def s2_page(n, next_offset=None):
    """用真实样例里的一条施引文献拼出 n 条结果的一页。next_offset 为 None 表示没有下一页。"""
    body = json.loads(fixture("s2_bitnet_citations.json"))
    page = {"offset": 0, "data": body["data"][:1] * n}
    if next_offset is not None:
        page["next"] = next_offset
    return json.dumps(page).encode()


class CitationsS2PagingTest(CliTestCase):
    def run_with_limit(self, limit):
        return self.cli("citations", "CorpusId:268091268", "--limit", str(limit))

    def windows(self):
        return [(int(r.query["offset"]), int(r.query["limit"])) for r in self.net.requests]

    def test_pages_of_1000_until_the_limit_is_reached(self):
        self.net.add(S2, s2_page(1000, 1000), s2_page(500, 1500))

        code, out, err = self.run_with_limit(1500)

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["count"], 1500)
        self.assertEqual(self.windows(), [(0, 1000), (1000, 500)])

    def test_stops_when_there_is_no_next_page(self):
        self.net.add(S2, s2_page(1000, 1000), s2_page(200))

        code, out, err = self.run_with_limit(3000)

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["count"], 1200)
        self.assertEqual(len(self.net.requests), 2)

    def test_offset_plus_limit_stays_below_10000(self):
        self.net.add(S2, *[s2_page(1000, 1000 * (i + 1)) for i in range(9)], s2_page(999, 9999))

        code, out, err = self.run_with_limit(9999)

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["count"], 9999)
        self.assertEqual(self.windows()[-1], (9000, 999))

    def test_large_limit_is_fine_when_results_run_out_first(self):
        self.net.add(S2, s2_page(2))

        code, out, err = self.run_with_limit(20000)

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["count"], 2)

    def test_results_beyond_the_hard_limit_fail(self):
        self.net.add(S2, *[s2_page(1000, 1000 * (i + 1)) for i in range(9)], s2_page(999, 9999))

        code, out, err = self.run_with_limit(20000)

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertRegex(err, r"\Aerror: s2: [^\n]*10000[^\n]*\n\Z")
        self.assertEqual(self.windows()[-1], (9000, 999))


class CitationsErrorTest(CliTestCase):
    def test_usage_errors_exit_2_without_requests(self):
        cases = [
            ("2402.17764", "--source", "s2", "--sort", "date"),
            ("CorpusId:268091268", "--sort", "citations"),
            ("CorpusId:268091268", "--source", "openalex"),
            ("W4392271821", "--source", "s2"),
            ("2402.17764", "--source", "arxiv"),
            ("2402.17764", "--limit", "0"),
            ("2402.17764", "--limit", "many"),
            ("2402.17764", "--year", "24"),
            ("2402.17764", "--year", "2023-"),
            ("2402.17764", "--year", "2025-2023"),
        ]
        for argv in cases:
            with self.subTest(argv):
                code, out, err = self.cli("citations", *argv)

                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("error:", err)
        self.assertEqual(self.net.requests, [])

    def test_default_source_failure_does_not_fall_back_to_s2(self):
        self.net.add(OPENALEX, Reply(fixture("openalex_404.html"), status=404))

        code, out, err = self.cli("citations", "arXiv:2399.99999")

        self.assertEqual(code, 1)
        self.assertRegex(err, r"\Aerror: openalex: [^\n]*404[^\n]*\n\Z")
        self.assertEqual(len(self.net.requests), 1)


if __name__ == "__main__":
    unittest.main()
