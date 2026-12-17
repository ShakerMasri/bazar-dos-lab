"""Client-facing REST gateway for Bazar.com."""
import logging
import os
from urllib.parse import quote

import requests
from flask import Flask, jsonify

from load_balancer import RoundRobin

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)

# Comma-separated replica URLs, one balancer per service.
catalog_replicas = RoundRobin(os.getenv("CATALOG_URLS", "http://127.0.0.1:5001"))
order_replicas = RoundRobin(os.getenv("ORDER_URLS", "http://127.0.0.1:5002"))


def forward(replicas, path, method="GET"):
    """Send a request to the next replica and return its status and JSON body.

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
            return jsonify(response.json()), response.status_code
        except ValueError:
            app.logger.error("Non-JSON response from backend %s", url)
            return jsonify({"error": "Invalid backend response"}), 502

    return jsonify({"error": "Backend service unavailable"}), 503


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
    return forward(catalog_replicas, f"/info/{item_number}")


@app.post("/purchase/<int:item_number>")
def purchase(item_number):
    app.logger.info("Frontend purchase requested: %s", item_number)
    return forward(order_replicas, f"/purchase/{item_number}", method="POST")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
