# ===========================================================================
#  mcp_server.py - TaipeiBusAI v2 MCP Server
#  Changes vs original:
#    - Removed current_time param; system time used directly
#    - Added _normalize_mode() to handle "none"/"wu"/empty -> "transit"
# ===========================================================================

import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _root not in sys.path:
    sys.path.insert(0, _root)

from mcp.server.fastmcp import FastMCP
from src.gmaps_client import GmapsClient
from src.route_parser import (
    ParsedRoute, TransitSegment, WalkingSegment,
    parse_all_routes, user_is_near_stop, format_eta_text,
)
from src.tdx_client import TDXClient
from src.cache_manager import CacheManager, _eta_cache
from config.settings import MAX_PARALLEL_WORKERS, METRO_ETA_ENABLED

logger = logging.getLogger(__name__)

mcp = FastMCP("Taipei Transit AI v2")

_tdx: Optional[TDXClient] = None

def _get_tdx() -> Optional[TDXClient]:
    global _tdx
    if _tdx is None:
        try:
            _tdx = TDXClient()
        except ValueError as e:
            logger.error(f"TDX client init failed: {e}")
    return _tdx

_TW_TZ = ZoneInfo("Asia/Taipei")

def _normalize_mode(mode: str) -> str:
    n = mode.strip().lower()
    if n in ("bus",):
        return "bus"
    if n in ("metro", "mrt", "subway"):
        return "metro"
    return "transit"

def _fetch_etas(parsed: ParsedRoute) -> dict:
    tdx = _get_tdx()
    results = {}
    transit_segs = parsed.transit_segments
    if not transit_segs or not tdx:
        return results

    def _fetch_one(seg: TransitSegment):
        key = f"{seg.route_name}|{seg.departure_stop}"
        if seg.vehicle_type != "BUS":
            return key, None
        cached_entry = _eta_cache.get(key)
        if cached_entry is not None and time.time() < cached_entry[1]:
            return key, cached_entry[0]
        eta = tdx.find_eta_for_stop(
            route_name=seg.route_name,
            stop_name=seg.departure_stop,
            stop_lat=seg.departure_stop_lat,
            stop_lon=seg.departure_stop_lon,
        )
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

_BUS_EMOJI   = "\U0001f68c"
_METRO_EMOJI = "\U0001f687"
_WALK_EMOJI  = "\U0001f6b6"

def _vehicle_emoji(vehicle_type: str) -> str:
    return _METRO_EMOJI if vehicle_type == "SUBWAY" else _BUS_EMOJI

def _mode_text(mode: str) -> str:
    return {"bus": "bus", "metro": "metro", "transit": "transit"}.get(mode, "transit")

def _format_output(parsed: ParsedRoute, etas: dict) -> str:
    near = user_is_near_stop(parsed)
    lines = [f"[OK] Best route - estimated {parsed.total_duration_text}", ""]
    for seg in parsed.segments:
        if isinstance(seg, WalkingSegment):
            if near and seg == parsed.segments[0]:
                continue
            walk_min = max(1, round(seg.duration_sec / 60))
            lines.append(f"{_WALK_EMOJI} Walk {seg.distance_m}m (~{walk_min} min)")
            for line in seg.instruction.split("\n"):
                if line.strip():
                    lines.append(f"   {line.strip()}")
            lines.append("")
        elif isinstance(seg, TransitSegment):
            emoji = _vehicle_emoji(seg.vehicle_type)
            key = f"{seg.route_name}|{seg.departure_stop}"
            eta_text = format_eta_text(etas.get(key))
            lines.append(f"{emoji} Take [{seg.route_name}]")
            lines.append(f"   Board: {seg.departure_stop}")
            lines.append(f"   ETA:   {eta_text}")
            lines.append(f"   Exit:  {seg.arrival_stop} ({seg.num_stops} stops)")
            lines.append("")
    if any(etas.get(f"{s.route_name}|{s.departure_stop}") is None for s in parsed.transit_segments):
        lines.append("[i] Entries marked Google estimate are not real-time TDX data.")
    return "\n".join(lines)

@mcp.tool()
def plan_transit(
    origin: str,
    destination: str,
    mode: str = "transit",
) -> str:
    """
    Plan a public transit route in Taipei.
    Departure time is always the current system time.

    Args:
        origin:      Start location (any address or landmark)
        destination: End location (any address or landmark)
        mode:        "bus" | "metro" | anything else = fastest route (default)

    Returns:
        Walking directions and transit info with real-time ETA where available.
    """
    try:
        dep_time = datetime.now(_TW_TZ)
        mode = _normalize_mode(mode)
        raw_routes = GmapsClient.get_directions(
            origin=origin,
            destination=destination,
            mode=mode,
            departure_time=dep_time,
        )
        if not raw_routes:
            return f"[ERR] No {mode} route found from '{origin}' to '{destination}'."
        parsed_routes = parse_all_routes(raw_routes)
        if not parsed_routes:
            return "[ERR] Route parsing failed, please try again."
        best = parsed_routes[0]
        etas = _fetch_etas(best)
        return _format_output(best, etas)
    except Exception as e:
        logger.error(f"plan_transit error: {e}", exc_info=True)
        return f"[ERR] {e}"

if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )
    logger.info("Starting TaipeiBusAI v2 MCP server...")
    mcp.run()