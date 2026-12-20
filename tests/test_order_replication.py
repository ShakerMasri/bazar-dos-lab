import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_up(url):
    for _ in range(100):
        try:
            requests.get(f"{url}/health", timeout=1)
            return
        except requests.RequestException:
            time.sleep(0.1)
    raise RuntimeError(f"{url} did not start")


class Service:
    def __init__(self, folder, port, env):
        self.folder, self.port, self.env = folder, port, env
        self.url = f"http://127.0.0.1:{port}"
        self.process = None

    def start(self):
        env = {**os.environ, **self.env}
        for name in ("PRIMARY_URL", "BACKUP_URL", "CACHE_URL"):
            env.pop(name, None)
        self.process = subprocess.Popen(
            [sys.executable, "-m", "flask", "--app", "app", "run", "--port", str(self.port)],
            cwd=ROOT / self.folder, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        wait_up(self.url)

    def stop(self):
        if self.process:
            self.process.terminate()
            self.process.wait(10)
            self.process = None


@pytest.fixture
def services(tmp_path):
    catalog = Service("catalog", free_port(), {"DB_PATH": str(tmp_path / "catalog.db")})
    ports = free_port(), free_port()
    orders = [
        Service("order", ports[i], {
            "CATALOG_URL": catalog.url,
            "ORDER_DB_PATH": str(tmp_path / f"orders-{i + 1}.db"),
            "PEER_URL": f"http://127.0.0.1:{ports[1 - i]}",
        })
        for i in range(2)
    ]
    catalog.start()
    for service in orders:
        service.start()
    yield catalog, orders
    for service in (*orders, catalog):
        service.stop()


def order_log(service):
    return requests.get(f"{service.url}/orders", timeout=5).json()


def wait_same(first, second, expected):
    for _ in range(100):
        if len(order_log(first)) == expected and order_log(first) == order_log(second):
            return
        time.sleep(0.1)
    raise AssertionError(f"{order_log(first)} != {order_log(second)}")


def buy(service, book=1):
    response = requests.post(f"{service.url}/purchase/{book}", timeout=10)
    assert response.status_code == 200, response.text
    return response.json()["order_id"]


def test_orders_reach_both_replicas_with_unique_ids(services):
    _, (first, second) = services
    ids = [buy(first), buy(second), buy(first), buy(second)]
    assert len(set(ids)) == 4
    wait_same(first, second, 4)


def test_replica_catches_up_after_being_down(services):
    _, (first, second) = services
    buy(first)
    second.stop()
    buy(first)
    buy(first)
    second.start()
    wait_same(first, second, 3)


def test_replicate_is_idempotent(services):
    _, (first, second) = services
    buy(first)
    wait_same(first, second, 1)
    response = requests.put(f"{second.url}/replicate", json=order_log(first), timeout=5)
    assert response.status_code == 200
    assert len(order_log(second)) == 1
