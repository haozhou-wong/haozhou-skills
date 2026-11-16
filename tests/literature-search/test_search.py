"""search 子命令：四个数据源的检索、合并去重、轮流取结果与部分失败。"""

import json
import threading
import unittest

from harness import ARXIV, DBLP, OPENALEX, S2, CliTestCase, Reply, fixture

QUERY = "attention is all you need"
ARXIV_QUERY = 'all:"attention" AND all:"all" AND all:"you" AND all:"need"'
ATTENTION_ABSTRACT_START = "The dominant sequence transduction models are based on complex recurrent"
ATTENTION_ABSTRACT_END = "English constituency parsing both with large and limited training data."


def without_next(name):
    """真实 S2 样例去掉 next，当作最后一页。样例录制时 limit 为 3，还有下一页。"""
    body = json.loads(fixture(name))
    del body["next"]
    return json.dumps(body).encode()


S2_SEARCH = without_next("s2_search_attention.json")


class SearchS2Test(CliTestCase):
    def test_s2_records_carry_abstracts_and_sources(self):
        self.net.add(S2, S2_SEARCH)

        code, out, err = self.cli("search", QUERY, "--source", "s2")

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(list(result), ["count", "results"])
        self.assertEqual(result["count"], 3)
        first = result["results"][0]
        self.assertTrue(first.pop("abstract").startswith(ATTENTION_ABSTRACT_START))
        self.assertEqual(
            first,
            {
                "title": "Attention is All you Need",
                "authors": ["Ashish Vaswani", "Noam Shazeer", "N. Parmar", "J. Uszkoreit", "L. Jones", "Aidan N. Gomez", "Lukasz Kaiser", "I. Polosukhin"],
                "year": 2017,
                "venue": "Neural Information Processing Systems",
                "doi": "10.48550/arxiv.1706.03762",
                "arxiv_id": "1706.03762",
                "s2_id": "204e3073870fae3d05bcbc2f6a8e263d9b72e776",
                "dblp_key": "journals/corr/VaswaniSPUJGKP17",
                "citation_counts": {"s2": 202489},
                "sources": ["s2"],
            },
        )
        (req,) = self.net.requests
        self.assertEqual(req.path, "/graph/v1/paper/search")
        self.assertEqual(req.query["query"], QUERY)
        self.assertEqual((req.query["offset"], req.query["limit"]), ("0", "20"))
        self.assertIn("abstract", req.query["fields"].split(","))
        self.assertNotIn("year", req.query)

    def test_year_is_passed_as_the_year_parameter(self):
        for year in ("2017", "2016-2018"):
            with self.subTest(year):
                self.net.add(S2, S2_SEARCH)

                code, out, err = self.cli("search", QUERY, "--source", "s2", "--year", year)

                self.assertEqual(code, 0, err)
                self.assertEqual(self.net.requests[-1].query["year"], year)


class SearchOpenAlexTest(CliTestCase):
    def test_openalex_records_carry_restored_abstracts(self):
        self.net.add(OPENALEX, fixture("openalex_search_attention.json"))

        code, out, err = self.cli("search", QUERY, "--source", "openalex", "--year", "2017")

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(list(result), ["count", "results"])
        self.assertEqual(result["count"], 3)
        first = result["results"][0]
        abstract = first.pop("abstract")
        self.assertTrue(abstract.startswith(ATTENTION_ABSTRACT_START))
        self.assertTrue(abstract.endswith(ATTENTION_ABSTRACT_END))
        self.assertEqual(
            first,
            {
                "title": "Attention Is All You Need",
                "authors": ["Ashish Vaswani", "Noam Shazeer", "Niki Parmar", "Jakob Uszkoreit", "Llion Jones", "Aidan N. Gomez", "Łukasz Kaiser", "Illia Polosukhin"],
                "year": 2017,
                "venue": "arXiv (Cornell University)",
                "doi": "10.48550/arxiv.1706.03762",
                "arxiv_id": "1706.03762",
                "openalex_id": "W2626778328",
                "citation_counts": {"openalex": 136165},
                "sources": ["openalex"],
            },
        )
        (req,) = self.net.requests
        self.assertEqual(req.path, "/works")
        self.assertEqual(req.query["search"], QUERY)
        self.assertEqual(req.query["filter"], "publication_year:2017")
        self.assertEqual((req.query["per-page"], req.query["page"]), ("20", "1"))
        self.assertIn("abstract_inverted_index", req.query["select"].split(","))

    def test_year_range_and_no_year(self):
        self.net.add(OPENALEX, fixture("openalex_search_attention.json"))

        code, out, err = self.cli("search", QUERY, "--source", "openalex", "--year", "2016-2018")

        self.assertEqual(code, 0, err)
        self.assertEqual(self.net.requests[0].query["filter"], "publication_year:2016-2018")
        self.net.add(OPENALEX, fixture("openalex_search_attention.json"))

        code, out, err = self.cli("search", QUERY, "--source", "openalex")

        self.assertEqual(code, 0, err)
        self.assertNotIn("filter", self.net.requests[1].query)


class SearchDblpTest(CliTestCase):
    def test_dblp_records_accept_one_or_many_authors_and_unescape_titles(self):
        self.net.add(DBLP, fixture("dblp_search_shannon.json"))

        code, out, err = self.cli("search", "a mathematical theory of communication shannon", "--source", "dblp")

        self.assertEqual(code, 0, err)
        self.assertEqual(
            json.loads(out),
            {
                "count": 2,
                "results": [
                    {
                        "title": "The \"bonn connection\" and its consequences: Paul Menzerath and Werner Meyer-Eppler's reunification of "
                        "phonetics and phonology and the emergence of a new phonetic speech science based on Shannon's mathematical theory of communication",
                        "authors": ["Hans G. Tillmann", "Jessica Siddins"],
                        "year": 2015,
                        "venue": "HSCR@INTERSPEECH",
                        "dblp_key": "conf/interspeech/TillmannS15",
                        "sources": ["dblp"],
                    },
                    {
                        "title": "Calculating the information content of an information process for a domain expert using "
                        "Shannon's mathematical theory of communication: a preliminary analysis",
                        "authors": ["C. Cole"],
                        "year": 1997,
                        "venue": "Inf. Process. Manag.",
                        "doi": "10.1016/s0306-4573(97)00038-1",
                        "dblp_key": "journals/ipm/Cole97b",
                        "sources": ["dblp"],
                    },
                ],
            },
        )
        (req,) = self.net.requests
        self.assertEqual(req.path, "/search/publ/api")
        self.assertEqual(
            req.query,
            {"q": "a mathematical theory of communication shannon", "format": "json", "h": "20", "f": "0", "c": "0", "app": "literature-search"},
        )

    def test_corr_record_gets_its_arxiv_id_from_the_datacite_doi(self):
        self.net.add(DBLP, fixture("dblp_search_obrien.json"))

        code, out, err = self.cli("search", "O'Brien neural", "--source", "dblp")

        self.assertEqual(code, 0, err)
        self.assertEqual(
            json.loads(out)["results"],
            [
                {
                    "title": "Compiling ONNX Neural Network Models Using MLIR",
                    # 作者名里的 HTML 实体还原，同名作者的编号（Tong Chen 0001）去掉
                    "authors": ["Tung D. Le", "Gheorghe-Teodor Bercea", "Tong Chen", "Alexandre E. Eichenberger", "Haruki Imai", "Tian Jin", "Kiyokuni Kawachiya", "Yasushi Negishi", "Kevin O'Brien"],
                    "year": 2020,
                    "venue": "CoRR",
                    "doi": "10.48550/arxiv.2008.08272",
                    "arxiv_id": "2008.08272",
                    "dblp_key": "journals/corr/abs-2008-08272",
                    "sources": ["dblp"],
                }
            ],
        )

    def test_year_range_is_expanded_into_alternatives(self):
        cases = [("2017", "year:2017:"), ("2016-2018", "year:2016:|year:2017:|year:2018:")]
        for year, facet in cases:
            with self.subTest(year):
                self.net.add(DBLP, fixture("dblp_search_attention.json"))

                code, out, err = self.cli("search", QUERY, "--source", "dblp", "--year", year)

                self.assertEqual(code, 0, err)
                self.assertEqual(self.net.requests[-1].query["q"], f"{QUERY} {facet}")


class SearchArxivTest(CliTestCase):
    def test_arxiv_records_are_parsed_from_atom(self):
        self.net.add(ARXIV, fixture("arxiv_search_attention.xml"))

        code, out, err = self.cli("search", QUERY, "--source", "arxiv")

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["count"], 3)
        first = result["results"][0]
        abstract = first.pop("abstract")
        self.assertTrue(abstract.startswith(ATTENTION_ABSTRACT_START))
        self.assertTrue(abstract.endswith(ATTENTION_ABSTRACT_END))
        self.assertEqual(
            first,
            {
                "title": "Attention Is All You Need",
                "authors": ["Ashish Vaswani", "Noam Shazeer", "Niki Parmar", "Jakob Uszkoreit", "Llion Jones", "Aidan N. Gomez", "Lukasz Kaiser", "Illia Polosukhin"],
                "year": 2017,
                "venue": "arXiv",
                "arxiv_id": "1706.03762",
                "sources": ["arxiv"],
            },
        )
        self.assertEqual(result["results"][1]["arxiv_id"], "1709.05011")
        self.assertEqual(result["results"][2]["doi"], "10.1103/physreva.96.052118")
        (req,) = self.net.requests
        self.assertEqual(req.path, "/api/query")
        self.assertEqual(req.query, {"search_query": ARXIV_QUERY, "start": "0", "max_results": "20"})

    def test_terms_are_quoted_and_joined_with_and_without_stopwords(self):
        # 原样传入时 arXiv 逐词取“或”，排在前面的结果常与检索词无关。停用词不建索引，参与 AND 会让结果几乎为零
        cases = [
            ("speculative decoding for large language models", 'all:"speculative" AND all:"decoding" AND all:"large" AND all:"language" AND all:"models"'),
            ('BERT: "pre-training" OR fine-tuning', 'all:"BERT:" AND all:"pre-training" AND all:"fine-tuning"'),
            ("Don't stop pretraining - ti:x", 'all:"Don\'t" AND all:"stop" AND all:"pretraining" AND all:"ti:x"'),
            ("to be or not to be", "to be or not to be"),
        ]
        for query, expected in cases:
            with self.subTest(query):
                self.net.add(ARXIV, fixture("arxiv_search_empty.xml"))

                code, out, err = self.cli("search", query, "--source", "arxiv")

                self.assertEqual(code, 0, err)
                self.assertEqual(self.net.requests[-1].query["search_query"], expected)

    def test_year_wraps_the_query_in_parentheses_and_ands_a_date_range(self):
        cases = [("2017", "201701010000 TO 201712312359"), ("2016-2018", "201601010000 TO 201812312359")]
        for year, dates in cases:
            with self.subTest(year):
                self.net.add(ARXIV, fixture("arxiv_search_attention.xml"))

                code, out, err = self.cli("search", QUERY, "--source", "arxiv", "--year", year)

                self.assertEqual(code, 0, err)
                req = self.net.requests[-1]
                self.assertEqual(req.query["search_query"], f"({ARXIV_QUERY}) AND submittedDate:[{dates}]")
                self.assertIn("%5B", req.url)
                self.assertIn("%5D", req.url)


class SearchMergeTest(CliTestCase):
    def add_all_sources(self):
        self.net.add(S2, S2_SEARCH)
        self.net.add(OPENALEX, fixture("openalex_search_attention.json"))
        self.net.add(DBLP, fixture("dblp_search_attention.json"))
        self.net.add(ARXIV, fixture("arxiv_search_attention.xml"))

    def test_same_paper_from_four_sources_becomes_one_record(self):
        self.add_all_sources()

        code, out, err = self.cli("search", QUERY, "--year", "2017")

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(list(result), ["count", "results"])
        first = result["results"][0]
        self.assertTrue(first.pop("abstract").startswith(ATTENTION_ABSTRACT_START))
        self.assertEqual(
            first,
            {
                "title": "Attention is All you Need",
                "authors": ["Ashish Vaswani", "Noam Shazeer", "N. Parmar", "J. Uszkoreit", "L. Jones", "Aidan N. Gomez", "Lukasz Kaiser", "I. Polosukhin"],
                "year": 2017,
                "venue": "NIPS",
                "doi": "10.48550/arxiv.1706.03762",
                "arxiv_id": "1706.03762",
                "s2_id": "204e3073870fae3d05bcbc2f6a8e263d9b72e776",
                "openalex_id": "W2626778328",
                "dblp_key": "journals/corr/VaswaniSPUJGKP17",
                "citation_counts": {"s2": 202489, "openalex": 136165},
                "sources": ["s2", "openalex", "dblp", "arxiv"],
            },
        )
        self.assertEqual(sorted(r.path for r in self.net.requests), ["/api/query", "/graph/v1/paper/search", "/search/publ/api", "/works"])

    def test_results_are_taken_in_turn_by_each_source_rank(self):
        self.add_all_sources()

        code, out, err = self.cli("search", QUERY, "--year", "2017")

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["count"], 7)
        self.assertEqual(
            [(r["title"], r["sources"]) for r in result["results"]],
            [
                ("Attention is All you Need", ["s2", "openalex", "dblp", "arxiv"]),
                ("CNN Is All You Need", ["openalex"]),
                ("ImageNet Training in Minutes", ["arxiv"]),
                ("“Your Father Knows that You Need All of This”: Divine Fatherhood as Socio-Ethical Impetus in Q’s Formative Stratum", ["s2"]),
                ("Changing What You See by Changing What You Know: The Role of Attention", ["openalex"]),
                ("Fundamental precision limit of a Mach-Zehnder interferometric sensor when one of the inputs is the vacuum", ["arxiv"]),
                ("You can track but not detect: How attention alters change-detection rates in MOT", ["s2"]),
            ],
        )

    def test_limit_caps_the_merged_results_and_each_source_request(self):
        self.add_all_sources()

        code, out, err = self.cli("search", QUERY, "--year", "2017", "--limit", "3")

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["count"], 3)
        self.assertEqual([r["title"] for r in result["results"]], ["Attention is All you Need", "CNN Is All You Need", "ImageNet Training in Minutes"])
        sizes = {r.path: r.query.get("limit") or r.query.get("per-page") or r.query.get("h") or r.query.get("max_results") for r in self.net.requests}
        self.assertEqual(sizes, {"/graph/v1/paper/search": "3", "/works": "3", "/search/publ/api": "3", "/api/query": "3"})

    def test_dblp_conference_record_merges_with_the_arxiv_version_by_title(self):
        self.net.add(DBLP, dblp_hits("dblp_search_attention.json", 0))  # 只留没有 DOI 的会议记录
        self.net.add(ARXIV, fixture("arxiv_search_attention.xml"))

        code, out, err = self.cli("search", QUERY, "--source", "dblp,arxiv")

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["count"], 3)
        first = result["results"][0]
        self.assertTrue(first.pop("abstract").startswith(ATTENTION_ABSTRACT_START))
        self.assertEqual(
            first,
            {
                "title": "Attention is All you Need",
                "authors": ["Ashish Vaswani", "Noam Shazeer", "Niki Parmar", "Jakob Uszkoreit", "Llion Jones", "Aidan N. Gomez", "Lukasz Kaiser", "Illia Polosukhin"],
                "year": 2017,
                "venue": "NIPS",
                "dblp_key": "conf/nips/VaswaniSPUJGKP17",
                "arxiv_id": "1706.03762",
                "sources": ["dblp", "arxiv"],
            },
        )

    def test_preprint_venue_gives_way_to_a_conference_venue(self):
        self.net.add(OPENALEX, fixture("openalex_search_attention.json"))  # 主要收录位置是 arXiv
        self.net.add(DBLP, dblp_hits("dblp_search_attention.json", 0))  # NIPS 会议记录

        code, out, err = self.cli("search", QUERY, "--source", "openalex,dblp")

        self.assertEqual(code, 0, err)
        first = json.loads(out)["results"][0]
        self.assertEqual((first["sources"], first["venue"]), (["openalex", "dblp"], "NIPS"))

    def test_corr_and_s2_arxiv_venues_also_give_way(self):
        s2 = json.loads(S2_SEARCH)
        s2["data"] = s2["data"][:1]
        s2["data"][0]["venue"] = "arXiv.org"  # S2 对预印本的写法
        cases = [
            ("dblp", {DBLP: dblp_hits("dblp_search_attention.json", 1, 0)}),  # CoRR 记录排在会议记录前
            ("s2,dblp", {S2: json.dumps(s2).encode(), DBLP: dblp_hits("dblp_search_attention.json", 0)}),
        ]
        for sources, replies in cases:
            with self.subTest(sources):
                for prefix, reply in replies.items():
                    self.net.add(prefix, reply)

                code, out, err = self.cli("search", QUERY, "--source", sources)

                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out)["results"][0]["venue"], "NIPS")

    def test_year_comes_with_the_venue(self):
        # AdamW：OpenAlex 只有 2017 年的 arXiv 版本，DBLP 是 ICLR 2019
        self.net.add(OPENALEX, fixture("openalex_search_adamw.json"))
        self.net.add(DBLP, fixture("dblp_search_adamw.json"))

        code, out, err = self.cli("search", "Decoupled Weight Decay Regularization", "--source", "openalex,dblp")

        self.assertEqual(code, 0, err)
        (merged,) = json.loads(out)["results"]
        self.assertEqual((merged["venue"], merged["year"], merged["openalex_id"]), ("ICLR", 2019, "W2908510526"))

    def test_venue_and_year_prefer_dblp_then_openalex_then_s2(self):
        # S2 的 year 常是 arXiv 首发年份：AdamW 为 ICLR 加 2017，ResNet 为 CVPR 加 2015
        cases = [
            ("Decoupled Weight Decay Regularization", {S2: without_next("s2_search_adamw.json"), DBLP: fixture("dblp_search_adamw.json")}, "s2,dblp", ("ICLR", 2019)),
            (
                "Deep Residual Learning for Image Recognition",
                {S2: without_next("s2_search_resnet.json"), OPENALEX: fixture("openalex_search_resnet.json")},  # OpenAlex 第二条是 CVPR 版本
                "s2,openalex",
                ("IEEE Computer Society Conference on Computer Vision and Pattern Recognition/Proceedings - IEEE Computer Society Conference on Computer Vision and Pattern Recognition/Proceedings", 2016),
            ),
            (
                "Deep Residual Learning for Image Recognition",
                {S2: without_next("s2_search_resnet.json"), OPENALEX: openalex_results("openalex_search_resnet.json", 0)},  # 只留 arXiv 版本
                "s2,openalex",
                ("Computer Vision and Pattern Recognition", 2015),
            ),
        ]
        for query, replies, sources, expected in cases:
            with self.subTest(expected):
                for prefix, reply in replies.items():
                    self.net.add(prefix, reply)

                code, out, err = self.cli("search", query, "--source", sources)

                self.assertEqual(code, 0, err)
                merged = json.loads(out)["results"][0]
                self.assertEqual((merged["venue"], merged["year"]), expected)

    def test_without_a_formal_venue_the_last_source_in_order_is_used(self):
        s2 = json.loads(S2_SEARCH)
        s2["data"] = s2["data"][:1]
        s2["data"][0]["venue"] = "arXiv.org"
        cases = [
            ("openalex,arxiv", {OPENALEX: fixture("openalex_search_attention.json"), ARXIV: fixture("arxiv_search_attention.xml")}, "arXiv"),
            ("s2,openalex", {S2: json.dumps(s2).encode(), OPENALEX: fixture("openalex_search_attention.json")}, "arXiv.org"),  # 没有 arXiv 记录时落到 S2
        ]
        for sources, replies, venue in cases:
            with self.subTest(sources):
                for prefix, reply in replies.items():
                    self.net.add(prefix, reply)

                code, out, err = self.cli("search", QUERY, "--source", sources)

                self.assertEqual(code, 0, err)
                first = json.loads(out)["results"][0]
                self.assertEqual((first["venue"], first["year"]), (venue, 2017))

    def test_year_is_omitted_when_the_chosen_record_has_none(self):
        s2 = json.loads(S2_SEARCH)
        s2["data"] = s2["data"][:1]  # 年份 2017
        dblp = json.loads(dblp_hits("dblp_search_attention.json", 0))
        del dblp["result"]["hits"]["hit"][0]["info"]["year"]
        self.net.add(S2, json.dumps(s2).encode())
        self.net.add(DBLP, json.dumps(dblp).encode())

        code, out, err = self.cli("search", QUERY, "--source", "s2,dblp")

        self.assertEqual(code, 0, err)
        first = json.loads(out)["results"][0]
        self.assertEqual(first["venue"], "NIPS")
        self.assertNotIn("year", first)

    def test_records_merge_through_a_third_record(self):
        # 四条记录两两之间最多共享一个键：S2 与 arXiv 共享 arXiv ID，arXiv 与 DBLP 共享标题，DBLP 与 OpenAlex 共享 DOI
        s2 = json.loads(S2_SEARCH)
        s2["data"] = s2["data"][:1]
        s2["data"][0]["title"] = "Attention Is All You Need (S2)"
        del s2["data"][0]["externalIds"]["DOI"]
        openalex = json.loads(fixture("openalex_search_attention.json"))
        openalex["results"] = openalex["results"][:1]
        openalex["results"][0].update(title="Attention Is All You Need (OpenAlex)", doi="https://doi.org/10.5555/ATTENTION", locations=[])
        dblp = json.loads(dblp_hits("dblp_search_attention.json", 0))
        dblp["result"]["hits"]["hit"][0]["info"].update(title="Attention Is All You Need (arXiv).", doi="10.5555/ATTENTION")
        arxiv = arxiv_entries("arxiv_search_attention.xml", 0).replace(b"<title>Attention Is All You Need<", b"<title>Attention Is All You Need (arXiv)<")
        self.net.add(S2, json.dumps(s2).encode())
        self.net.add(OPENALEX, json.dumps(openalex).encode())
        self.net.add(DBLP, json.dumps(dblp).encode())
        self.net.add(ARXIV, arxiv)

        code, out, err = self.cli("search", QUERY)

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["count"], 1)
        (merged,) = result["results"]
        self.assertEqual(merged["sources"], ["s2", "openalex", "dblp", "arxiv"])
        self.assertEqual(merged["title"], "Attention Is All You Need (S2)")
        self.assertEqual(merged["doi"], "10.5555/attention")


def s2_search_page(n, next_offset=None):
    """用真实样例里的一条记录拼出 n 条结果的一页。next_offset 为 None 表示没有下一页。"""
    body = json.loads(fixture("s2_search_attention.json"))
    page = {"total": 5000, "offset": 0, "data": body["data"][:1] * n}
    if next_offset is not None:
        page["next"] = next_offset
    return json.dumps(page).encode()


class SearchPagingTest(CliTestCase):
    def windows(self, *keys):
        return [tuple(int(r.query[k]) for k in keys) for r in self.net.requests]

    def test_s2_pages_of_100(self):
        self.net.add(S2, s2_search_page(100, 100), s2_search_page(100, 200), s2_search_page(50, 250))

        code, out, err = self.cli("search", QUERY, "--source", "s2", "--limit", "250")

        self.assertEqual(code, 0, err)
        self.assertEqual(self.windows("offset", "limit"), [(0, 100), (100, 100), (200, 50)])

    def test_s2_stops_when_there_is_no_next_page(self):
        self.net.add(S2, s2_search_page(100, 100), s2_search_page(30))

        code, out, err = self.cli("search", QUERY, "--source", "s2", "--limit", "5000")

        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.net.requests), 2)

    def test_s2_results_beyond_offset_plus_limit_of_1000_fail(self):
        self.net.add(S2, *[s2_search_page(100, 100 * (i + 1)) for i in range(9)], s2_search_page(99, 999))

        code, out, err = self.cli("search", QUERY, "--source", "s2", "--limit", "1500")

        self.assertEqual(code, 1)
        self.assertEqual(self.windows("offset", "limit")[-1], (900, 99))
        self.assertRegex(err, r"\Aerror: s2: [^\n]*1000[^\n]*\n\Z")

    def test_openalex_pages_of_200(self):
        self.net.add(OPENALEX, openalex_search_page(200, 5000), openalex_search_page(200, 5000))

        code, out, err = self.cli("search", QUERY, "--source", "openalex", "--limit", "250")

        self.assertEqual(code, 0, err)
        self.assertEqual(self.windows("page", "per-page"), [(1, 200), (2, 200)])

    def test_dblp_pages_of_1000_until_results_run_out(self):
        cases = [("1500", [1000, 500], [(0, 1000), (1000, 500)]), ("5000", [1000, 300], [(0, 1000), (1000, 1000)])]
        for limit, sizes, windows in cases:
            with self.subTest(limit):
                self.net.requests.clear()
                self.net.add(DBLP, *[dblp_search_page(n) for n in sizes])

                code, out, err = self.cli("search", QUERY, "--source", "dblp", "--limit", limit)

                self.assertEqual(code, 0, err)
                self.assertEqual(self.windows("f", "h"), windows)

    def test_arxiv_pages_of_2000_until_results_run_out(self):
        cases = [("2500", [2000, 500], [(0, 2000), (2000, 500)]), ("5000", [2000, 30], [(0, 2000), (2000, 2000)])]
        for limit, sizes, windows in cases:
            with self.subTest(limit):
                self.net.requests.clear()
                self.net.add(ARXIV, *[arxiv_search_page(n) for n in sizes])

                code, out, err = self.cli("search", QUERY, "--source", "arxiv", "--limit", limit)

                self.assertEqual(code, 0, err)
                self.assertEqual(self.windows("start", "max_results"), windows)


def openalex_search_page(n, count):
    """用真实样例里的一条记录拼出 n 条结果的一页，以下两个函数同理。"""
    body = json.loads(fixture("openalex_search_attention.json"))
    body["meta"]["count"] = count
    body["results"] = body["results"][:1] * n
    return json.dumps(body).encode()


def dblp_search_page(n):
    body = json.loads(fixture("dblp_search_attention.json"))
    hits = body["result"]["hits"]
    hits["hit"] = hits["hit"][:1] * n
    return json.dumps(body).encode()


def arxiv_search_page(n):
    head, entry, *_ = fixture("arxiv_search_attention.xml").decode().split("  <entry>")
    return (head + ("  <entry>" + entry) * n + "</feed>\n").encode()


class Rendezvous:
    """两个请求各自的响应：先到的一方等后到的一方发出请求后才返回。顺序发请求时等待超时，测试失败。"""

    def __init__(self):
        self.barrier = threading.Barrier(2, timeout=5)

    def reply(self, body):
        rendezvous = self

        class Waiting:
            def open(self, url):
                rendezvous.barrier.wait()
                return Reply(body).open(url)

        return Waiting()


class SearchConcurrencyTest(CliTestCase):
    def test_sources_are_queried_concurrently(self):
        rendezvous = Rendezvous()
        self.net.add(S2, rendezvous.reply(S2_SEARCH))
        self.net.add(ARXIV, rendezvous.reply(fixture("arxiv_search_attention.xml")))

        code, out, err = self.cli("search", QUERY, "--source", "s2,arxiv")

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["count"], 5)

    def test_each_source_has_its_own_30_second_wait_limit(self):
        limited = {"Retry-After": "20"}
        self.net.add(S2, Reply(fixture("s2_429.json"), status=429, headers=limited), S2_SEARCH)
        self.net.add(OPENALEX, Reply(b"{}", status=429, headers=limited), fixture("openalex_search_attention.json"))

        code, out, err = self.cli("search", QUERY, "--source", "s2,openalex")

        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("errors", json.loads(out))


class SearchFailureTest(CliTestCase):
    def test_partial_failure_keeps_other_results_and_reports_errors(self):
        self.net.add(S2, S2_SEARCH)
        self.net.add(OPENALEX, fixture("openalex_search_attention.json"))
        self.net.add(DBLP, Reply(fixture("dblp_anubis.html"), status=202))
        self.net.add(ARXIV, fixture("arxiv_search_attention.xml"))

        code, out, err = self.cli("search", QUERY)

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(list(result), ["count", "results", "errors"])
        self.assertEqual(result["count"], 7)
        self.assertEqual(list(result["errors"]), ["dblp"])
        self.assertIn("JSON", result["errors"]["dblp"])
        self.assertNotIn("dblp", {s for r in result["results"] for s in r["sources"]})
        self.assertRegex(err, r"\Awarning: [^\n]*dblp[^\n]*\n\Z")

    def test_all_sources_failing_exits_1_with_one_error_line(self):
        self.net.add(DBLP, Reply(fixture("dblp_anubis.html"), status=202))
        self.net.add(ARXIV, b"Rate exceeded.")

        code, out, err = self.cli("search", QUERY, "--source", "arxiv,dblp")

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertRegex(err, r"\Aerror: dblp: [^\n]*JSON[^\n]*; arxiv: [^\n]*Rate exceeded[^\n]*\n\Z")

    def test_fake_successes_are_failures(self):
        cases = [
            (ARXIV, "arxiv", Reply(fixture("arxiv_error.xml"), status=200), "max_results must be non-negative"),
            (ARXIV, "arxiv", b"Rate exceeded.", "Rate exceeded"),
            (DBLP, "dblp", Reply(fixture("dblp_anubis.html"), status=202), "JSON"),
            (S2, "s2", b'{"data": []}', ""),
            (OPENALEX, "openalex", b'{"results": []}', ""),
            (DBLP, "dblp", b'{"result": {}}', ""),
            (ARXIV, "arxiv", b"<html></html>", "Atom"),
        ]
        for prefix, source, reply, fragment in cases:
            with self.subTest(source=source, reply=getattr(reply, "body", reply)[:40]):
                self.net.add(prefix, reply)

                code, out, err = self.cli("search", QUERY, "--source", source)

                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertRegex(err, rf"\Aerror: {source}: [^\n]*{fragment}[^\n]*\n\Z")

    def test_zero_results_from_valid_responses_are_not_failures(self):
        self.net.add(S2, fixture("s2_search_empty.json"))
        self.net.add(OPENALEX, fixture("openalex_search_empty.json"))
        self.net.add(DBLP, fixture("dblp_search_empty.json"))
        self.net.add(ARXIV, fixture("arxiv_search_empty.xml"))

        code, out, err = self.cli("search", "qwxzzzv nonexistentterm")

        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {"count": 0, "results": []})

    def test_output_file_keeps_errors_and_stderr_still_warns(self):
        self.net.add(DBLP, fixture("dblp_search_shannon.json"))
        self.net.add(ARXIV, b"Rate exceeded.")
        path = str(self.cache_dir / "search.json")

        code, out, err = self.cli("search", "a mathematical theory of communication shannon", "--source", "dblp,arxiv", "--output", path)

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"output": path, "count": 2})
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(list(saved), ["count", "results", "errors"])
        self.assertEqual(list(saved["errors"]), ["arxiv"])
        self.assertRegex(err, r"\Awarning: [^\n]*arxiv[^\n]*\n\Z")

    def test_usage_errors_exit_2_without_requests(self):
        cases = [("--source", "google"), ("--source", ""), ("--source", "s2,"), ("--limit", "0"), ("--year", "2025-2023")]
        for argv in cases:
            with self.subTest(argv):
                code, out, err = self.cli("search", QUERY, *argv)

                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("error:", err)
        self.assertEqual(self.net.requests, [])


def openalex_results(name, *keep):
    """真实 OpenAlex 样例只留下序号为 keep 的记录。"""
    body = json.loads(fixture(name))
    body["results"] = [body["results"][i] for i in keep]
    return json.dumps(body).encode()


def dblp_hits(name, *keep):
    """真实 DBLP 样例只留下序号为 keep 的记录。"""
    body = json.loads(fixture(name))
    hits = body["result"]["hits"]
    hits["hit"] = [hits["hit"][i] for i in keep]
    return json.dumps(body).encode()


def arxiv_entries(name, *keep):
    """真实 arXiv 样例只留下序号为 keep 的条目。"""
    head, *entries = fixture(name).decode().split("  <entry>")
    entries[-1] = entries[-1].replace("</feed>\n", "")
    return (head + "".join("  <entry>" + entries[i] for i in keep) + "</feed>\n").encode()


if __name__ == "__main__":
    unittest.main()
