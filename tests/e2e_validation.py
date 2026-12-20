"""Non-destructive-to-production validation; run ONLY against isolated Compose project.

Run: bash tests/run_validation.sh
"""
import json
import os
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import requests

FRONTEND = os.getenv("BAZAR_TEST_FRONTEND", "http://127.0.0.1:5100").rstrip("/")
CATALOG = os.getenv("BAZAR_TEST_CATALOG", "http://127.0.0.1:5101").rstrip("/")
CATALOG2 = os.getenv("BAZAR_TEST_CATALOG2", "http://127.0.0.1:5103").rstrip("/")
PROJECT = os.getenv("BAZAR_TEST_PROJECT", "shaker_bazar_validation")


def request(method, url, *, json_body=None):
    response = requests.request(method, url, json=json_body, timeout=12)
    return response.status_code, response.json()


def checked(method, url, expected, *, json_body=None):
    status, data = request(method, url, json_body=json_body)
    print(f"{method} {url} -> HTTP {status}: {json.dumps(data, ensure_ascii=False)}")
    assert status == expected, (status, expected, data)
    return data


def count_orders():
    counts = []
    for service in ("order-1", "order-2"):
        command = [
            "docker", "compose", "-p", PROJECT, "exec", "-T", service, "python", "-c",
            "import sqlite3; c=sqlite3.connect('file:/data/orders.db?mode=ro',uri=True); "
            "print(c.execute('SELECT COUNT(*) FROM orders').fetchone()[0]); c.close()",
        ]
        counts.append(int(subprocess.check_output(command, text=True).strip()))
    assert counts[0] == counts[1], f"Order replicas differ: {counts}"
    return counts[0]


def cached_info(item_number, expected_cache):
    response = requests.get(f"{FRONTEND}/info/{item_number}", timeout=12)
    data = response.json()
    state = response.headers.get("X-Cache")
    print(f"GET {FRONTEND}/info/{item_number} -> HTTP {response.status_code}, "
          f"X-Cache: {state}: {json.dumps(data, ensure_ascii=False)}")
    assert response.status_code == 200 and state == expected_cache, (response.status_code, state)
    return data


def compose(*args):
    subprocess.run(["docker", "compose", "-p", PROJECT, *args], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def order_log(service):
    command = [
        "docker", "compose", "-p", PROJECT, "exec", "-T", service, "python", "-c",
        "import sqlite3; c=sqlite3.connect('file:/data/orders.db?mode=ro',uri=True); "
        "[print(*r, sep=' | ') for r in c.execute("
        "'SELECT id, book_id, book_title, price FROM orders ORDER BY created_at, id')]; c.close()",
    ]
    return subprocess.check_output(command, text=True).strip().splitlines()


def wait_catalog_synced(since, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        logs = subprocess.run(
            ["docker", "compose", "-p", PROJECT, "logs", "--no-color", "--since", since, "catalog-1"],
            capture_output=True, text=True,
        ).stdout
        if "backup is up to date again" in logs:
            print("catalog-1 has finished copying its books to catalog-2")
            return
        time.sleep(1)
    raise AssertionError("catalog-1 did not finish syncing catalog-2")


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 1))


def wait_healthy(url, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if requests.get(url + "/health", timeout=2).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    raise AssertionError(f"Service did not become ready: {url}")


def purchase(barrier, serial):
    barrier.wait(timeout=10)
    status, data = request("POST", FRONTEND + "/purchase/4")
    return serial, status, data


def main():
    print("BAZAR.COM ISOLATED EXECUTION EVIDENCE")
    print("Target: " + FRONTEND)
    print("Docker Compose test project: " + PROJECT)
    print("Tests use disposable test volumes; NOT the real bookstore database.\n")

    wait_healthy(FRONTEND)
    wait_healthy(CATALOG)
    wait_healthy(CATALOG2)
    wait_catalog_synced("1h")

    print("SECTION A: HOST CLIENT / REST APIS")
    matches = checked("GET", FRONTEND + "/search/distributed%20systems", 200)
    assert [x["id"] for x in matches] == [1, 2, 5]
    matches = checked("GET", FRONTEND + "/search/undergraduate%20school", 200)
    assert [x["id"] for x in matches] == [3, 4, 6, 7]
    assert checked("GET", FRONTEND + "/search/nonexistent", 200) == []
    checked("GET", FRONTEND + "/info/2", 200)
    checked("GET", FRONTEND + "/info/999", 404)
    checked("POST", FRONTEND + "/purchase/999", 404)
    print("READ-ONLY AND INVALID-ID API TESTS PASSED\n")

    print("SECTION B: CATALOG PRICE AND INVENTORY UPDATE")
    book3 = checked("GET", CATALOG + "/info/3", 200)
    original_price = book3["price"]
    new_price = original_price + 1
    checked("PATCH", CATALOG + "/update/3", 200, json_body={"price": new_price})
    assert checked("GET", CATALOG + "/info/3", 200)["price"] == new_price
    checked("PATCH", CATALOG + "/update/3", 200, json_body={"price": original_price})
    original_stock = book3["quantity"]
    checked("PATCH", CATALOG + "/update/3", 200, json_body={"stock_delta": 2})
    assert checked("GET", CATALOG + "/info/3", 200)["quantity"] == original_stock + 2
    checked("PATCH", CATALOG + "/update/3", 200, json_body={"stock_delta": -2})
    checked("PATCH", CATALOG + "/update/3", 409, json_body={"stock_delta": -1000})
    assert checked("GET", CATALOG + "/info/3", 200)["quantity"] == original_stock
    print("CATALOG UPDATE TESTS PASSED\n")

    print("SECTION C: FULL CONCURRENT PURCHASE")
    start_stock = checked("GET", CATALOG + "/info/4", 200)["quantity"]
    assert start_stock >= 1
    if start_stock != 1:
        checked("PATCH", CATALOG + "/update/4", 200,
                json_body={"stock_delta": 1 - start_stock})
    assert checked("GET", FRONTEND + "/info/4", 200)["quantity"] == 1
    assert count_orders() == 0, "Expected fresh isolated order database"

    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(purchase, barrier, number) for number in (1, 2)]
        results = [future.result(timeout=20) for future in futures]

    for serial, status, payload in results:
        print(f"Purchase request {serial}: HTTP {status}: {payload}")
    assert sorted(status for _, status, _ in results) == [200, 409]
    assert checked("GET", FRONTEND + "/info/4", 200)["quantity"] == 0
    checked("POST", FRONTEND + "/purchase/4", 409)
    assert count_orders() == 1
    print("FULL PURCHASE CONCURRENCY TEST PASSED: 1 success, 1 conflict, 0 stock, 1 order\n")

    print("SECTION D: PERSISTENCE AFTER RESTART")
    restarted = utc_now()
    subprocess.run(["docker", "compose", "-p", PROJECT, "restart"], check=True)
    wait_healthy(FRONTEND)
    wait_healthy(CATALOG2)
    wait_catalog_synced(restarted)
    assert checked("GET", FRONTEND + "/info/4", 200)["quantity"] == 0
    assert count_orders() == 1
    print("PERSISTENCE TEST PASSED: stock=0, completed orders=1\n")

    print("SECTION E: FRONTEND CACHE AND INVALIDATION")
    first = cached_info(1, "MISS")
    cached_info(1, "HIT")
    checked("PATCH", CATALOG + "/update/1", 200, json_body={"price": first["price"] + 5})
    assert cached_info(1, "MISS")["price"] == first["price"] + 5
    cached_info(1, "HIT")
    checked("PATCH", CATALOG + "/update/1", 200, json_body={"price": first["price"]})
    assert cached_info(1, "MISS")["price"] == first["price"]
    checked("POST", FRONTEND + "/purchase/1", 200)
    assert cached_info(1, "MISS")["quantity"] == first["quantity"] - 1
    cached_info(1, "HIT")
    print("CACHE TESTS PASSED: hits after reads, misses with fresh values after every write\n")

    print("SECTION F: CATALOG REPLICAS")
    one = checked("GET", CATALOG + "/info/1", 200)
    two = checked("GET", CATALOG2 + "/info/1", 200)
    assert one == two
    checked("PATCH", CATALOG2 + "/update/1", 200, json_body={"stock_delta": 3})
    one = checked("GET", CATALOG + "/info/1", 200)
    two = checked("GET", CATALOG2 + "/info/1", 200)
    assert one == two and one["quantity"] == first["quantity"] + 2
    print("Stopping catalog-2; reads must still work through the frontend")
    compose("stop", "catalog-2")
    for _ in range(4):
        checked("GET", FRONTEND + "/search/distributed%20systems", 200)
    compose("start", "catalog-2")
    wait_healthy(CATALOG2)
    assert checked("GET", CATALOG2 + "/info/1", 200) == checked("GET", CATALOG + "/info/1", 200)
    print("CATALOG REPLICA TESTS PASSED: both replicas agree, a write sent to catalog-2 "
          "reached catalog-1, reads survive a replica failure\n")

    print("SECTION G: ORDER REPLICAS")
    for _ in range(4):
        checked("POST", FRONTEND + "/purchase/2", 200)
    log1, log2 = order_log("order-1"), order_log("order-2")
    print("order-1 log:", *log1, sep="\n  ")
    print("order-2 log:", *log2, sep="\n  ")
    assert log1 == log2 and len(log1) == 6
    assert len({line.split(" | ")[0] for line in log1}) == 6
    print("Stopping order-2, buying through order-1 only, then restarting order-2")
    compose("stop", "order-2")
    for _ in range(4):
        status, data = request("POST", FRONTEND + "/purchase/2")
        if status == 200:
            print(f"POST {FRONTEND}/purchase/2 -> HTTP 200: {json.dumps(data)}")
            break
    else:
        raise AssertionError("no purchase succeeded while order-2 was down")
    compose("start", "order-2")
    for _ in range(30):
        log1, log2 = order_log("order-1"), order_log("order-2")
        if log1 == log2:
            break
        time.sleep(1)
    print("order-2 log after restart:", *log2, sep="\n  ")
    assert log1 == log2 and len(log1) == 7
    print("ORDER REPLICA TESTS PASSED: identical order logs with unique IDs, "
          "order-2 caught up after being down")
    print("\nALL ISOLATED VALIDATION CHECKS PASSED")


if __name__ == "__main__":
    main()
