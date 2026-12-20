"""Client-facing REST gateway for Bazar.com."""
import logging
import os
from urllib.parse import quote

import requests
from flask import Flask, jsonify

from cache import LRUCache
from load_balancer import RoundRobin

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)

# Comma-separated replica URLs, one balancer per service.
catalog_replicas = RoundRobin(os.getenv("CATALOG_URLS", "http://127.0.0.1:5001"))
order_replicas = RoundRobin(os.getenv("ORDER_URLS", "http://127.0.0.1:5002"))

CACHE_ENABLED = os.getenv("CACHE_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
cache = LRUCache(int(os.getenv("CACHE_SIZE", "5")))


def call_backend(replicas, path, method="GET"):
    """Send a request to the next replica and return its JSON body and status.

    If a replica is down, a read is retried on the other one. A purchase is
    never retried: the first replica may have sold the book before failing,
    so a second attempt could sell it twice.
    """
    targets = replicas.order()
    if method != "GET":
        targets = targets[:1]

    for url in targets:
        try:
            response = requests.request(method, url + path, timeout=8)
        except requests.RequestException as exc:
            app.logger.warning("%s %s -> %s failed: %s", method, path, url, exc)
            continue

        app.logger.info("%s %s -> %s", method, path, url)
        try:
            return response.json(), response.status_code
        except ValueError:
            app.logger.error("Non-JSON response from backend %s", url)
            return {"error": "Invalid backend response"}, 502

    return {"error": "Backend service unavailable"}, 503


def forward(replicas, path, method="GET"):
    body, status = call_backend(replicas, path, method)
    return jsonify(body), status


@app.get("/health")
def health():
    return jsonify({"service": "frontend", "status": "ok"})


@app.get("/search/<topic>")
def search(topic):
    app.logger.info("Frontend search requested: %s", topic)
    return forward(catalog_replicas, "/search/" + quote(topic, safe=""))


@app.get("/info/<int:item_number>")
def info(item_number):
    app.logger.info("Frontend book info requested: %s", item_number)
    if not CACHE_ENABLED:
        body, status = call_backend(catalog_replicas, f"/info/{item_number}")
        return jsonify(body), status, {"X-Cache": "OFF"}

    body = cache.get(item_number)
    if body is not None:
        app.logger.info("Cache hit: book %s", item_number)
        return jsonify(body), 200, {"X-Cache": "HIT"}

    version = cache.version(item_number)
    body, status = call_backend(catalog_replicas, f"/info/{item_number}")
    if status == 200:
        cache.put(item_number, body, version)
    app.logger.info("Cache miss: book %s", item_number)
    return jsonify(body), status, {"X-Cache": "MISS"}


@app.delete("/cache/<int:item_number>")
def invalidate(item_number):
    removed = cache.invalidate(item_number)
    app.logger.info("Cache invalidate: book %s (%s)", item_number,
                    "removed" if removed else "not cached")
    if removed:
        return jsonify({"item_number": item_number, "invalidated": True}), 200
    return jsonify({"item_number": item_number, "invalidated": False}), 404


@app.post("/purchase/<int:item_number>")
def purchase(item_number):
    app.logger.info("Frontend purchase requested: %s", item_number)
    return forward(order_replicas, f"/purchase/{item_number}", method="POST")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
