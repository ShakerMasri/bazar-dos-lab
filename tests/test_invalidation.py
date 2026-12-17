"""Cache invalidation tests.

They start their own catalog with a temporary database and a small fake cache,
so Docker and the real frontend cache are not needed.
"""
import os
import socket
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
import requests

CATALOG_DIR = Path(__file__).resolve().parent.parent / "catalog"


class FakeCache(ThreadingHTTPServer):
    """Records every invalidate, and the book's stored state at that moment."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeCacheHandler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.catalog_url = None
        self.events = []
        self.hang = False


class FakeCacheHandler(BaseHTTPRequestHandler):
    def do_DELETE(self):
        if self.server.hang:
            time.sleep(2)  # longer than the catalog is willing to wait
        item_number = int(self.path.rsplit("/", 1)[1])
        book = requests.get(f"{self.server.catalog_url}/info/{item_number}", timeout=5).json()
        self.server.events.append((item_number, book["quantity"], book["price"]))
        try:
            self.send_response(200)
            self.end_headers()
        except OSError:
            pass  # the catalog already gave up waiting

    def log_message(self, *args):
        pass


@pytest.fixture
def cache():
    server = FakeCache()
    Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def catalog(cache, tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = cache.catalog_url = f"http://127.0.0.1:{port}"

    env = {**os.environ, "DB_PATH": str(tmp_path / "catalog.db"), "CACHE_URL": cache.url}
    env.pop("PRIMARY_URL", None)
    env.pop("BACKUP_URL", None)
    process = subprocess.Popen(
        [sys.executable, "-m", "flask", "--app", "app", "run", "--port", str(port)],
        cwd=CATALOG_DIR, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            try:
                requests.get(f"{url}/health", timeout=1)
                break
            except requests.RequestException:
                time.sleep(0.1)
        else:
            pytest.fail("catalog did not start (is Flask installed?)")
        yield url
    finally:
        process.terminate()
        process.wait()


def update(url, change):
    return requests.patch(f"{url}/update/2", json=change, timeout=10)


def test_invalidate_is_sent_before_and_after_a_sale(cache, catalog):
    assert update(catalog, {"stock_delta": -1}).status_code == 200
    # First message: the database still holds 5. Second message: it holds 4.
    assert cache.events == [(2, 5, 50), (2, 4, 50)]


def test_invalidate_is_sent_before_and_after_a_price_change(cache, catalog):
    assert update(catalog, {"price": 60}).status_code == 200
    assert cache.events == [(2, 5, 50), (2, 5, 60)]


def test_invalid_request_does_not_touch_the_cache(cache, catalog):
    assert update(catalog, {"stock_delta": "five"}).status_code == 400
    assert cache.events == []


def test_write_is_refused_if_the_cache_does_not_confirm(cache, catalog):
    cache.hang = True
    assert update(catalog, {"stock_delta": -1}).status_code == 503
    assert requests.get(f"{catalog}/info/2", timeout=5).json()["quantity"] == 5


def test_write_continues_if_the_frontend_is_down(cache, catalog):
    cache.shutdown()
    cache.server_close()
    assert update(catalog, {"stock_delta": -1}).status_code == 200
