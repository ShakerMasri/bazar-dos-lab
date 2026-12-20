import logging
import os
import sqlite3
import time
from threading import Lock, Thread

import requests

from database import DB_PATH

log = logging.getLogger("replication")

PEER_URL = os.getenv("PEER_URL", "").rstrip("/")
COLUMNS = ("id", "book_id", "book_title", "price", "status", "created_at")

missed = set()
missed_lock = Lock()


def read_orders(order_ids=None):
    query = f"SELECT {', '.join(COLUMNS)} FROM orders"
    args = ()
    if order_ids is not None:
        query += f" WHERE id IN ({', '.join('?' * len(order_ids))})"
        args = tuple(order_ids)
    connection = sqlite3.connect(DB_PATH, timeout=10)
    try:
        rows = connection.execute(query + " ORDER BY created_at, id", args).fetchall()
    finally:
        connection.close()
    return [dict(zip(COLUMNS, row)) for row in rows]


def apply_orders(orders):
    connection = sqlite3.connect(DB_PATH, timeout=10)
    try:
        connection.executemany(
            f"INSERT OR IGNORE INTO orders ({', '.join(COLUMNS)}) "
            f"VALUES ({', '.join(':' + c for c in COLUMNS)})",
            orders,
        )
        connection.commit()
    finally:
        connection.close()


def _send(order_ids):
    orders = read_orders(sorted(order_ids))
    if orders:
        requests.put(f"{PEER_URL}/replicate", json=orders, timeout=2).raise_for_status()
    log.info("replicated %s order(s) to %s", len(orders), PEER_URL)


def copy_to_peer(order_id):
    if not PEER_URL:
        return
    with missed_lock:
        if missed:
            missed.add(order_id)
            return
    try:
        _send([order_id])
    except requests.RequestException as exc:
        with missed_lock:
            missed.add(order_id)
        log.warning("peer missed order %s: %s", order_id, exc)


def resend_missed():
    while True:
        time.sleep(1)
        with missed_lock:
            pending = set(missed)
        if not pending:
            continue
        try:
            requests.get(f"{PEER_URL}/health", timeout=2).raise_for_status()
            _send(pending)
            with missed_lock:
                missed.difference_update(pending)
            log.info("peer is up to date again")
        except requests.RequestException:
            pass


def copy_from_peer():
    try:
        response = requests.get(f"{PEER_URL}/orders", timeout=2)
        response.raise_for_status()
        apply_orders(response.json())
        log.info("copied %s order(s) from %s", len(response.json()), PEER_URL)
    except requests.RequestException:
        log.warning("peer %s not reachable yet", PEER_URL)


def sync_loop():
    copy_from_peer()
    resend_missed()


def start():
    if not PEER_URL:
        return
    with missed_lock:
        missed.update(order["id"] for order in read_orders())
    Thread(target=sync_loop, daemon=True).start()
