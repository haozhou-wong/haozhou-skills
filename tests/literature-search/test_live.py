"""联网冒烟测试：走同一个入口、不做任何替换，用来发现数据源接口的变化。"""

import json
import os
import unittest

from harness import run_cli


@unittest.skipUnless(os.environ.get("LITERATURE_SEARCH_LIVE") == "1", "设置 LITERATURE_SEARCH_LIVE=1 时运行")
class LiveTest(unittest.TestCase):
    def paper(self, *argv):
        code, out, err = run_cli("paper", *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)["results"][0]

    def test_s2_paper(self):
        record = self.paper("arXiv:1810.04805")

        self.assertEqual(record["s2_id"], "df2b0e26d0599ce3e70df8a9da02e51594e0e992")
        self.assertEqual(record["arxiv_id"], "1810.04805")
        self.assertIn("s2", record["citation_counts"])

    def test_openalex_paper(self):
        record = self.paper("arXiv:1810.04805", "--source", "openalex")

        self.assertEqual(record["openalex_id"], "W2896457183")
        self.assertEqual(record["arxiv_id"], "1810.04805")
        self.assertIn("abstract", record)
        self.assertIn("openalex", record["citation_counts"])

    def links(self, *argv):
        code, out, err = run_cli(*argv)
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["count"], len(result["results"]))
        return result

    def test_openalex_citations(self):
        result = self.links("citations", "arXiv:1810.04805", "--limit", "3")

        self.assertEqual((result["source"], result["count"]), ("openalex", 3))
        self.assertGreater(result["total"], 1000)
        self.assertIn("openalex_id", result["results"][0])

    def test_s2_citations(self):
        result = self.links("citations", "arXiv:1810.04805", "--source", "s2", "--year", "2024", "--limit", "3")

        self.assertEqual((result["source"], result["count"]), ("s2", 3))
        self.assertNotIn("total", result)
        self.assertEqual(result["results"][0]["year"], 2024)

    def test_s2_references(self):
        result = self.links("references", "arXiv:2307.09288", "--limit", "200")

        self.assertEqual(result["source"], "s2")
        self.assertGreater(result["count"], 100)
        self.assertNotIn("total", result)

    def test_openalex_references(self):
        result = self.links("references", "arXiv:2307.09288", "--source", "openalex", "--limit", "3")

        self.assertEqual((result["source"], result["count"]), ("openalex", 3))
        self.assertGreater(result["total"], 3)

    def search(self, source):
        """只查一个数据源，返回检索结果。"""
        code, out, err = run_cli("search", "attention is all you need", "--source", source, "--year", "2017", "--limit", "3")
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertNotIn("errors", result)
        self.assertEqual(result["count"], len(result["results"]))
        self.assertTrue(result["results"])
        for record in result["results"]:
            self.assertEqual((record["sources"], record["year"]), ([source], 2017))
        return result["results"]

    def test_s2_search(self):
        self.assertIn("204e3073870fae3d05bcbc2f6a8e263d9b72e776", [r.get("s2_id") for r in self.search("s2")])

    def test_openalex_search(self):
        self.assertIn("W2626778328", [r.get("openalex_id") for r in self.search("openalex")])

    def test_dblp_search(self):
        # 会议记录与 CoRR 记录标题相同，合并后保留排在前面的会议记录
        self.assertIn("conf/nips/VaswaniSPUJGKP17", [r.get("dblp_key") for r in self.search("dblp")])

    def test_arxiv_search(self):
        records = self.search("arxiv")

        self.assertIn("1706.03762", [r.get("arxiv_id") for r in records])
        self.assertTrue(all("abstract" in r for r in records))

    def test_s2_snippets(self):
        code, out, err = run_cli("snippets", "transformers struggle with length generalization", "--year", "2024", "--limit", "3")

        self.assertEqual((code, err), (0, ""))
        result = json.loads(out)
        self.assertEqual((result["source"], result["count"], len(result["results"])), ("s2", 3, 3))
        for record in result["results"]:
            self.assertRegex(record["s2_id"], r"\A[0-9a-f]{40}\Z")  # 补齐后为 40 位 paperId
            self.assertEqual(record["year"], 2024)
            self.assertIn(record["kind"], ("title", "abstract", "body"))
            self.assertTrue(record["text"])
            self.assertIn("s2", record["citation_counts"])


if __name__ == "__main__":
    unittest.main()
