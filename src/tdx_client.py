# ===========================================================================
#  tdx_client.py — TDX (運輸資料流通服務平台) API 客戶端 v2
#
#  相比 v1 的變更：
#    - 移除對 GraphEngine / crawler_core 的耦合
#    - 新增 get_estimated_arrival_for_stop()：直接查單一站牌 ETA
#    - 其餘 OAuth2、重試邏輯與 v1 相同
# ===========================================================================

import os
import time
import threading
import logging
import math
import requests
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# TDX 認證端點
_AUTH_URL = "https://tdx.transportdata.tw/auth/realms/TDXConnect/protocol/openid-connect/token"
# TDX 公車 API 基礎 URL
_BUS_BASE  = "https://tdx.transportdata.tw/api/basic/v2/Bus"


class TDXClient:
    """
    TDX API 客戶端。

    使用方式:
        client = TDXClient()
        etas = client.get_estimated_arrival("307")
    """

    def __init__(
        self,
        client_id:     Optional[str] = None,
        client_secret: Optional[str] = None,
    ):
        self.client_id     = client_id     or os.getenv("TDX_CLIENT_ID")
        self.client_secret = client_secret or os.getenv("TDX_CLIENT_SECRET")

        if not self.client_id or not self.client_secret:
            raise ValueError(
                "TDX_CLIENT_ID and TDX_CLIENT_SECRET must be set "
                "in environment variables or passed to constructor."
            )

        self.access_token: Optional[str] = None
        self.token_expiry: float = 0.0
        self._auth_lock = threading.Lock()

    # ------------------------------------------------------------------ #
    #  OAuth2 認證                                                          #
    # ------------------------------------------------------------------ #

    def _get_auth_header(self) -> Dict[str, str]:
        """取得帶有效 Bearer Token 的 HTTP Header（double-check lock）。"""
        if self.access_token is None or time.time() >= self.token_expiry:
            with self._auth_lock:
                if self.access_token is None or time.time() >= self.token_expiry:
                    self._authenticate()
        return {
            "authorization": f"Bearer {self.access_token}",
            "Accept-Encoding": "gzip",
        }

    def _authenticate(self) -> None:
        """向 TDX 請求新的 Access Token（Client Credentials）。"""
        resp = requests.post(
            _AUTH_URL,
            data={
                "grant_type":    "client_credentials",
                "client_id":     self.client_id,
                "client_secret": self.client_secret,
            },
            timeout=10,
        )
        resp.raise_for_status()
        token_data = resp.json()
        self.access_token = token_data["access_token"]
        expires_in = token_data.get("expires_in", 86400)
        self.token_expiry = time.time() + expires_in - 60
        logger.info("TDX authentication successful.")

    # ------------------------------------------------------------------ #
    #  公車 API 端點                                                         #
    # ------------------------------------------------------------------ #

    def get_estimated_arrival(
        self,
        route_name: str,
        city: str = "Taipei",
    ) -> List[Dict[str, Any]]:
        """
        取得指定路線全部站牌的即時到站預估 (A2 資料)。

        回傳欄位重點：
            StopUID      — 站牌唯一識別碼
            StopName.Zh_tw — 站牌中文名
            EstimateTime — 預估到站秒數（null = 無資料）
            StopStatus   — 0=正常, 1=尚未發車, 2=已過站, 3=末班車
            Direction    — 0=去程, 1=返程
        """
        url = f"{_BUS_BASE}/EstimatedTimeOfArrival/City/{city}/{route_name}"
        return self._request(url, {"$format": "JSON"})

    def get_stops(
        self,
        route_name: str,
        city: str = "Taipei",
    ) -> List[Dict[str, Any]]:
        """取得指定路線站序（含 GPS 座標）。"""
        url = f"{_BUS_BASE}/StopOfRoute/City/{city}/{route_name}"
        return self._request(url, {"$format": "JSON"})

    def get_route_frequency(
        self,
        route_name: str,
        city: str = "Taipei",
    ) -> List[Dict[str, Any]]:
        """取得班距資訊（最小/最大班距分鐘數）。"""
        url = f"{_BUS_BASE}/Route/Frequency/City/{city}/{route_name}"
        return self._request(url, {"$format": "JSON"})

    # ------------------------------------------------------------------ #
    #  v2 新增：為單一站牌找最快 ETA                                         #
    # ------------------------------------------------------------------ #

    def find_eta_for_stop(
        self,
        route_name:     str,
        stop_name:      str,
        stop_lat:       Optional[float] = None,
        stop_lon:       Optional[float] = None,
        city:           str = "Taipei",
        direction_hint: Optional[int] = None,   # 0=去程, 1=返程, None=雙向
    ) -> Optional[int]:
        """
        在指定路線的 ETA 列表裡找到 stop_name 對應的最小等候秒數。

        匹配策略（按優先序）:
          1. 完整站名精確比對
          2. 正規化後比對（台↔臺、去括號、去「捷運」前綴）
          3. 前 2 字 prefix 比對
          4. GPS 距離最近（若提供 stop_lat/lon）

        Returns:
            最小 EstimateTime（秒），找不到或無有效資料時回傳 None
        """
        all_etas = self.get_estimated_arrival(route_name, city)
        if not all_etas:
            return None

        # 若有方向提示先過濾
        if direction_hint is not None:
            all_etas = [e for e in all_etas if e.get("Direction") == direction_hint]

        candidates: List[int] = []

        name_variants = _normalize_stop_name(stop_name)

        for record in all_etas:
            tdx_name  = record.get("StopName", {}).get("Zh_tw", "")
            tdx_uid   = record.get("StopUID", "")
            eta_sec   = record.get("EstimateTime")
            status    = record.get("StopStatus", -1)

            # 跳過無效狀態（已過站 / 末班已過）
            if status in (2, 3):
                continue
            if eta_sec is None or int(eta_sec) < 0:
                continue

            # 站名匹配
            matched = False

            # Strategy 1 & 2：精確 / 正規化後比對
            tdx_variants = _normalize_stop_name(tdx_name)
            for v1 in name_variants:
                for v2 in tdx_variants:
                    if v1 == v2 or v1 in v2 or v2 in v1:
                        matched = True
                        break
                if matched:
                    break

            # Strategy 3：前 2 字 prefix
            if not matched and len(stop_name) >= 2:
                prefix = stop_name[:2]
                if tdx_name.startswith(prefix):
                    matched = True

            if matched:
                candidates.append(int(eta_sec))

        # Strategy 4：GPS 距離兜底（若還是找不到）
        if not candidates and stop_lat is not None and stop_lon is not None:
            best_dist = float("inf")
            best_eta  = None

            # 需要站牌 GPS：另查 get_stops
            stops_geo = self.get_stops(route_name, city)
            stop_map: Dict[str, Tuple[float, float]] = {}
            for s in stops_geo:
                uid = s.get("StopUID", "")
                pos = s.get("StopPosition", {})
                lat = pos.get("PositionLat")
                lon = pos.get("PositionLon")
                if uid and lat and lon:
                    stop_map[uid] = (lat, lon)

            for record in all_etas:
                uid     = record.get("StopUID", "")
                eta_sec = record.get("EstimateTime")
                status  = record.get("StopStatus", -1)
                if status in (2, 3) or eta_sec is None or int(eta_sec) < 0:
                    continue
                pos = stop_map.get(uid)
                if pos:
                    dist = _haversine_m(stop_lat, stop_lon, pos[0], pos[1])
                    if dist < best_dist:
                        best_dist = dist
                        best_eta  = int(eta_sec)

            # 只信任 200m 以內的最近站
            if best_eta is not None and best_dist <= 200:
                logger.debug(
                    f"GPS fallback matched stop within {best_dist:.0f}m "
                    f"for route={route_name}"
                )
                candidates.append(best_eta)

        return min(candidates) if candidates else None

    # ------------------------------------------------------------------ #
    #  底層 HTTP 請求（含自動重試）                                           #
    # ------------------------------------------------------------------ #

    def _request(
        self,
        url:         str,
        params:      Dict[str, Any],
        max_retries: int = 3,
    ) -> List[Any]:
        """
        GET + 自動重試：
          - 429 → 指數退避 (2/4/8s)
          - 5xx → 固定 2s 重試
          - Timeout → 固定 2s 重試
        """
        for attempt in range(max_retries + 1):
            try:
                headers  = self._get_auth_header()
                response = requests.get(url, headers=headers, params=params, timeout=10)

                if response.status_code == 429:
                    if attempt < max_retries:
                        wait = 2 ** (attempt + 1)
                        logger.warning(f"Rate limited (429). Retry {attempt+1}/{max_retries} in {wait}s")
                        time.sleep(wait)
                        continue

                response.raise_for_status()
                return response.json()

            except requests.exceptions.Timeout:
                logger.warning(f"Timeout for {url} (attempt {attempt+1}/{max_retries})")
                if attempt < max_retries:
                    time.sleep(2)
                    continue
                return []

            except requests.RequestException as e:
                logger.error(f"Request failed: {url} → {e}")
                if (
                    e.response is not None
                    and e.response.status_code >= 500
                    and attempt < max_retries
                ):
                    time.sleep(2)
                    continue
                return []

        return []


# ---------------------------------------------------------------------------
#  站名正規化工具函數（模組級，供 route_parser.py 共用）
# ---------------------------------------------------------------------------

def _normalize_stop_name(name: str) -> List[str]:
    """
    產生站名的所有正規化變體（用於模糊匹配 TDX 站名）。

    處理規則：
      1. 台 ↔ 臺（互換）
      2. 去掉「捷運」前綴
      3. 去掉括號及括號內容，例如「國父紀念館(仁愛路)」→「國父紀念館」
      4. 去掉「站」結尾
    """
    import re

    variants = set()
    variants.add(name)

    # 台 ↔ 臺
    variants.add(name.replace("台", "臺"))
    variants.add(name.replace("臺", "台"))

    cleaned = set()
    for v in variants:
        # 去括號
        no_paren = re.sub(r"[（(][^）)]*[）)]", "", v).strip()
        cleaned.add(no_paren)

        # 去「捷運」前綴
        if v.startswith("捷運"):
            no_prefix = v[2:]
            cleaned.add(no_prefix)
            cleaned.add(no_prefix.replace("台", "臺"))
            cleaned.add(no_prefix.replace("臺", "台"))
            no_paren2 = re.sub(r"[（(][^）)]*[）)]", "", no_prefix).strip()
            cleaned.add(no_paren2)
            # 去掉前綴後也嘗試去「站」結尾
            if no_prefix.endswith("站"):
                no_prefix_no_station = no_prefix[:-1]
                cleaned.add(no_prefix_no_station)
                cleaned.add(no_prefix_no_station.replace("台", "臺"))
                cleaned.add(no_prefix_no_station.replace("臺", "台"))

        # 去「站」結尾
        if v.endswith("站"):
            cleaned.add(v[:-1])

    variants.update(cleaned)
    return list(filter(None, variants))  # 過濾空字串


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """計算兩個 GPS 座標之間的距離（公尺）。"""
    R = 6_371_000  # 地球半徑（公尺）
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi  = math.radians(lat2 - lat1)
    dlam  = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
