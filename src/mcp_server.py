# ===========================================================================
#  mcp_server.py — TaipeiBusAI v2 MCP Server 主入口
#
#  只有一個 MCP Tool：
#    plan_transit(origin, destination, mode, current_time)
#
#  流程：
#    1. 解析 current_time → datetime
#    2. GmapsClient.get_directions() → raw_routes
#    3. route_parser.parse_all_routes() → ParsedRoute 列表（已排序）
#    4. 對最快路線的每個 TransitSegment 並行查 TDX ETA
#    5. 判斷使用者是否在站牌旁 → 組合輸出字串
# ===========================================================================

import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

# 確保專案根目錄在 sys.path
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _root not in sys.path:
    sys.path.insert(0, _root)

from mcp.server.fastmcp import FastMCP

from src.gmaps_client import GmapsClient
from src.route_parser import (
    ParsedRoute,
    TransitSegment,
    WalkingSegment,
    parse_all_routes,
    user_is_near_stop,
    format_eta_text,
)
from src.tdx_client import TDXClient
from src.cache_manager import CacheManager, _eta_cache
from config.settings import MAX_PARALLEL_WORKERS, METRO_ETA_ENABLED

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
#  MCP 伺服器實例
# ---------------------------------------------------------------------------
mcp = FastMCP("Taipei Transit AI v2")

# ---------------------------------------------------------------------------
#  TDX 客戶端（單例）
# ---------------------------------------------------------------------------
_tdx: Optional[TDXClient] = None

def _get_tdx() -> Optional[TDXClient]:
    global _tdx
    if _tdx is None:
        try:
            _tdx = TDXClient()
        except ValueError as e:
            logger.error(f"TDX client init failed: {e}")
    return _tdx


# ---------------------------------------------------------------------------
#  時間解析
# ---------------------------------------------------------------------------

_TW_TZ = ZoneInfo("Asia/Taipei")

def _parse_time(current_time: str) -> datetime:
    """
    把使用者傳入的 current_time 解析成 datetime（帶台灣時區）。

    支援格式：
      ""          → 使用伺服器當前時間
      "HH:MM"     → 今天的 HH:MM
      ISO 8601    → 直接解析
    """
    if not current_time.strip():
        return datetime.now(_TW_TZ)

    # 嘗試 HH:MM
    try:
        t = datetime.strptime(current_time.strip(), "%H:%M")
        now = datetime.now(_TW_TZ)
        return now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
    except ValueError:
        pass

    # 嘗試 ISO 8601
    try:
        dt = datetime.fromisoformat(current_time.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_TW_TZ)
        return dt
    except ValueError:
        pass

    logger.warning(f"Cannot parse time '{current_time}', using server time.")
    return datetime.now(_TW_TZ)


# ---------------------------------------------------------------------------
#  並行 TDX ETA 查詢
# ---------------------------------------------------------------------------

def _fetch_etas(parsed: ParsedRoute) -> dict[str, Optional[int]]:
    """
    對 ParsedRoute 中每個 TransitSegment 並行查詢 TDX ETA。

    Returns:
        { "route_name|dep_stop" : eta_sec_or_None }
    """
    tdx = _get_tdx()
    results: dict[str, Optional[int]] = {}

    transit_segs = parsed.transit_segments

    if not transit_segs or not tdx:
        return results

    def _fetch_one(seg: TransitSegment) -> tuple[str, Optional[int]]:
        key = f"{seg.route_name}|{seg.departure_stop}"

        # Phase 1：只查公車 ETA；捷運直接回傳 None（顯示 Google 預估時間）
        if seg.vehicle_type != "BUS":
            return key, None

        # 先查快取
        # 注意：CacheManager.get_cached_eta 在「快取了 None」和「沒快取」時都回傳 None，
        # 因此這裡直接嘗試取，取到就省一次 API 呼叫（含 None 值也算快取命中）。
        # 為了正確區分兩種情況，直接查底層 dict：
        cached_entry = _eta_cache.get(key)
        if cached_entry is not None and time.time() < cached_entry[1]:
            return key, cached_entry[0]   # 快取命中（值可能是 None 或秒數）

        eta = tdx.find_eta_for_stop(
            route_name=seg.route_name,
            stop_name=seg.departure_stop,
            stop_lat=seg.departure_stop_lat,
            stop_lon=seg.departure_stop_lon,
        )
        # 寫入快取（無論 eta 是 None 還是秒數，都快取，避免重複打 API）
        CacheManager.set_eta(key, eta)
        return key, eta

    with ThreadPoolExecutor(max_workers=min(len(transit_segs), MAX_PARALLEL_WORKERS)) as pool:
        futures = {pool.submit(_fetch_one, seg): seg for seg in transit_segs}
        for future in as_completed(futures):
            try:
                k, v = future.result()
                results[k] = v
            except Exception as e:
                seg = futures[future]
                logger.warning(f"ETA fetch failed for {seg.route_name}: {e}")
                results[f"{seg.route_name}|{seg.departure_stop}"] = None

    return results


# ---------------------------------------------------------------------------
#  輸出格式化
# ---------------------------------------------------------------------------

_BUS_EMOJI   = "🚌"
_METRO_EMOJI = "🚇"
_WALK_EMOJI  = "🚶"

def _vehicle_emoji(vehicle_type: str) -> str:
    return _METRO_EMOJI if vehicle_type == "SUBWAY" else _BUS_EMOJI


def _format_output(parsed: ParsedRoute, etas: dict[str, Optional[int]]) -> str:
    """
    組合最終輸出字串。

    Case A（使用者在站牌旁）：
      只顯示班次資訊，不顯示步行導引。

    Case B（需要步行）：
      先顯示步行導引，再顯示班次資訊。
    """
    near = user_is_near_stop(parsed)
    lines = []

    lines.append(f"✅ 最快方案 — 預估 {parsed.total_duration_text}")
    lines.append("")

    for seg in parsed.segments:
        if isinstance(seg, WalkingSegment):
            if near and seg == parsed.segments[0]:
                # 在站旁就不顯示第一段很短的步行
                continue
            walk_min = max(1, round(seg.duration_sec / 60))
            lines.append(f"{_WALK_EMOJI} 步行 {seg.distance_m}m（約 {walk_min} 分鐘）")
            # 把步行導引每行顯示
            for instruction_line in seg.instruction.split("\n"):
                if instruction_line.strip():
                    lines.append(f"   {instruction_line.strip()}")
            lines.append("")

        elif isinstance(seg, TransitSegment):
            emoji = _vehicle_emoji(seg.vehicle_type)
            key   = f"{seg.route_name}|{seg.departure_stop}"
            eta_sec = etas.get(key)
            eta_text = format_eta_text(eta_sec)

            lines.append(f"{emoji} 搭乘【{seg.route_name}】")
            lines.append(f"   📍 上車：{seg.departure_stop}")
            lines.append(f"   ⏱️  {eta_text}")
            lines.append(f"   🏁 下車：{seg.arrival_stop}（{seg.num_stops} 站）")
            lines.append("")

    # 尾端附注
    has_non_tdx = any(
        etas.get(f"{s.route_name}|{s.departure_stop}") is None
        for s in parsed.transit_segments
    )
    if has_non_tdx:
        lines.append("ℹ️  標示「Google 預估」的班次為靜態資料，非 TDX 即時到站資訊。")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
#  MCP Tool
# ---------------------------------------------------------------------------

@mcp.tool()
def plan_transit(
    origin:       str,
    destination:  str,
    mode:         str = "transit",
    current_time: str = "",
) -> str:
    """
    規劃大眾運輸路線，整合 Google Maps 路線規劃與 TDX 即時到站資訊。

    Args:
        origin:       起點，可以是任意地址、地名或語意描述，
                      例如「台北101」、「忠孝敦化站3號出口」、「信義路五段7號」
        destination:  終點，同上
        mode:         交通方式
                      "bus"     = 優先公車
                      "metro"   = 優先捷運
                      "transit" = 最快（公車/捷運混合，預設）
        current_time: 使用者當前時間，格式 "HH:MM" 或 ISO 8601
                      空白 = 使用伺服器時間

    Returns:
        包含路線方案、步行導引（若需要）、即時到站時間的完整文字。
    """
    try:
        dep_time = _parse_time(current_time)

        # ── Step 1: Google Maps 路線規劃 ──
        raw_routes = GmapsClient.get_directions(
            origin=origin,
            destination=destination,
            mode=mode,
            departure_time=dep_time,
        )

        if not raw_routes:
            return (
                f"❌ 找不到從「{origin}」到「{destination}」的{_mode_text(mode)}路線。\n"
                "請確認起點/終點名稱是否正確，或嘗試修改交通方式。"
            )

        # ── Step 2: 解析所有備選路線 ──
        parsed_routes = parse_all_routes(raw_routes)

        if not parsed_routes:
            return f"❌ 路線解析失敗，請稍後再試。"

        # 取最快的那條（parse_all_routes 已按時間排序）
        best = parsed_routes[0]

        # ── Step 3: 並行查 TDX ETA ──
        etas = _fetch_etas(best)

        # ── Step 4: 組合輸出 ──
        return _format_output(best, etas)

    except Exception as e:
        logger.error(f"plan_transit error: {e}", exc_info=True)
        return f"❌ 規劃路線時發生錯誤：{e}"


def _mode_text(mode: str) -> str:
    return {"bus": "公車", "metro": "捷運", "transit": "大眾運輸"}.get(mode, "大眾運輸")


# ---------------------------------------------------------------------------
#  啟動入口
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )
    logger.info("Starting TaipeiBusAI v2 MCP server...")
    mcp.run()
