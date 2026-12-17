"""Replication tests. They need both catalog replicas running.

catalog-1 (primary) on port 5001, catalog-2 (backup) on port 5003.
"""
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

PRIMARY = "http://127.0.0.1:5001"
BACKUP = "http://127.0.0.1:5003"
BOOK_ID = 7


def info(url):
    response = requests.get(f"{url}/info/{BOOK_ID}", timeout=5)
    assert response.status_code == 200
    return response.json()


def update(url, change):
    return requests.patch(f"{url}/update/{BOOK_ID}", json=change, timeout=10)


@pytest.fixture(autouse=True)
def restore_book():
    """Put the book back as it was after each test."""
    before = info(PRIMARY)
    yield
    update(PRIMARY, {"price": before["price"]})
    delta = before["quantity"] - info(PRIMARY)["quantity"]
    if delta:
        update(PRIMARY, {"stock_delta": delta})


@pytest.mark.parametrize("url", [PRIMARY, BACKUP])
def test_write_reaches_both_replicas(url):
    old = info(PRIMARY)
    assert update(url, {"stock_delta": 2}).status_code == 200
    assert update(url, {"price": old["price"] + 1}).status_code == 200

    expected = {**old, "quantity": old["quantity"] + 2, "price": old["price"] + 1}
    assert info(PRIMARY) == expected
    assert info(BACKUP) == expected


def test_last_copies_are_not_sold_twice():
    # Leave 3 copies, then send 20 buyers to both replicas at the same time.
    update(PRIMARY, {"stock_delta": 3 - info(PRIMARY)["quantity"]})

    def buy(number):
        url = PRIMARY if number % 2 == 0 else BACKUP
        return update(url, {"stock_delta": -1}).status_code

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(buy, range(20)))

    assert results.count(200) == 3
    assert results.count(409) == 17
    assert info(PRIMARY)["quantity"] == 0
    assert info(BACKUP)["quantity"] == 0


def test_primary_rejects_replicate():
    response = requests.put(f"{PRIMARY}/replicate", json=[], timeout=5)
    assert response.status_code == 403
