"""Project boundaries, checked without network or real collection."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

class ProjectIsolationTests(unittest.TestCase):
    def test_paths_and_environment_belong_to_this_project(self):
        from common.env import PROJECT_ENV_FILE
        from common.paths import PROJECT_ROOT, OUTPUT_ROOT, BROWSER_DATA_ROOT
        self.assertEqual(PROJECT_ROOT, ROOT)
        self.assertEqual(PROJECT_ENV_FILE, ROOT / ".env")
        self.assertEqual(OUTPUT_ROOT, ROOT / "output")
        self.assertEqual(BROWSER_DATA_ROOT, ROOT / "output" / ".browser_data")

    def test_no_company_modules_or_backend_configuration(self):
        from setting import ConfigKey, Config, DevConfig, ProdConfig
        self.assertEqual({key.name for key in ConfigKey}, {"PROXIES"})
        for config in (Config, DevConfig, ProdConfig):
            self.assertFalse(hasattr(config, "SERVER"))
            self.assertFalse(hasattr(config, "OSS_BUCKET_NAME"))
        for name in ("company_ai", "upload_data", "crawlerimage", "minimax_h3_client.py", "upload_file.py"):
            self.assertFalse((ROOT / name).exists())
        for folder in ("core", "common", "proxy_pool", "social_media"):
            for path in (ROOT / folder).rglob("*.py"):
                if "node_modules" in path.parts:
                    continue
                tree = ast.parse(path.read_text(encoding="utf-8-sig"))
                for node in ast.walk(tree):
                    names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names] if isinstance(node, ast.Import) else []
                    for name in names:
                        self.assertNotIn(name.split(".")[0], {"company_ai", "upload_data", "crawlerimage", "minimax_h3_client"}, str(path))

    def test_legacy_xhs_page_renders_without_starting_browser(self):
        from fastapi.testclient import TestClient
        from unittest.mock import patch
        import social_media.xiaohongshu.main_xhs as legacy
        # No lifespan context: browser startup must remain untouched.
        with patch.object(legacy, "init_browser") as start_browser:
            response = TestClient(legacy.app).get("/")
        self.assertEqual(response.status_code, 200)
        start_browser.assert_not_called()

    def test_proxy_configuration_preserves_local_and_fallback_behavior(self):
        import os
        from unittest.mock import Mock, patch
        from setting import Setting, ConfigKey
        saved = (Setting._config, Setting._cached_proxies, Setting._cached_proxies_at)
        self.addCleanup(lambda: (setattr(Setting, "_config", saved[0]), setattr(Setting, "_cached_proxies", saved[1]), setattr(Setting, "_cached_proxies_at", saved[2])))
        local = {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
        Setting._config = Mock(PROXIES=local)
        Setting._cached_proxies = None
        Setting._cached_proxies_at = 0
        with patch.dict(os.environ, {"DIAL_VPS_LOCAL_CHECK": "1", "DIAL_VPS_ENABLE": "1", "DIAL_VPS_CONNECT_CHECK": "0"}), patch.object(Setting, "_is_proxy_reachable", return_value=True):
            self.assertEqual(Setting.get(ConfigKey.PROXIES), local)
        manager = Mock()
        manager.get_proxy.return_value = {"proxy": "fallback"}
        manager.get_current_proxy_url.return_value = "http://127.0.0.1:9999"
        Setting._cached_proxies = None
        with patch.dict(os.environ, {"DIAL_VPS_ENABLE": "1", "DIAL_VPS_LOCAL_CHECK": "1", "DIAL_VPS_CONNECT_CHECK": "0"}), patch.object(Setting, "_is_proxy_reachable", return_value=False), patch("proxy_pool.get_proxy_manager", return_value=manager):
            self.assertEqual(Setting.get(ConfigKey.PROXIES)["http"], "http://127.0.0.1:9999")

if __name__ == "__main__":
    unittest.main()
