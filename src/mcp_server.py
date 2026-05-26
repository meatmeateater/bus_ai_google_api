# TaipeiBusAI MCP Server
# 整合 Google Maps 路線規劃與 TDX 即時到站資訊的 MCP 工具

import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

# 確保專案根目錄在 sys.path
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _root not in sys.path:
    sys.path.insert(0, _root)

# 載入 .env（提前各層小事，供直接 import 本模組的協作者使用）
load_dotenv()

from mcp.server.fastmcp import FastMCP
from src.gmaps_client import GmapsClient
from src.route_parser import (
    ParsedRoute, TransitSegment, WalkingSegment,
    parse_all_routes, user_is_near_stop, format_eta_text,
)
from src.tdx_client import TDXClient, TDXAPIError
from src.cache_manager import CacheManager
from config.settings import MAX_PARALLEL_WORKERS, METRO_ETA_ENABLED

logger = logging.getLogger(__name__)

# MCP 伺服器實例
mcp = FastMCP("Taipei Transit AI v2")

# TDX 客戶端（單例，延遲初始化）
_tdx: Optional[TDXClient] = None

def _get_tdx() -> Optional[TDXClient]:
    """取得 TDX 客戶端單例。"""
    global _tdx
    if _tdx is None:
        try:
            _tdx = TDXClient()
        except ValueError as e:
            logger.error(f"TDX 客戶端初始化失敗: {e}")
    return _tdx

# 台灣時區
_TW_TZ = ZoneInfo("Asia/Taipei")


# 交通方式正規化
def _normalize_mode(mode: str) -> str:
    """
    將 LLM 傳入的 mode 正規化為 Google Maps 接受的格式。

    - "bus" / "公車"             -> "bus"
    - "metro" / "捷運" / "mrt"   -> "metro"
    - "無" / "none" / 空白 / 其他 -> "transit"（最快路線）
    """
    n = mode.strip().lower()
    if n in ("bus", "公車"):
        return "bus"
    if n in ("metro", "捷運", "mrt", "subway"):
        return "metro"
    return "transit"


# 並行 TDX ETA 查詢
def _fetch_etas(parsed: ParsedRoute) -> tuple[dict, bool]:
    """
    對 ParsedRoute 中每個 TransitSegment 並行查詢 TDX ETA。

    回傳: ({ "路線名|上車站名": 預估秒數或None }, has_tdx_error_flag)
    """
    tdx = _get_tdx()
    results = {}
    has_tdx_error = False
    transit_segs = parsed.transit_segments
    if not transit_segs or not tdx:
        return results, has_tdx_error

    def _fetch_one(seg: TransitSegment):
        key = f"{seg.route_name}|{seg.departure_stop}"

        # 目前只查公車 ETA；捷運回傳 None（顯示 Google 預估時間）
        if seg.vehicle_type != "BUS":
            return key, None

        # 查快取（透過 CacheManager 封裝層，None 表示未命中或已過期）
        cached = CacheManager.get_cached_eta(key)
        if cached is not None:
            return key, cached

        # 查 TDX API
        eta = tdx.find_eta_for_stop(
            route_name=seg.route_name,
            stop_name=seg.departure_stop,
            stop_lat=seg.departure_stop_lat,
            stop_lon=seg.departure_stop_lon,
        )
        # 寫入快取（含 None，避免短時間重複打 API）
        CacheManager.set_eta(key, eta)
        return key, eta

    with ThreadPoolExecutor(max_workers=min(len(transit_segs), MAX_PARALLEL_WORKERS)) as pool:
        futures = {pool.submit(_fetch_one, seg): seg for seg in transit_segs}
        for future in as_completed(futures):
            seg = futures[future]
            try:
                k, v = future.result()
                results[k] = v
            except TDXAPIError as e:
                logger.error(f"TDX API 異常，無法取得 {seg.route_name} 到站時間: {e}")
                results[f"{seg.route_name}|{seg.departure_stop}"] = None
                has_tdx_error = True
            except Exception as e:
                logger.warning(f"ETA 查詢失敗 {seg.route_name}: {e}", exc_info=True)
                results[f"{seg.route_name}|{seg.departure_stop}"] = None
    return results, has_tdx_error


# 輸出格式化

def _vehicle_label(vehicle_type: str) -> str:
    return "[捷運]" if vehicle_type == "SUBWAY" else "[公車]"

def _mode_text(mode: str) -> str:
    return {"bus": "公車", "metro": "捷運", "transit": "大眾運輸"}.get(mode, "大眾運輸")


def _format_output(parsed: ParsedRoute, etas: dict, has_tdx_error: bool = False) -> str:
    """
    組合最終輸出字串。

    Case A（使用者在站牌旁）：只顯示班次資訊
    Case B（需要步行）：先顯示步行導引，再顯示班次
    """
    near = user_is_near_stop(parsed)
    lines = []

    lines.append(f"最快方案 - 預估 {parsed.total_duration_text}")
    if has_tdx_error:
        lines.append("[系統提示] TDX 服務目前連線異常，公車到站時間為預估排定時間，非即時資料。")
    lines.append("")

    for seg in parsed.segments:
        if isinstance(seg, WalkingSegment):
            # 在站旁就不顯示第一段很短的步行
            if near and seg == parsed.segments[0]:
                continue
            walk_min = max(1, round(seg.duration_sec / 60))
            lines.append(f"[步行] {seg.distance_m}m（約 {walk_min} 分鐘）")
            for instruction_line in seg.instruction.split("\n"):
                if instruction_line.strip():
                    lines.append(f"   {instruction_line.strip()}")
            lines.append("")

        elif isinstance(seg, TransitSegment):
            label = _vehicle_label(seg.vehicle_type)
            key = f"{seg.route_name}|{seg.departure_stop}"
            eta_text = format_eta_text(etas.get(key))

            lines.append(f"{label} 搭乘【{seg.route_name}】")
            lines.append(f"   上車：{seg.departure_stop}")
            lines.append(f"   {eta_text}")
            lines.append(f"   下車：{seg.arrival_stop}（{seg.num_stops} 站）")
            lines.append("")

    return "\n".join(lines)


# MCP Tool
@mcp.tool()
def plan_transit(
    origin: str,
    destination: str,
    mode: str = "transit",
) -> str:
    """
    規劃台北大眾運輸路線。
    出發時間一律使用系統即時時間。

    Args:
        origin:      起點（任意地址、地名或語意描述）
        destination: 終點（同上）
        mode:        交通方式
                     "公車" / "bus"   = 優先公車
                     "捷運" / "metro" = 優先捷運
                     "無" / "none" / 其他 = 最快路線（預設）

    Returns:
        包含路線方案、步行導引（若需要）、即時到站時間的完整文字。
    """
    try:
        # 直接取系統時間
        dep_time = datetime.now(_TW_TZ)

        # 正規化交通方式
        mode = _normalize_mode(mode)

        # Step 1: Google Maps 路線規劃
        raw_routes = GmapsClient.get_directions(
            origin=origin,
            destination=destination,
            mode=mode,
            departure_time=dep_time,
        )

        if not raw_routes:
            return (
                f"找不到從「{origin}」到「{destination}」的{_mode_text(mode)}路線。\n"
                "請確認起點/終點名稱是否正確，或嘗試修改交通方式。"
            )

        # Step 2: 解析備選路線
        parsed_routes = parse_all_routes(raw_routes)

        if not parsed_routes:
            return "路線解析失敗，請稍後再試。"

        # 取最快的那條（已按時間排序）
        best = parsed_routes[0]

        # Step 3: 並行查 TDX 即時到站
        etas, has_tdx_error = _fetch_etas(best)

        # Step 4: 組合輸出
        return _format_output(best, etas, has_tdx_error)

    except Exception as e:
        logger.error(f"plan_transit 錯誤: {e}", exc_info=True)
        return f"規劃路線時發生錯誤：{e}"


def plan_transit_from_json(json_payload: str, default_origin: str = "台北車站") -> str:
    """
    接收 JSON 字串，並呼叫原本的路線規劃。
    提供給外部程式直接傳遞 LLM 輸出的 JSON 使用。
    """
    try:
        import json
        import re

        if isinstance(json_payload, str):
            # LLM 有時會把 JSON 包在 markdown code block 裡（```json ... ```），需要先剝掉
            cleaned = json_payload.strip()
            cleaned = re.sub(r'^```(?:json)?\s*', '', cleaned)  # 移除開頭的 ```json 或 ```
            cleaned = re.sub(r'\s*```$', '', cleaned)           # 移除結尾的 ```
            data = json.loads(cleaned.strip())
        else:
            data = json_payload

        destination = data.get("目的地")
        if not destination:
            return "錯誤：JSON 中缺少「目的地」欄位"

        # LLM 可能傳 null，統一轉成 "無"
        mode = data.get("交通方式") or "無"
        origin = data.get("起點") or default_origin

        return plan_transit(origin=origin, destination=destination, mode=mode)
    except Exception as e:
        logger.error(f"plan_transit_from_json 錯誤: {e}", exc_info=True)
        return f"JSON 解析或規劃失敗: {e}"


# 啟動入口
if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )
    logger.info("正在啟動 TaipeiBusAI v2 MCP 伺服器...")
    mcp.run()