
from flask import Flask, g, jsonify, make_response, request
import logging
import os
import sqlite3
import time

import requests

import replication
from cache_client import invalidate
from database import DB_PATH, init_db

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)

# Which replica this process is. Both replicas run this same code.
REPLICA_NAME = os.getenv("REPLICA_NAME", "catalog")

init_db()
replication.start()


@app.get("/health")
def health():
    return jsonify({
        "service": "catalog",
        "replica": REPLICA_NAME,
        "role": "backup" if replication.IS_BACKUP else "primary",
        "status": "ok"
    })


@app.get("/search/<topic>")
def search(topic):
    connection = sqlite3.connect(DB_PATH)

    try:
        cursor = connection.execute(
            "SELECT id, title FROM books WHERE topic = ?",
            (topic,)
        )
        rows = cursor.fetchall()
    finally:
        connection.close()

    books = [
        {"id": row[0], "title": row[1]}
        for row in rows
    ]

    return jsonify(books)


@app.get("/info/<int:item_number>")
def info(item_number):
    connection = sqlite3.connect(DB_PATH)

    try:
        cursor = connection.execute(
            "SELECT title, quantity, price FROM books WHERE id = ?",
            (item_number,)
        )
        row = cursor.fetchone()
    finally:
        connection.close()

    if row is None:
        return jsonify({"error": "Book not found"}), 404

    return jsonify({
        "title": row[0],
        "quantity": row[1],
        "price": row[2]
    })


@app.get("/snapshot")
def snapshot():
    """Internal: a starting backup copies the whole catalog from here."""
    return jsonify(replication.read_state())


@app.put("/replicate")
def replicate():
    """Internal: the backup receives finished writes from the primary."""
    if not replication.IS_BACKUP:
        return jsonify({"error": "Only the backup accepts replicated writes"}), 403
    replication.apply_state(request.get_json())
    return jsonify({"message": "Replicated"})


def timed(name, function, *args):
    """Call a function and add its time to this request's timings (ms)."""
    start = time.perf_counter()
    try:
        return function(*args)
    finally:
        elapsed = (time.perf_counter() - start) * 1000
        g.timings[name] = g.timings.get(name, 0) + elapsed


@app.patch("/update/<int:item_number>")
def update(item_number):
    data = request.get_json(silent=True)

    # The backup never writes on its own: it passes the write to the primary.
    if replication.IS_BACKUP:
        try:
            response = requests.patch(
                f"{replication.PRIMARY_URL}/update/{item_number}",
                json=data, timeout=4,
            )
            return jsonify(response.json()), response.status_code
        except (requests.RequestException, ValueError):
            app.logger.exception("Could not pass the write to the primary")
            return jsonify({"error": "Primary catalog unavailable"}), 503

    g.timings = {}
    start = time.perf_counter()

    # One write at a time: clear the cache, change our database, copy to the backup.
    with replication.write_lock:
        try:
            result = write_locally(item_number, data)
        except requests.RequestException:
            # Nothing was written yet, so refusing keeps everything consistent.
            app.logger.exception("Cache did not confirm the invalidate")
            return jsonify({"error": "Cache unavailable, nothing was changed"}), 503

        status = result[1] if isinstance(result, tuple) else 200
        if status == 200:
            timed("replicate", replication.copy_to_backup, item_number)
            # Again after the write: a reader that came between the first
            # invalidate and the write has put the old value back in the cache.
            try:
                timed("invalidate", invalidate, item_number)
            except requests.RequestException:
                app.logger.exception("Second invalidate failed for %s", item_number)

    # Report where the time went, for the performance measurements.
    g.timings["total"] = (time.perf_counter() - start) * 1000
    response = make_response(result)
    response.headers["Server-Timing"] = ", ".join(
        f"{name};dur={value:.3f}" for name, value in g.timings.items()
    )
    return response


def write_locally(item_number, data):
    """Validate one update and apply it to this replica's own database."""
    # Handle price updates
    if isinstance(data, dict) and set(data) == {"price"}:
        price = data["price"]

        if type(price) is not int or price < 0:
            return jsonify({"error": "Price must be a non-negative integer"}), 400

        timed("invalidate", invalidate, item_number)  # the lab requires this before any write
        connection = sqlite3.connect(DB_PATH, timeout=5)

        try:
            cursor = connection.execute(
                "UPDATE books SET price = ? WHERE id = ?",
                (price, item_number)
            )

            if cursor.rowcount == 0:
                return jsonify({"error": "Book not found"}), 404

            connection.commit()
        finally:
            connection.close()

        return jsonify({
            "message": "Price updated",
            "price": price
        })


    # Validate the request
    if not isinstance(data, dict) or set(data) != {"stock_delta"}:
        return jsonify({"error": "Provide stock_delta"}), 400

    delta = data["stock_delta"]

    if type(delta) is not int or delta == 0:
        return jsonify({"error": "stock_delta must be a nonzero integer"}), 400

    timed("invalidate", invalidate, item_number)  # the lab requires this before any write
    connection = sqlite3.connect(DB_PATH, timeout=5)

    try:
        # Atomically update stock without allowing negative quantity
        cursor = connection.execute(
            """UPDATE books
               SET quantity = quantity + ?
               WHERE id = ? AND quantity + ? >= 0""",
            (delta, item_number, delta)
        )

        if cursor.rowcount == 0:
            book = connection.execute(
                "SELECT id FROM books WHERE id = ?",
                (item_number,)
            ).fetchone()

            if book is None:
                return jsonify({"error": "Book not found"}), 404

            return jsonify({"error": "Insufficient stock"}), 409

        row = connection.execute(
            "SELECT quantity FROM books WHERE id = ?",
            (item_number,)
        ).fetchone()

        connection.commit()

    finally:
        connection.close()

    return jsonify({
        "message": "Stock updated",
        "quantity": row[0]
    })



if __name__ == "__main__":
    app.run(port=5001)
