"""输出约定：--output、config、错误行和退出码。"""

import json
import os
import socket
import unittest
import urllib.error

from harness import OPENALEX, S2, CliTestCase, Reply, fixture


class OutputFileTest(CliTestCase):
    def test_output_writes_full_json_and_prints_summary(self):
        self.net.add(S2, fixture("s2_bert.json"))
        path = str(self.cache_dir / "bert.json")

        code, out, err = self.cli("paper", "arXiv:1810.04805", "--output", path)

        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("\n"), 1)
        self.assertEqual(json.loads(out), {"output": path, "count": 1})
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["source"], "s2")
        self.assertEqual(saved["count"], 1)
        self.assertEqual(saved["results"][0]["s2_id"], "df2b0e26d0599ce3e70df8a9da02e51594e0e992")

    def test_output_summary_carries_the_total(self):
        self.net.add(OPENALEX, fixture("openalex_bitnet_citations.json"))
        path = str(self.cache_dir / "citations.json")

        code, out, err = self.cli("citations", "W4392271821", "--output", path)

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"output": path, "count": 2, "total": 266})

    def test_unwritable_output_fails_with_one_line(self):
        self.net.add(S2, fixture("s2_bert.json"))
        path = str(self.cache_dir / "missing-dir" / "bert.json")

        code, out, err = self.cli("paper", "arXiv:1810.04805", "--output", path)

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertRegex(err, r"\Aerror: [^\n]*missing-dir[^\n]*\n\Z")


class FailureTest(CliTestCase):
    def assert_failure(self, argv, source, *fragments):
        code, out, err = self.cli(*argv)

        self.assertEqual(code, 1, err)
        self.assertEqual(out, "")
        self.assertRegex(err, rf"\Aerror: {source}: [^\n]+\n\Z")
        for fragment in fragments:
            self.assertIn(fragment, err)

    def test_http_error_from_s2(self):
        self.net.add(S2, Reply(fixture("s2_404.json"), status=404))

        self.assert_failure(["paper", "arXiv:2399.99999"], "s2", "404", "not found")

    def test_http_error_page_from_openalex(self):
        self.net.add(OPENALEX, Reply(fixture("openalex_404.html"), status=404))

        self.assert_failure(["paper", "W1"], "openalex", "404")

    def test_2xx_that_is_not_json_is_a_failure(self):
        self.net.add(OPENALEX, Reply(fixture("openalex_404.html"), status=200))

        self.assert_failure(["paper", "W1"], "openalex", "JSON")

    def test_2xx_json_that_is_not_a_paper_is_a_failure(self):
        cases = [(S2, "s2", "arXiv:1810.04805"), (OPENALEX, "openalex", "W2896457183")]
        for prefix, source, paper_id in cases:
            for body in (fixture("s2_404.json"), b"[]", b"null"):
                with self.subTest(source=source, body=body):
                    self.net.add(prefix, body)

                    self.assert_failure(["paper", paper_id], source)

    def test_2xx_json_with_wrong_field_types_is_a_failure(self):
        cases = [
            (S2, "s2", "arXiv:1810.04805", b'{"paperId": "df2b0e26d0599ce3e70df8a9da02e51594e0e992", "externalIds": {"DOI": 1}}'),
            (OPENALEX, "openalex", "W2896457183", b'{"id": "https://openalex.org/W2896457183", "authorships": ["Jacob Devlin"]}'),
        ]
        for prefix, source, paper_id, body in cases:
            with self.subTest(source):
                self.net.add(prefix, body)

                self.assert_failure(["paper", paper_id], source)

    def test_network_error(self):
        self.net.add(S2, urllib.error.URLError(socket.gaierror(-2, "Name or service not known")))

        self.assert_failure(["paper", "arXiv:1810.04805"], "s2", "Name or service not known")


class ConfigTest(CliTestCase):
    def test_config_reports_whether_keys_are_set_without_values(self):
        os.environ["S2_API_KEY"] = "s2-secret-value"
        os.environ["OPENALEX_API_KEY"] = ""

        code, out, err = self.cli("config")

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"S2_API_KEY": True, "OPENALEX_API_KEY": False})
        self.assertNotIn("s2-secret-value", out + err)
        self.assertEqual(self.net.requests, [])

    def test_config_counts_keys_in_the_file(self):
        self.write_config("OPENALEX_API_KEY=openalex-secret-value\n")

        code, out, err = self.cli("config")

        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"S2_API_KEY": False, "OPENALEX_API_KEY": True})
        self.assertNotIn("openalex-secret-value", out + err)


if __name__ == "__main__":
    unittest.main()
