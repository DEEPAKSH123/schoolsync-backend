"""Run tests/public against the service at BASE_URL. If nothing answers there, start the service on
DATABASE_URL for the duration of the tests, then stop it."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")


def up() -> bool:
    try:
        urllib.request.urlopen(f"{BASE_URL}/openapi.json", timeout=1)
        return True
    except OSError:
        return False


def main() -> int:
    server = None
    if not up():
        port = BASE_URL.rsplit(":", 1)[-1]
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "schoolsync.main:app", "--port", port],
                                  cwd=ROOT, stdout=subprocess.DEVNULL)
        for _ in range(60):
            if up():
                break
            time.sleep(0.5)
        else:
            server.terminate()
            print("service did not start", file=sys.stderr)
            return 1
    try:
        return subprocess.call([sys.executable, "-m", "pytest", "tests/public", "-q"], cwd=ROOT)
    finally:
        if server:
            server.terminate()
            server.wait()


if __name__ == "__main__":
    sys.exit(main())
