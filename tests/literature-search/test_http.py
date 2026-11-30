"""HTTP 请求层：请求头与 key、跨进程限速、重试与等待上限。"""

import os
import socket
import unittest
import urllib.error

from harness import OPENALEX, S2, CliTestCase, Reply, fixture

S2_PAPER = ("paper", "arXiv:1810.04805")
OPENALEX_PAPER = ("paper", "W2896457183")


class HeaderTest(CliTestCase):
    def test_user_agent_names_the_tool_and_version(self):
        self.net.add(S2, fixture("s2_bert.json"))

        self.cli(*S2_PAPER)

        self.assertRegex(self.net.requests[0].headers["user-agent"], r"\Aliterature-search/\d+\.\d+\.\d+\Z")

    def test_requests_are_anonymous_without_keys(self):
        self.net.add(S2, fixture("s2_bert.json"))
        self.net.add(OPENALEX, fixture("openalex_bert_arxiv.json"))

        self.cli(*S2_PAPER)
        self.cli(*OPENALEX_PAPER)

        for req in self.net.requests:
            self.assertNotIn("x-api-key", req.headers)
            self.assertNotIn("authorization", req.headers)

    def test_each_key_goes_only_in_its_own_header(self):
        os.environ["S2_API_KEY"] = "s2-secret-value"
        os.environ["OPENALEX_API_KEY"] = "openalex-secret-value"
        self.net.add(S2, fixture("s2_bert.json"))
        self.net.add(OPENALEX, fixture("openalex_bert_arxiv.json"))

        self.assertEqual(self.cli(*S2_PAPER)[0], 0)
        self.assertEqual(self.cli(*OPENALEX_PAPER)[0], 0)

        s2, openalex = self.net.requests
        self.assertEqual(s2.headers["x-api-key"], "s2-secret-value")
        self.assertNotIn("authorization", s2.headers)
        self.assertEqual(openalex.headers["authorization"], "Bearer openalex-secret-value")
        self.assertNotIn("x-api-key", openalex.headers)
        for req in self.net.requests:
            self.assertNotIn("secret", req.url)

    def test_rejected_key_error_names_the_variable_but_not_the_value(self):
        cases = [
            ("s2", "S2_API_KEY", S2, S2_PAPER, Reply(fixture("s2_403.json"), status=403), "Forbidden"),
            ("openalex", "OPENALEX_API_KEY", OPENALEX, OPENALEX_PAPER, Reply(fixture("openalex_401.json"), status=401), "Invalid or missing API key"),
        ]
        for source, var, prefix, argv, reply, reason in cases:
            with self.subTest(source):
                os.environ[var] = "secret-value"
                self.net.add(prefix, reply)

                code, out, err = self.cli(*argv)

                self.assertEqual(code, 1)
                self.assertRegex(err, rf"\Aerror: {source}: [^\n]+\n\Z")
                self.assertIn(reason, err)
                self.assertIn(var, err)
                self.assertIn(".env", err)
                self.assertNotIn("secret-value", err)
                # OpenAlex 的 message 字段夹带给 agent 的指令，不转述
                self.assertNotIn("api-keys", err)


class KeySourceTest(CliTestCase):
    """key 来自环境变量或 .env 文件，环境变量有非空值时优先。"""

    def sent_keys(self):
        self.net.add(S2, fixture("s2_bert.json"))
        self.net.add(OPENALEX, fixture("openalex_bert_arxiv.json"))
        self.assertEqual(self.cli(*S2_PAPER)[0], 0)
        self.assertEqual(self.cli(*OPENALEX_PAPER)[0], 0)
        s2, openalex = self.net.requests
        return s2.headers.get("x-api-key"), openalex.headers.get("authorization")

    def test_keys_from_the_file(self):
        self.write_config("S2_API_KEY=s2-file\nOPENALEX_API_KEY=openalex-file\n")

        self.assertEqual(self.sent_keys(), ("s2-file", "Bearer openalex-file"))

    def test_keys_from_the_environment(self):
        os.environ["S2_API_KEY"] = "s2-env"
        os.environ["OPENALEX_API_KEY"] = "openalex-env"

        self.assertEqual(self.sent_keys(), ("s2-env", "Bearer openalex-env"))

    def test_environment_wins_over_the_file_unless_empty(self):
        self.write_config("S2_API_KEY=s2-file\nOPENALEX_API_KEY=openalex-file\n")
        os.environ["S2_API_KEY"] = "s2-env"
        os.environ["OPENALEX_API_KEY"] = ""

        self.assertEqual(self.sent_keys(), ("s2-env", "Bearer openalex-file"))

    def test_missing_file_means_anonymous_requests(self):
        self.assertEqual(self.sent_keys(), (None, None))

    def test_comments_and_blank_lines_are_ignored(self):
        self.write_config("# literature-search\n\nS2_API_KEY=s2-file\n# S2_API_KEY=old-value\n\n")

        self.assertEqual(self.sent_keys(), ("s2-file", None))

    def test_export_prefix_quotes_and_bom_are_stripped(self):
        self.write_config("﻿export S2_API_KEY=\"s2-file\"\n  OPENALEX_API_KEY = 'openalex-file'  \r\n")

        self.assertEqual(self.sent_keys(), ("s2-file", "Bearer openalex-file"))


class ThrottleTest(CliTestCase):
    """状态文件记录各数据源上次请求的时间，锁文件保证多个进程互斥地读写它。"""

    def state_file(self, source):
        return self.cache_dir / "literature-search" / f"{source}.last"

    def lock_file(self, source):
        return self.cache_dir / "literature-search" / f"{source}.lock"

    def other_process_requested(self, source, seconds_ago):
        path = self.state_file(source)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(self.clock.now - seconds_ago))

    def test_waits_out_the_interval_left_by_another_process(self):
        cases = [("s2", S2, S2_PAPER, "s2_bert.json", 1.0), ("openalex", OPENALEX, OPENALEX_PAPER, "openalex_bert_arxiv.json", 0.1)]
        for source, prefix, argv, body, interval in cases:
            with self.subTest(source):
                self.other_process_requested(source, seconds_ago=interval / 4)
                last = self.clock.now - interval / 4
                self.net.add(prefix, fixture(body))

                self.assertEqual(self.cli(*argv)[0], 0)

                self.assertAlmostEqual(self.net.requests[-1].time, last + interval, delta=1e-3)

    def test_no_wait_once_the_interval_has_passed(self):
        self.other_process_requested("s2", seconds_ago=1.5)
        self.net.add(S2, fixture("s2_bert.json"))

        self.assertEqual(self.cli(*S2_PAPER)[0], 0)

        self.assertEqual(self.clock.sleeps, [])

    def test_back_to_back_calls_are_spaced_by_the_interval(self):
        self.net.add(S2, fixture("s2_bert.json"), fixture("s2_bert.json"))

        self.cli(*S2_PAPER)
        self.cli(*S2_PAPER)

        first, second = self.net.requests
        self.assertAlmostEqual(second.time - first.time, 1.0, delta=1e-3)

    def other_process_locked(self, source, seconds_ago):
        lock = self.lock_file(source)
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.touch()
        os.utime(lock, (self.clock.now - seconds_ago, self.clock.now - seconds_ago))
        return lock

    def test_stale_lock_is_treated_as_released(self):
        lock = self.other_process_locked("s2", seconds_ago=3600)
        self.net.add(S2, fixture("s2_bert.json"))

        code, out, err = self.cli(*S2_PAPER)

        self.assertEqual(code, 0, err)
        self.assertLess(sum(self.clock.sleeps), 1)
        self.assertFalse(lock.exists())

    def test_lock_younger_than_30_seconds_is_waited_on(self):
        start = self.clock.now
        lock = self.other_process_locked("s2", seconds_ago=29.8)
        self.net.add(S2, fixture("s2_bert.json"))

        code, out, err = self.cli(*S2_PAPER)

        self.assertEqual(code, 0, err)
        self.assertGreaterEqual(self.net.requests[0].time - start, 0.2)
        self.assertLess(self.net.requests[0].time - start, 1)
        self.assertFalse(lock.exists())


def s2_limited(retry_after=None):
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else {}
    return Reply(fixture("s2_429.json"), status=429, headers=headers)


class RetryTest(CliTestCase):
    def gaps(self):
        times = [req.time for req in self.net.requests]
        return [round(b - a, 3) for a, b in zip(times, times[1:])]

    def test_rate_limited_request_backs_off_then_succeeds(self):
        self.net.add(S2, s2_limited(), s2_limited(), fixture("s2_bert.json"))

        code, out, err = self.cli(*S2_PAPER)

        self.assertEqual(code, 0, err)
        self.assertEqual(self.gaps(), [2, 4])

    def test_gives_up_after_three_retries_and_names_the_missing_key(self):
        cases = [
            (S2, S2_PAPER, s2_limited, "s2", "S2_API_KEY"),
            (OPENALEX, OPENALEX_PAPER, lambda: Reply(b"{}", status=429), "openalex", "OPENALEX_API_KEY"),
        ]
        for prefix, argv, reply, source, var in cases:
            with self.subTest(source):
                self.net.requests.clear()
                self.net.add(prefix, *[reply() for _ in range(4)])

                code, out, err = self.cli(*argv)

                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertEqual(self.gaps(), [2, 4, 8])
                self.assertRegex(err, rf"\Aerror: {source}: [^\n]*429[^\n]*\n\Z")
                self.assertIn(var, err)
                self.assertIn(".env", err)

    def test_rate_limit_error_with_a_key_does_not_ask_to_set_it(self):
        os.environ["S2_API_KEY"] = "secret-value"
        self.net.add(S2, *[s2_limited() for _ in range(4)])

        code, out, err = self.cli(*S2_PAPER)

        self.assertEqual(code, 1)
        self.assertNotIn("S2_API_KEY", err)
        self.assertNotIn("secret-value", err)

    def test_server_errors_and_timeouts_are_retried(self):
        self.net.add(
            S2,
            Reply(b"", status=503),
            socket.timeout("timed out"),
            urllib.error.URLError(socket.timeout("timed out")),
            fixture("s2_bert.json"),
        )

        code, out, err = self.cli(*S2_PAPER)

        self.assertEqual(code, 0, err)
        self.assertEqual(self.gaps(), [2, 4, 8])

    def test_repeated_timeouts_fail(self):
        self.net.add(S2, *[socket.timeout("timed out") for _ in range(4)])

        code, out, err = self.cli(*S2_PAPER)

        self.assertEqual(code, 1)
        self.assertEqual(len(self.net.requests), 4)
        self.assertRegex(err, r"\Aerror: s2: [^\n]*超时[^\n]*\n\Z")

    def test_other_client_errors_are_not_retried(self):
        self.net.add(S2, Reply(fixture("s2_404.json"), status=404))

        self.assertEqual(self.cli(*S2_PAPER)[0], 1)

        self.assertEqual(len(self.net.requests), 1)

    def test_retry_after_is_honoured(self):
        self.net.add(S2, s2_limited(retry_after=5), fixture("s2_bert.json"))

        self.assertEqual(self.cli(*S2_PAPER)[0], 0)

        self.assertEqual(self.gaps(), [5])

    def test_retries_still_respect_the_rate_limit(self):
        self.net.add(S2, s2_limited(retry_after=0), fixture("s2_bert.json"))

        self.assertEqual(self.cli(*S2_PAPER)[0], 0)

        self.assertEqual(self.gaps(), [1])

    def test_retry_after_over_30_seconds_gives_up_at_once(self):
        self.net.add(S2, s2_limited(retry_after=31))

        code, out, err = self.cli(*S2_PAPER)

        self.assertEqual(code, 1)
        self.assertEqual(len(self.net.requests), 1)
        self.assertEqual(self.clock.sleeps, [])
        self.assertIn("30", err)

    def test_total_wait_stays_within_30_seconds(self):
        self.net.add(S2, s2_limited(retry_after=20), s2_limited(retry_after=20), fixture("s2_bert.json"))

        code, out, err = self.cli(*S2_PAPER)

        self.assertEqual(code, 1)
        self.assertEqual(len(self.net.requests), 2)
        self.assertLessEqual(sum(self.clock.sleeps), 30)
        self.assertIn("30", err)


if __name__ == "__main__":
    unittest.main()
