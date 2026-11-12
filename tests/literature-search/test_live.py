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


if __name__ == "__main__":
    unittest.main()
