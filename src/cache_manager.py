# ===========================================================================
#  cache_manager.py — 執行緒安全 TTL 快取（沿用 v1 架構）
#
#  職責：
#    - 提供 get_or_fetch()：取得快取，若未命中則呼叫 fetcher 並儲存
#    - Dog-pile 防護：同一個 key 只讓一個執行緒去打 API，其餘等待
#    - 分離 ETA 快取（短 TTL，30s）和靜態資料快取（長 TTL，3600s）
# ===========================================================================

import time
import threading
import logging
from typing import Any, Callable, Dict, Optional, Tuple

from config.settings import ETA_CACHE_TTL, CACHE_LOCK_TIMEOUT

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
#  快取結構：{ key: (data, expire_ts) }
# ---------------------------------------------------------------------------
_eta_cache:    Dict[str, Tuple[Any, float]] = {}
_static_cache: Dict[str, Tuple[Any, float]] = {}

# 每個 key 一把鎖，防止 dog-pile
_key_locks:    Dict[str, threading.Lock] = {}
_meta_lock = threading.Lock()   # 保護 _key_locks dict 本身


def _get_key_lock(key: str) -> threading.Lock:
    """取得（或建立）指定 key 的鎖。"""
    with _meta_lock:
        if key not in _key_locks:
            _key_locks[key] = threading.Lock()
        return _key_locks[key]


class CacheManager:
    """
    靜態方法快取管理器。

    使用範例:
        data = CacheManager.get_or_fetch("307", BusCrawler.get_route_data)
    """

    # ------------------------------------------------------------------ #
    #  ETA 快取（短 TTL）                                                  #
    # ------------------------------------------------------------------ #

    @staticmethod
    def get_or_fetch(key: str, fetcher: Callable[[str], Any]) -> Optional[Any]:
        """
        取得 ETA 快取，若未命中（或已過期）則呼叫 fetcher 抓取後儲存。

        Dog-pile 防護：同一個 key 只有一個執行緒執行 fetch，
        其餘執行緒在鎖上等待後直接讀取已更新的快取。
        """
        # 快路徑：命中且未過期 → 直接回傳
        cached = _eta_cache.get(key)
        if cached and time.time() < cached[1]:
            return cached[0]

        lock = _get_key_lock(key)
        acquired = lock.acquire(timeout=CACHE_LOCK_TIMEOUT)
        if not acquired:
            logger.warning(f"Cache lock timeout for key '{key}', returning stale data")
            return cached[0] if cached else None

        try:
            # 取得鎖後再檢查一次（其他執行緒可能剛更新完）
            cached = _eta_cache.get(key)
            if cached and time.time() < cached[1]:
                return cached[0]

            data = fetcher(key)
            if data is not None:
                _eta_cache[key] = (data, time.time() + ETA_CACHE_TTL)
            return data
        finally:
            lock.release()

    @staticmethod
    def get_cached_eta(key: str) -> Optional[Any]:
        """只讀取快取，不觸發 fetch（用於確認是否已預熱）。"""
        cached = _eta_cache.get(key)
        if cached and time.time() < cached[1]:
            return cached[0]
        return None

    @staticmethod
    def set_eta(key: str, data: Any) -> None:
        """直接寫入 ETA 快取（供並行 fetch 後批次寫入用）。"""
        _eta_cache[key] = (data, time.time() + ETA_CACHE_TTL)

    # ------------------------------------------------------------------ #
    #  靜態資料快取（長 TTL，3600s）                                         #
    # ------------------------------------------------------------------ #

    @staticmethod
    def get_cached_static(key: str) -> Optional[Any]:
        cached = _static_cache.get(key)
        if cached and time.time() < cached[1]:
            return cached[0]
        return None

    @staticmethod
    def set_static(key: str, data: Any, ttl: int = 3600) -> None:
        _static_cache[key] = (data, time.time() + ttl)
