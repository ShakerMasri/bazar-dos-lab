"""Server push: the catalog tells the frontend cache to drop a changed book."""
import logging
import os

import requests

log = logging.getLogger("invalidation")

# Where the cache lives. Empty means there is no cache to keep consistent.
CACHE_URL = os.getenv("CACHE_URL", "").rstrip("/")


def invalidate(item_number):
    """Ask the cache to remove one book, and wait until it answers.

    Raises requests.RequestException if a running cache did not confirm, since
    it may then still be serving the old value.
    """
    if not CACHE_URL:
        return
    try:
        # 3 s to connect (Windows needs 2 s to report a closed port), 1 s to answer.
        response = requests.delete(
            f"{CACHE_URL}/cache/{item_number}", timeout=(3, 1)
        )
    except requests.Timeout:
        raise
    except requests.ConnectionError:
        # The frontend is not running. Its cache is in memory, so it is gone too.
        log.warning("cache is down, nothing to invalidate for book %s", item_number)
        return
    # 404 is fine: the book is not in the cache.
    if response.status_code >= 500:
        response.raise_for_status()
    log.info("invalidate book %s -> HTTP %s", item_number, response.status_code)
