
# gmaps_client.py — Google Maps Directions API 封裝


import logging
import os
from datetime import datetime
from typing import List, Optional

import googlemaps

from config.settings import GOOGLE_MAPS_API_KEY, GMAPS_ALTERNATIVES

logger = logging.getLogger(__name__)

# 台北市 + 新北市的 Bounding Box（供 geocoding 地名匹配偏稏用）
# SW: 新北西南角  NE: 台北東北角
_TAIPEI_BOUNDS = {
    "southwest": {"lat": 24.955, "lng": 121.355},
    "northeast": {"lat": 25.210, "lng": 121.680},
}

_gmaps: Optional[googlemaps.Client] = None

if GOOGLE_MAPS_API_KEY:
    try:
        _gmaps = googlemaps.Client(key=GOOGLE_MAPS_API_KEY)
        logger.info("Google Maps client initialized.")
    except Exception as e:
        logger.error(f"Failed to initialize Google Maps client: {e}")
else:
    logger.warning("GOOGLE_MAPS_API_KEY not set. GmapsClient will be unavailable.")


class GmapsClient:
    """
    Google Maps Directions API 封裝。

    回傳 raw directions_result（list of route dicts）供 route_parser.py 解析。
    所有錯誤一律回傳 None，由呼叫方決定如何處理。
    """

    @classmethod
    def get_directions(
        cls,
        origin:         str,
        destination:    str,
        mode:           str = "transit",            # "bus" | "metro" | "transit"
        departure_time: Optional[datetime] = None,  # None → 使用當下時間
        alternatives:   bool = GMAPS_ALTERNATIVES,
    ) -> Optional[List[dict]]:
        """
        呼叫 Google Maps Directions API，取得大眾運輸路線。

        Args:
            origin:         起點（任意地址、地名、座標字串）
            destination:    終點（同上）
            mode:           "bus" -> transit_mode=["bus"]
                            "metro" -> transit_mode=["rail"]
                            "transit" -> 不限運具，讓 Google 自動選最快
            departure_time: 出發時間（datetime 物件）。
                            None = 用 datetime.now()
            alternatives:   是否要求備選路線（預設開啟）

        Returns:
            Google Directions API 回傳的 list of route dicts，
            或 None（API 失敗 / 找不到路線）
        """
        if not _gmaps:
            logger.error("Google Maps client not initialized (missing API key).")
            return None

        dep_time = departure_time or datetime.now()

        # transit_mode 參數：只有指定 bus/metro 才傳，否則讓 Google 自行選
        transit_mode_arg: Optional[List[str]] = None
        if mode == "bus":
            transit_mode_arg = ["bus"]
        elif mode == "metro":
            transit_mode_arg = ["rail"]
        # mode == "transit" 不傳，使用 Google 預設（最快）

        try:
            kwargs = dict(
                origin=origin,
                destination=destination,
                mode="transit",
                departure_time=dep_time,
                language="zh-TW",
                region="tw",
                alternatives=alternatives,
                bounds=_TAIPEI_BOUNDS,   # 地名解析偷程鎖台北新北
            )
            if transit_mode_arg:
                kwargs["transit_mode"] = transit_mode_arg

            result = _gmaps.directions(**kwargs)

            if not result:
                logger.info(f"Google Maps returned no routes for '{origin}' → '{destination}'")
                return None

            logger.info(
                f"Google Maps returned {len(result)} route(s) for "
                f"'{origin}' → '{destination}'"
            )
            return result

        except googlemaps.exceptions.ApiError as e:
            logger.error(f"Google Maps API error: {e}")
            return None
        except Exception as e:
            logger.error(f"Unexpected error calling Google Maps: {e}", exc_info=True)
            return None
