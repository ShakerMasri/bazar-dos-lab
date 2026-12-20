import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "frontend"))
from cache import LRUCache
import app as frontend


def test_least_recently_used_book_is_dropped():
    cache = LRUCache(2)
    cache.put(1, "a", cache.version(1))
    cache.put(2, "b", cache.version(2))
    cache.get(1)
    cache.put(3, "c", cache.version(3))
    assert cache.keys() == [1, 3]
    assert cache.get(2) is None


def test_invalidate_raises_version_even_if_not_cached():
    cache = LRUCache(2)
    assert cache.invalidate(1) is False
    assert cache.version(1) == 1
    cache.put(1, "a", 1)
    assert cache.invalidate(1) is True
    assert cache.get(1) is None and cache.version(1) == 2


def test_old_answer_is_not_stored_after_an_invalidate():
    cache = LRUCache(2)
    version = cache.version(1)
    cache.invalidate(1)       
    assert cache.put(1, "old", version) is False
    assert cache.get(1) is None


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(frontend, "cache", LRUCache(5))
    monkeypatch.setattr(frontend, "CACHE_ENABLED", True)
    return frontend.app.test_client()


def fake_catalog(monkeypatch, answer):
    calls = []

    def call_backend(replicas, path, method="GET"):
        calls.append((method, path))
        return answer(path)

    monkeypatch.setattr(frontend, "call_backend", call_backend)
    return calls


def test_info_miss_then_hit(client, monkeypatch):
    calls = fake_catalog(monkeypatch, lambda path: ({"quantity": 3}, 200))
    first = client.get("/info/1")
    second = client.get("/info/1")
    assert first.headers["X-Cache"] == "MISS" and second.headers["X-Cache"] == "HIT"
    assert second.get_json() == {"quantity": 3}
    assert len(calls) == 1


def test_errors_are_not_cached(client, monkeypatch):
    calls = fake_catalog(monkeypatch, lambda path: ({"error": "Book not found"}, 404))
    assert client.get("/info/99").status_code == 404
    assert client.get("/info/99").headers["X-Cache"] == "MISS"
    assert len(calls) == 2


def test_purchases_are_not_cached(client, monkeypatch):
    calls = fake_catalog(monkeypatch, lambda path: ({"message": "ok"}, 200))
    client.post("/purchase/1")
    client.post("/purchase/1")
    assert calls == [("POST", "/purchase/1")] * 2


def test_delete_endpoint(client, monkeypatch):
    fake_catalog(monkeypatch, lambda path: ({"quantity": 3}, 200))
    client.get("/info/1")
    assert client.delete("/cache/1").status_code == 200
    assert client.delete("/cache/1").status_code == 404
    assert client.get("/info/1").headers["X-Cache"] == "MISS"


def test_slow_reader_does_not_store_old_value(client, monkeypatch):
    started, release = Event(), Event()

    def answer(path):
        started.set()
        release.wait(5)
        return {"quantity": 3}, 200

    fake_catalog(monkeypatch, answer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        slow_read = pool.submit(client.get, "/info/1")
        started.wait(5)
        client.delete("/cache/1")
        client.delete("/cache/1")
        release.set()
        assert slow_read.result().headers["X-Cache"] == "MISS"
    assert frontend.cache.get(1) is None


def test_cache_can_be_turned_off(client, monkeypatch):
    monkeypatch.setattr(frontend, "CACHE_ENABLED", False)
    calls = fake_catalog(monkeypatch, lambda path: ({"quantity": 3}, 200))
    client.get("/info/1")
    response = client.get("/info/1")
    assert response.headers["X-Cache"] == "OFF"
    assert len(calls) == 2
