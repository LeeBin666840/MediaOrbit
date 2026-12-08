"""Run existing unit tests with a temporary output tree and no outbound sockets."""
import ipaddress
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["DISABLE_BACKGROUND_KEEPALIVE"] = "1"

def loopback_only(original):
    def checked(sock, address):
        # Windows asyncio socketpair uses a loopback TCP connection internally.
        if isinstance(address, tuple):
            try:
                if ipaddress.ip_address(address[0]).is_loopback:
                    return original(sock, address)
            except ValueError:
                pass
        raise AssertionError("Outbound network access is disabled during offline verification")
    return checked

if __name__ == "__main__":
    # Load path helpers before application imports, then redirect every database
    # and output producer. Tests explicitly checking default paths run separately.
    import common.paths as paths
    with tempfile.TemporaryDirectory(prefix="mediaorbit-tests-") as tmp:
        paths.OUTPUT_ROOT = Path(tmp)
        paths.BROWSER_DATA_ROOT = Path(tmp) / ".browser_data"
        paths.GENERATED_VIDEO_ROOT = Path(tmp) / "generated_videos"
        paths.METADATA_ROOT = Path(tmp) / "metadata"
        paths.LOG_ROOT = Path(tmp) / "logs"
        socket.socket.connect = loopback_only(socket.socket.connect)
        socket.socket.connect_ex = loopback_only(socket.socket.connect_ex)
        suite = unittest.TestSuite()
        loader = unittest.TestLoader()
        selected = sys.argv[1:] or [p.stem for p in sorted((ROOT / "tests").glob("test_*.py"))
                                  if not p.stem.endswith("_browser") and p.stem != "test_project_isolation"]
        sys.path.insert(0, str(ROOT / "tests"))
        for name in selected:
            suite.addTests(loader.loadTestsFromName(name))
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        raise SystemExit(not result.wasSuccessful())
