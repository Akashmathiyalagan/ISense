import os
import sys
import threading
import time
from typing import Any, Dict, Optional, Tuple


CACHE_TTL_CONFIG: Dict[str, float] = {
    "bis_search": float(os.getenv("CACHE_TTL_BIS_SEARCH", "300")),
    "autocomplete": float(os.getenv("CACHE_TTL_AUTOCOMPLETE", "60")),
    "regulatory_ref": float(os.getenv("CACHE_TTL_REGULATORY_REF", "300")),
    "static_config": float(os.getenv("CACHE_TTL_STATIC_CONFIG", "600")),
}


class TTLCache:
    """Thread-safe in-memory TTL cache with hit/miss/eviction metrics and namespace isolation."""

    def __init__(self, max_entries: Optional[int] = None):
        env_max = int(os.getenv("CACHE_MAX_ENTRIES", "500"))
        self._max_entries = max(10, int(max_entries if max_entries is not None else env_max))
        self._lock = threading.RLock()
        self._store: Dict[Tuple[str, str], Tuple[float, Any]] = {}
        self._hits = 0
        self._misses = 0
        self._evictions = 0

    def _prune_expired(self, now: float) -> None:
        expired = [k for k, (exp, _) in self._store.items() if exp <= now]
        for k in expired:
            self._store.pop(k, None)

    def get(self, namespace: str, key: str) -> Optional[Any]:
        try:
            now = time.monotonic()
            full_key = (namespace, key)
            with self._lock:
                entry = self._store.get(full_key)
                if entry is None:
                    self._misses += 1
                    return None
                expires_at, value = entry
                if expires_at <= now:
                    self._store.pop(full_key, None)
                    self._misses += 1
                    return None
                self._hits += 1
                return value
        except Exception:
            return None

    def set(self, namespace: str, key: str, value: Any, ttl_seconds: Optional[float] = None) -> None:
        ttl = float(ttl_seconds if ttl_seconds is not None else CACHE_TTL_CONFIG.get(namespace, 120.0))
        if ttl <= 0:
            return
        try:
            now = time.monotonic()
            full_key = (namespace, key)
            with self._lock:
                self._prune_expired(now)
                if full_key not in self._store and len(self._store) >= self._max_entries:
                    oldest_key = min(self._store.items(), key=lambda item: item[1][0])[0]
                    self._store.pop(oldest_key, None)
                    self._evictions += 1
                self._store[full_key] = (now + ttl, value)
        except Exception:
            pass

    def invalidate_prefix(self, namespace: str, prefix: str = "") -> int:
        with self._lock:
            keys_to_remove = [
                k for k in self._store
                if k[0] == namespace and k[1].startswith(prefix)
            ]
            for k in keys_to_remove:
                self._store.pop(k, None)
            return len(keys_to_remove)

    def clear(self, namespace: Optional[str] = None) -> int:
        with self._lock:
            if namespace is None or namespace == "all":
                count = len(self._store)
                self._store.clear()
                return count
            keys_to_remove = [k for k in self._store if k[0] == namespace]
            for k in keys_to_remove:
                self._store.pop(k, None)
            return len(keys_to_remove)

    def stats(self) -> Dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            self._prune_expired(now)
            total_requests = self._hits + self._misses
            hit_rate = round((self._hits / total_requests) * 100, 1) if total_requests > 0 else 0.0
            namespaces: Dict[str, int] = {}
            approx_bytes = 0
            for (ns, k), (_, val) in self._store.items():
                namespaces[ns] = namespaces.get(ns, 0) + 1
                approx_bytes += sys.getsizeof(k) + sys.getsizeof(val)
            return {
                "status": "active",
                "entries": len(self._store),
                "maxEntries": self._max_entries,
                "hits": self._hits,
                "misses": self._misses,
                "evictions": self._evictions,
                "hitRatePercent": hit_rate,
                "approxBytes": approx_bytes,
                "namespaces": namespaces,
                "ttlConfigSeconds": dict(CACHE_TTL_CONFIG),
            }


app_cache = TTLCache()
