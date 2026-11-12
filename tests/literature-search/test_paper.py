"""paper 子命令：ID 识别、选源和论文记录。"""

import json
import unittest

from harness import OPENALEX, S2, CliTestCase, fixture


BERT_S2 = {
    "title": "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
    "authors": ["J. Devlin", "Ming-Wei Chang", "Kenton Lee", "K. Toutanova"],
    "year": 2019,
    "venue": "North American Chapter of the Association for Computational Linguistics",
    "doi": "10.18653/v1/n19-1423",
    "arxiv_id": "1810.04805",
    "s2_id": "df2b0e26d0599ce3e70df8a9da02e51594e0e992",
    "dblp_key": "journals/corr/abs-1810-04805",
    "citation_counts": {"s2": 125487},
}


class PaperS2Test(CliTestCase):
    def test_arxiv_id_defaults_to_s2_and_prints_one_compact_json_line(self):
        self.net.add(S2, fixture("s2_bert.json"))

        code, out, err = self.cli("paper", "arXiv:1810.04805")

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(out.count("\n"), 1)
        self.assertNotIn("\n ", out)
        result = json.loads(out)
        record = result["results"][0]
        self.assertTrue(record.pop("abstract").startswith("We introduce a new language representation model called BERT"))
        self.assertEqual(result, {"source": "s2", "count": 1, "results": [BERT_S2]})
        (req,) = self.net.requests
        self.assertEqual(req.path, "/graph/v1/paper/arXiv:1810.04805")
        self.assertIn("abstract", req.query["fields"].split(","))

    def test_ids_sent_to_s2(self):
        cases = {
            "1810.04805v2": "arXiv:1810.04805",
            "arxiv:1810.04805V1": "arXiv:1810.04805",
            "ARXIV:2307.09288": "arXiv:2307.09288",
            "hep-th/9901001v3": "arXiv:hep-th/9901001",
            "arXiv:math.GT/0309136": "arXiv:math.GT/0309136",
            "10.18653/v1/N19-1423": "10.18653/v1/N19-1423",
            "df2b0e26d0599ce3e70df8a9da02e51594e0e992": "df2b0e26d0599ce3e70df8a9da02e51594e0e992",
            "CorpusId:52967399": "CorpusId:52967399",
        }
        for given, sent in cases.items():
            with self.subTest(given):
                self.net.add(S2, fixture("s2_bert.json"))

                code, out, err = self.cli("paper", given)

                self.assertEqual(code, 0, err)
                self.assertEqual(self.net.requests[-1].path, "/graph/v1/paper/" + sent)


class PaperUsageErrorTest(CliTestCase):
    def test_usage_errors_exit_2_without_requests(self):
        cases = [
            ("df2b0e26d0599ce3e70df8a9da02e51594e0e992", "--source", "openalex"),
            ("CorpusId:52967399", "--source", "openalex"),
            ("W2951214865", "--source", "s2"),
            ("Attention Is All You Need",),
            ("conf/nips/VaswaniSPUJGKP17",),
            ("1810.04805", "--source", "arxiv"),
        ]
        for argv in cases:
            with self.subTest(argv):
                code, out, err = self.cli("paper", *argv)

                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("error:", err)
        self.assertEqual(self.net.requests, [])


class PaperOpenAlexTest(CliTestCase):
    def paper(self, *argv):
        code, out, err = self.cli("paper", *argv)
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["source"], "openalex")
        self.assertEqual(result["count"], 1)
        return result["results"][0]

    def test_openalex_id_goes_to_openalex(self):
        for given in ("W2951214865", "https://openalex.org/W2951214865"):
            with self.subTest(given):
                self.net.add(OPENALEX, fixture("openalex_heisenberg.json"))

                record = self.paper(given)

                self.assertEqual(self.net.requests[-1].path, "/works/W2951214865")
                abstract = record.pop("abstract")
                self.assertTrue(abstract.startswith("Since Shor`s discovery of an algorithm to factor numbers on a"))
                self.assertTrue(abstract.endswith(" the full power of quantum computation."))
                self.assertEqual(
                    record,
                    {
                        "title": "The Heisenberg Representation of Quantum Computers",
                        "authors": ["Daniel Gottesman"],
                        "year": 1998,
                        "arxiv_id": "quant-ph/9807006",
                        "openalex_id": "W2951214865",
                        "citation_counts": {"openalex": 385},
                    },
                )

    def test_arxiv_id_from_pdf_landing_page(self):
        self.net.add(OPENALEX, fixture("openalex_td3.json"))

        record = self.paper("W2963923407")

        self.assertEqual(record["arxiv_id"], "1802.09477")
        self.assertNotIn("doi", record)
        # 主要收录位置是大学论文库 UvA-DARE，不是会议或期刊
        self.assertNotIn("venue", record)

    def test_arxiv_id_with_source_openalex(self):
        self.net.add(OPENALEX, fixture("openalex_bert_arxiv.json"))

        record = self.paper("1810.04805v2", "--source", "openalex")

        self.assertEqual(self.net.requests[0].path, "/works/arXiv:1810.04805")
        self.assertEqual(record["doi"], "10.48550/arxiv.1810.04805")
        self.assertEqual(record["arxiv_id"], "1810.04805")
        self.assertEqual(record["venue"], "arXiv (Cornell University)")
        self.assertEqual(record["citation_counts"], {"openalex": 76628})
        self.assertTrue(record["abstract"].startswith("We introduce a new language representation model called BERT, which"))
        self.assertTrue(record["abstract"].endswith(" SQuAD v2.0 Test F1 to 83.1 (5.1 point absolute improvement)."))

    def test_doi_with_source_openalex(self):
        self.net.add(OPENALEX, fixture("openalex_bert_naacl.json"))

        record = self.paper("10.18653/v1/N19-1423", "--source", "openalex")

        self.assertEqual(self.net.requests[0].path, "/works/10.18653/v1/N19-1423")
        self.assertEqual(record["doi"], "10.18653/v1/n19-1423")
        self.assertEqual(record["openalex_id"], "W2963341956")
        self.assertEqual(record["authors"], ["Jacob Devlin", "Ming-Wei Chang", "Kenton Lee", "Kristina Toutanova"])
        self.assertEqual(
            record["venue"],
            "Conference of the North American Chapter of the Association for Computational Linguistics: Human Language Technologies (NAACL-HLT)",
        )
        self.assertNotIn("arxiv_id", record)


if __name__ == "__main__":
    unittest.main()
