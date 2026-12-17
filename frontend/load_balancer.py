"""Round-robin load balancer used by the frontend."""
from threading import Lock


class RoundRobin:
    """Hands out the replicas of one service in turn: 1, 2, 1, 2, ..."""

    def __init__(self, urls):
        # "http://catalog-1:5000,http://catalog-2:5000" -> list of two URLs
        self.urls = [url.strip().rstrip("/") for url in urls.split(",") if url.strip()]
        if not self.urls:
            raise ValueError("At least one replica URL is required")
        self._next = 0
        # Flask serves requests in several threads. Without the lock, two
        # threads could read the same index and pick the same replica.
        self._lock = Lock()

    def order(self):
        """Return all replicas, starting with the one whose turn it is.

        The first is the chosen replica; the rest are fallbacks if it is down.
        """
        with self._lock:
            start = self._next
            self._next = (self._next + 1) % len(self.urls)
        return self.urls[start:] + self.urls[:start]
