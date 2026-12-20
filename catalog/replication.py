"""Primary-backup replication between the two catalog replicas.

The primary orders all writes. After each local write it sends the book's new
state to the backup and waits for the answer before replying to the client.
"""
import logging
import os
import sqlite3
import time
from threading import Lock, Thread

import requests

from cache_client import invalidate
from database import DB_PATH

log = logging.getLogger("replication")

# Set on the backup only: where the primary is.
PRIMARY_URL = os.getenv("PRIMARY_URL", "").rstrip("/")
# Set on the primary only: where the backup is.
BACKUP_URL = os.getenv("BACKUP_URL", "").rstrip("/")

IS_BACKUP = bool(PRIMARY_URL)

# Held by the primary for a whole write (local write + copy to the backup), so
# the backup receives the writes in the same order the primary made them.
write_lock = Lock()

# Books whose latest state has not reached the backup. Guarded by write_lock.
missed = set()
backup_down = False


def read_state(item_number=None):
    """Return [{id, quantity, price}] for one book, or for all books."""
    query = "SELECT id, quantity, price FROM books"
    args = ()
    if item_number is not None:
        query += " WHERE id = ?"
        args = (item_number,)
    connection = sqlite3.connect(DB_PATH, timeout=5)
    try:
        rows = connection.execute(query, args).fetchall()
    finally:
        connection.close()
    return [{"id": r[0], "quantity": r[1], "price": r[2]} for r in rows]


def apply_state(books):
    """Overwrite local books with the primary's values.

    These are final values ("quantity is 3"), not changes ("subtract 1"), so
    receiving the same message twice is harmless.
    """
    connection = sqlite3.connect(DB_PATH, timeout=5)
    try:
        connection.executemany(
            "UPDATE books SET quantity = :quantity, price = :price WHERE id = :id",
            books,
        )
        connection.commit()
    finally:
        connection.close()


def _send(item_numbers):
    """Send the current state of some books to the backup. Raises if it fails."""
    states = [book for book in read_state() if book["id"] in set(item_numbers)]
    requests.put(f"{BACKUP_URL}/replicate", json=states, timeout=2).raise_for_status()
    log.info("replicated %s to %s", states, BACKUP_URL)


def copy_to_backup(item_number):
    """Primary: copy a finished write to the backup. Call with write_lock held.

    If the backup is down the sale still goes through. The book is remembered
    in `missed` and resend_missed() delivers it later.
    """
    global backup_down
    if not BACKUP_URL:
        return
    if backup_down:
        # Backup already known to be down: do not make every buyer wait for it.
        missed.add(item_number)
        return
    pending = missed | {item_number}
    try:
        _send(pending)
    except requests.RequestException as exc:
        backup_down = True
        missed.update(pending)
        log.warning("backup missed book %s: %s", item_number, exc)
        return
    missed.clear()
    for other in pending - {item_number}:
        try:
            invalidate(other)
        except requests.RequestException:
            missed.add(other)


def resend_missed():
    """Primary: background loop that delivers missed writes to the backup."""
    global backup_down
    while True:
        time.sleep(1)
        if not missed:
            continue
        try:
            # Checked without the lock, so a dead backup never blocks buyers.
            requests.get(f"{BACKUP_URL}/health", timeout=2).raise_for_status()
            with write_lock:
                pending = set(missed)
                _send(pending)
                backup_down = False
                for item_number in sorted(pending):
                    # The cache may hold an old value read from the backup.
                    invalidate(item_number)
                    missed.discard(item_number)
            log.info("backup is up to date again")
        except requests.RequestException:
            pass  # still down, try again on the next round


def copy_from_primary():
    """Backup: copy everything from the primary before serving any request."""
    while True:
        try:
            response = requests.get(f"{PRIMARY_URL}/snapshot", timeout=2)
            response.raise_for_status()
            apply_state(response.json())
            log.info("copied the catalog from %s", PRIMARY_URL)
            return
        except requests.RequestException:
            log.warning("waiting for the primary at %s", PRIMARY_URL)
            time.sleep(1)


def start():
    """Run once at startup, after the database exists."""
    if IS_BACKUP:
        copy_from_primary()
    elif BACKUP_URL:
        # After a restart we no longer know what the backup missed: resend all.
        missed.update(book["id"] for book in read_state())
        Thread(target=resend_missed, daemon=True).start()
