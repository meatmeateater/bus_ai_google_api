# ===========================================================================
#  route_parser.py — Google Directions API 回傳解析器
#
#  職責：
#    1. 把 Google raw route dict 解析成乾淨的 ParsedRoute dataclass
#    2. 判斷使用者是否在站牌附近（user_is_near_stop）
#    3. 清理 Google html_instructions 成純文字步行導引
#    4. 提供站名正規化（_normalize_stop_name）給 tdx_client 共用
#
#  不做：
#    - 任何 TDX API 呼叫（交給 mcp_server.py 協調）
#    - 快取管理
# ===========================================================================

import re
import logging
import math
from dataclasses import dataclass, field
from typing import List, Optional, Union

from config.settings import NEAR_STOP_THRESHOLD_M

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
#  資料結構
# ---------------------------------------------------------------------------

@dataclass
class WalkingSegment:
    """步行段。"""
    distance_m:   int    # 步行距離（公尺）
    duration_sec: int    # 步行時間（秒）
    instruction:  str    # 去除 HTML tag 後的純文字步行導引


@dataclass
class TransitSegment:
    """
    大眾運輸段（公車或捷運）。

    vehicle_type 值：
      "BUS"    — 公車
      "SUBWAY" — 捷運（MRT/Metro）
      "TRAM"   — 輕軌
    """
    vehicle_type:        str    # "BUS" | "SUBWAY" | "TRAM"
    route_name:          str    # "307", "板南線", "藍25"
    departure_stop:      str    # 上車站名（來自 Google，可能與 TDX 不完全一致）
    departure_stop_lat:  float
    departure_stop_lon:  float
    arrival_stop:        str    # 下車站名
    arrival_stop_lat:    float
    arrival_stop_lon:    float
    num_stops:           int    # 搭幾站
    google_duration_sec: int    # Google 預估此段行車時間（秒）
    google_dep_time_unix: Optional[int] = None   # Google 預估上車的絕對時間戳（Unix）


@dataclass
class ParsedRoute:
    """解析後的完整路線。"""
    total_duration_sec:  int
    total_duration_text: str                                    # 例如 "23 分鐘"
    segments: List[Union[WalkingSegment, TransitSegment]] = field(default_factory=list)

    @property
    def first_walk_distance_m(self) -> int:
        """起點到第一個上車站的步行距離（公尺）。"""
        if self.segments and isinstance(self.segments[0], WalkingSegment):
            return self.segments[0].distance_m
        return 0  # 第一段直接是 TRANSIT → 使用者就在站牌旁

    @property
    def transit_segments(self) -> List[TransitSegment]:
        return [s for s in self.segments if isinstance(s, TransitSegment)]

    @property
    def walking_segments(self) -> List[WalkingSegment]:
        return [s for s in self.segments if isinstance(s, WalkingSegment)]


# ---------------------------------------------------------------------------
#  主解析函數
# ---------------------------------------------------------------------------

def parse_directions(raw_route: dict) -> Optional[ParsedRoute]:
    """
    把 Google Directions API 回傳的單一 route dict 解析成 ParsedRoute。

    Args:
        raw_route: directions_result[i]，即一條路線的整個 dict

    Returns:
        ParsedRoute，解析失敗時回傳 None
    """
    try:
        leg = raw_route["legs"][0]  # 我們只處理 single leg（point A → B）
    except (KeyError, IndexError) as e:
        logger.error(f"Cannot parse route: missing legs. {e}")
        return None

    total_sec  = leg.get("duration", {}).get("value", 0)
    total_text = leg.get("duration", {}).get("text", "")

    segments: List[Union[WalkingSegment, TransitSegment]] = []

    for step in leg.get("steps", []):
        travel_mode = step.get("travel_mode", "")
        duration_sec = step.get("duration", {}).get("value", 0)
        distance_m   = step.get("distance", {}).get("value", 0)

        if travel_mode == "WALKING":
            raw_instruction = step.get("html_instructions", "")
            segments.append(WalkingSegment(
                distance_m=distance_m,
                duration_sec=duration_sec,
                instruction=_clean_html(raw_instruction),
            ))

        elif travel_mode == "TRANSIT":
            td = step.get("transit_details", {})
            line = td.get("line", {})

            vehicle_type = line.get("vehicle", {}).get("type", "BUS")
            # Google 有時用 "HEAVY_RAIL" 或 "SUBWAY" 代表捷運，統一成 "SUBWAY"
            if vehicle_type in ("HEAVY_RAIL", "COMMUTER_TRAIN", "HIGH_SPEED_RAIL"):
                vehicle_type = "SUBWAY"

            route_name = line.get("short_name") or line.get("name", "")

            dep_stop_dict = td.get("departure_stop", {})
            arr_stop_dict = td.get("arrival_stop",   {})

            dep_name = dep_stop_dict.get("name", "")
            arr_name = arr_stop_dict.get("name", "")

            dep_loc = dep_stop_dict.get("location", {})
            arr_loc = arr_stop_dict.get("location", {})

            dep_lat = dep_loc.get("lat", 0.0)
            dep_lon = dep_loc.get("lng", 0.0)
            arr_lat = arr_loc.get("lat", 0.0)
            arr_lon = arr_loc.get("lng", 0.0)

            num_stops = td.get("num_stops", 0)

            # Google 預估上車的絕對時間戳（Unix seconds），可能不存在
            google_dep_time = td.get("departure_time", {})
            dep_time_unix: Optional[int] = google_dep_time.get("value")

            segments.append(TransitSegment(
                vehicle_type=vehicle_type,
                route_name=route_name,
                departure_stop=dep_name,
                departure_stop_lat=dep_lat,
                departure_stop_lon=dep_lon,
                arrival_stop=arr_name,
                arrival_stop_lat=arr_lat,
                arrival_stop_lon=arr_lon,
                num_stops=num_stops,
                google_duration_sec=duration_sec,
                google_dep_time_unix=dep_time_unix,
            ))

        else:
            # 罕見：BICYCLE、FERRY 等，跳過
            logger.debug(f"Skipping unsupported travel_mode: {travel_mode}")

    return ParsedRoute(
        total_duration_sec=total_sec,
        total_duration_text=total_text,
        segments=segments,
    )


def parse_all_routes(raw_routes: List[dict]) -> List[ParsedRoute]:
    """解析 Google 回傳的所有備選路線，跳過解析失敗的。"""
    results = []
    for r in raw_routes:
        parsed = parse_directions(r)
        if parsed:
            results.append(parsed)
    # 依總時間排序（最快在前）
    results.sort(key=lambda x: x.total_duration_sec)
    return results


# ---------------------------------------------------------------------------
#  使用者距離判斷
# ---------------------------------------------------------------------------

def user_is_near_stop(
    parsed:      ParsedRoute,
    threshold_m: int = NEAR_STOP_THRESHOLD_M,
) -> bool:
    """
    判斷使用者是否「在站牌旁」。

    規則：
      - 路線第一段是 WALKING 且距離 < threshold_m → 不算「在站旁」
      - 路線第一段直接是 TRANSIT → 使用者就在站牌上
      - 路線第一段是 WALKING 且距離 < threshold_m 的邊界值 → 在站旁
    """
    if not parsed.segments:
        return False
    first = parsed.segments[0]
    if isinstance(first, TransitSegment):
        return True   # 第一步直接上車
    if isinstance(first, WalkingSegment):
        return first.distance_m < threshold_m
    return False


# ---------------------------------------------------------------------------
#  HTML 清理工具
# ---------------------------------------------------------------------------

def _clean_html(html: str) -> str:
    """
    把 Google html_instructions 轉成適合 LLM 輸出的純文字。

    處理：
      1. <div ...> → 換行
      2. 其他 HTML tag → 移除
      3. 多餘空白合併
    """
    # <div ...> 視為換行
    text = re.sub(r"<div[^>]*>", "\n", html, flags=re.IGNORECASE)
    # 其他 tag 直接移除
    text = re.sub(r"<[^>]+>", "", text)
    # HTML entities
    text = text.replace("&amp;",  "&")
    text = text.replace("&lt;",   "<")
    text = text.replace("&gt;",   ">")
    text = text.replace("&nbsp;", " ")
    # 合併多餘空白 / 換行
    text = re.sub(r" {2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ---------------------------------------------------------------------------
#  輔助：格式化輸出用的工具
# ---------------------------------------------------------------------------

def format_eta_text(eta_sec: Optional[int]) -> str:
    """
    把 ETA 秒數格式化成顯示文字。

    Args:
        eta_sec: TDX 回傳的 EstimateTime（秒）。
                 None = 查不到 / Google 預估。

    Returns:
        人類可讀的文字，例如「還有 4 分鐘」、「即將進站」
    """
    if eta_sec is None:
        return "（Google 預估，非即時資料）"
    if eta_sec <= 0:
        return "即將進站"
    if eta_sec <= 60:
        return "即將進站"
    mins = math.ceil(eta_sec / 60)
    return f"還有 {mins} 分鐘"
