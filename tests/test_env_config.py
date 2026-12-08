import os
import unittest
from pathlib import Path
from unittest.mock import patch

from common.env import PROJECT_ENV_FILE, env, parse_cookie_header


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class EnvironmentConfigTests(unittest.TestCase):
    def test_env_file_is_project_root_and_ignored(self):
        self.assertEqual(PROJECT_ENV_FILE, PROJECT_ROOT / ".env")
        ignore_lines = {
            line.strip()
            for line in (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        }
        self.assertIn(".env", ignore_lines)

    def test_example_covers_primary_credentials(self):
        text = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        required = {
            "XHS_COOKIE",
            "DOUYIN_COOKIE",
            "TIKTOK_COOKIE",
            "X_COOKIES",
            "BILIBILI_COOKIE",
            "INSTAGRAM_COOKIE",
        }
        keys = {
            line.split("=", 1)[0].strip()
            for line in text.splitlines()
            if line and not line.startswith("#") and "=" in line
        }
        self.assertTrue(required.issubset(keys))

    def test_process_environment_has_priority(self):
        with patch.dict(os.environ, {"MEDIAORBIT_TEST_SECRET": "from-process"}):
            self.assertEqual(env("MEDIAORBIT_TEST_SECRET"), "from-process")

    def test_cookie_header_parser_preserves_equals_in_value(self):
        self.assertEqual(
            parse_cookie_header("session=abc==; csrf=123; flag"),
            {"session": "abc==", "csrf": "123"},
        )


if __name__ == "__main__":
    unittest.main()
