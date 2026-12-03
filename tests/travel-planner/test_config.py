"""共用模块 config.py：key 的读取规则、配置目录、缺 key 提示和遮 key。"""

import os
import stat
import unittest

from harness import CliTestCase, config


class KeySourceTest(CliTestCase):
    """环境变量有非空值时用环境变量，否则读配置目录的 .env。"""

    def test_key_from_the_file(self):
        self.write_env("AMAP_API_KEY=amap-file\nQWEATHER_API_HOST=abc.re.qweatherapi.com\n")

        self.assertEqual(config.key("AMAP_API_KEY"), "amap-file")
        self.assertEqual(config.key("QWEATHER_API_HOST"), "abc.re.qweatherapi.com")

    def test_key_from_the_environment(self):
        os.environ["AMAP_API_KEY"] = "amap-env"

        self.assertEqual(config.key("AMAP_API_KEY"), "amap-env")

    def test_environment_wins_over_the_file_unless_empty(self):
        self.write_env("AMAP_API_KEY=amap-file\nQWEATHER_API_KEY=qweather-file\n")
        os.environ["AMAP_API_KEY"] = "amap-env"
        os.environ["QWEATHER_API_KEY"] = ""

        self.assertEqual(config.key("AMAP_API_KEY"), "amap-env")
        self.assertEqual(config.key("QWEATHER_API_KEY"), "qweather-file")

    def test_missing_file_means_no_key(self):
        self.assertEqual(config.key("AMAP_API_KEY"), "")

    def test_comments_and_blank_lines_are_ignored(self):
        self.write_env("# travel-planner\n\nAMAP_API_KEY=amap-file\n# AMAP_API_KEY=old-value\n\n")

        self.assertEqual(config.key("AMAP_API_KEY"), "amap-file")
        self.assertEqual(config.key("QWEATHER_API_KEY"), "")

    def test_export_prefix_quotes_and_bom_are_stripped(self):
        self.write_env("﻿export AMAP_API_KEY=\"amap-file\"\n  QWEATHER_API_KEY = 'qweather-file'  \r\n")

        self.assertEqual(config.key("AMAP_API_KEY"), "amap-file")
        self.assertEqual(config.key("QWEATHER_API_KEY"), "qweather-file")

    def test_file_is_read_again_on_every_call(self):
        self.write_env("AMAP_API_KEY=old-value\n")
        self.assertEqual(config.key("AMAP_API_KEY"), "old-value")

        self.write_env("AMAP_API_KEY=new-value\n")

        self.assertEqual(config.key("AMAP_API_KEY"), "new-value")


class ConfigDirTest(CliTestCase):
    def test_follows_xdg_config_home_and_is_private_when_created(self):
        path = config.config_dir()

        self.assertEqual(path, self.config_home / "travel-planner")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)

    def test_defaults_to_dot_config_in_home(self):
        del os.environ["XDG_CONFIG_HOME"]
        os.environ["HOME"] = str(self.config_home)

        self.assertEqual(config.config_dir(), self.config_home / ".config" / "travel-planner")

    def test_existing_dir_open_to_others_is_tightened(self):
        self.write_env("AMAP_API_KEY=amap-file\n")
        path = self.config_home / "travel-planner"
        path.chmod(0o775)

        self.assertEqual(config.key("AMAP_API_KEY"), "amap-file")

        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)

    def test_reading_keys_does_not_create_the_dir(self):
        self.assertEqual(config.key("AMAP_API_KEY"), "")
        with self.assertRaises(config.MissingKey):
            config.require_key("AMAP_API_KEY")

        self.assertFalse((self.config_home / "travel-planner").exists())


class MissingKeyTest(CliTestCase):
    def test_require_key_returns_the_value(self):
        self.write_env("AMAP_API_KEY=amap-file\n")

        self.assertEqual(config.require_key("AMAP_API_KEY"), "amap-file")

    def test_message_names_the_key_the_env_file_and_where_to_apply(self):
        cases = [
            ("AMAP_API_KEY", "https://lbs.amap.com/api/webservice/create-project-and-key"),
            ("QWEATHER_API_KEY", "https://console.qweather.com/project"),
            ("QWEATHER_API_HOST", "https://console.qweather.com/setting"),
            ("FLYAI_API_KEY", "https://open.fly.ai/console"),
            ("MEITUAN_HT_TOKEN", "https://developer.meituan.com/zh/v2/dev/token"),
        ]
        for name, url in cases:
            with self.subTest(name):
                with self.assertRaises(config.MissingKey) as caught:
                    config.require_key(name)

                message = str(caught.exception)
                self.assertIn(name, message)
                self.assertIn(str(self.config_home / "travel-planner" / ".env"), message)
                self.assertIn(url, message)


class MaskTest(CliTestCase):
    def test_keys_from_the_environment_and_the_file_are_masked(self):
        self.write_env("AMAP_API_KEY=amap-secret\nMEITUAN_HT_TOKEN=meituan-secret\n")
        os.environ["FLYAI_API_KEY"] = "flyai-secret"

        text = "GET /v5/place/text?key=amap-secret 失败；token meituan-secret；flyai-secret"

        self.assertEqual(config.mask(text), "GET /v5/place/text?key=*** 失败；token ***；***")

    def test_text_is_unchanged_without_keys(self):
        text = '{"status":"1","pois":[]}'

        self.assertEqual(config.mask(text), text)


if __name__ == "__main__":
    unittest.main()
