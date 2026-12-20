from collections import OrderedDict
from threading import Lock


class LRUCache:
    def __init__(self, capacity):
        if capacity < 1:
            raise ValueError("The cache needs room for at least one entry")
        self.capacity = capacity
        self._entries = OrderedDict()
        self._versions = {}
        self._lock = Lock()

    def get(self, key):
        with self._lock:
            if key not in self._entries:
                return None
            self._entries.move_to_end(key)
            return self._entries[key]

    def version(self, key):
        with self._lock:
            return self._versions.get(key, 0)

    def put(self, key, value, version):
        with self._lock:
            if self._versions.get(key, 0) != version:
                return False
            self._entries[key] = value
            self._entries.move_to_end(key)
            if len(self._entries) > self.capacity:
                self._entries.popitem(last=False)
            return True

    def invalidate(self, key):
        with self._lock:
            self._versions[key] = self._versions.get(key, 0) + 1
            return self._entries.pop(key, None) is not None

    def __len__(self):
        with self._lock:
            return len(self._entries)

    def keys(self):
        with self._lock:
            return list(self._entries)
