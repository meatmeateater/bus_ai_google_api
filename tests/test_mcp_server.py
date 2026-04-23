# ===========================================================================
#  test_mcp_server.py — plan_transit MCP tool 整合測試（全部 mock API）
# ===========================================================================

import sys
import os
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.route_parser import (
    ParsedRoute, WalkingSegment, TransitSegment,
    _clean_html, user_is_near_stop, format_eta_text,
)


# ---------------------------------------------------------------------------
#  輔助：快速建立 ParsedRoute
# ---------------------------------------------------------------------------

def _walk(m: int, sec: int = 120, instr: str = "沿某路走") -> WalkingSegment:
    return WalkingSegment(distance_m=m, duration_sec=sec, instruction=instr)


def _transit(
    route: str = "307",
    vehicle: str = "BUS",
    dep: str = "台北車站",
    arr: str = "忠孝復興站",
    num_stops: int = 5,
    dur: int = 600,
    dep_lat: float = 25.047,
    dep_lon: float = 121.517,
) -> TransitSegment:
    return TransitSegment(
        vehicle_type=vehicle,
        route_name=route,
        departure_stop=dep,
        departure_stop_lat=dep_lat,
        departure_stop_lon=dep_lon,
        arrival_stop=arr,
        arrival_stop_lat=25.042,
        arrival_stop_lon=121.544,
        num_stops=num_stops,
        google_duration_sec=dur,
        google_dep_time_unix=1714000000,
    )


def _route(segments, total_sec: int = 1200, text: str = "20 分鐘") -> ParsedRoute:
    r = ParsedRoute(total_duration_sec=total_sec, total_duration_text=text)
    r.segments = segments
    return r


# ---------------------------------------------------------------------------
#  format_eta_text
# ---------------------------------------------------------------------------

class TestFormatEtaText(unittest.TestCase):

    def test_none_returns_google_estimate(self):
        result = format_eta_text(None)
        self.assertIn("Google", result)

    def test_zero_seconds_is_arriving(self):
        self.assertIn("即將進站", format_eta_text(0))

    def test_30_seconds_is_arriving(self):
        self.assertIn("即將進站", format_eta_text(30))

    def test_five_minutes(self):
        result = format_eta_text(300)
        self.assertIn("5", result)
        self.assertIn("分鐘", result)

    def test_fractional_rounds_up(self):
        # 301 秒 → ceil(301/60) = 6 分鐘
        result = format_eta_text(301)
        self.assertIn("6", result)


# ---------------------------------------------------------------------------
#  user_is_near_stop (整合進 mcp 邏輯測試)
# ---------------------------------------------------------------------------

class TestNearStopInContext(unittest.TestCase):

    def test_case_a_near_stop(self):
        """步行 < 80m → Case A，不輸出步行導引。"""
        route = _route([_walk(50), _transit()])
        self.assertTrue(user_is_near_stop(route, threshold_m=80))

    def test_case_b_needs_walk(self):
        """步行 500m → Case B，需要步行導引。"""
        route = _route([_walk(500), _transit()])
        self.assertFalse(user_is_near_stop(route, threshold_m=80))

    def test_subway_case(self):
        """捷運段也能正確判斷。"""
        route = _route([_walk(200), _transit(route="板南線", vehicle="SUBWAY")])
        self.assertFalse(user_is_near_stop(route))


# ---------------------------------------------------------------------------
#  _format_output（mock 整合）— 測試輸出字串包含正確資訊
# ---------------------------------------------------------------------------

class TestFormatOutput(unittest.TestCase):
    """
    直接 import _format_output 做黑盒測試，確認輸出關鍵字存在。
    """

    def _import_format_output(self):
        """延遲 import 避免 mcp server 在模組載入時就嘗試連接 MCP。"""
        # 先 mock FastMCP 避免注冊 tool 時出錯
        with patch("mcp.server.fastmcp.FastMCP"):
            from src.mcp_server import _format_output
        return _format_output

    def test_case_a_no_walk_instruction(self):
        """Case A：步行 < 80m，輸出不含步行導引。"""
        try:
            _format_output = self._import_format_output()
        except Exception:
            self.skipTest("Cannot import mcp_server in this env")

        route = _route([_walk(30, instr="沿某路走一走"), _transit()])
        etas = {"307|台北車站": 240}  # 4 分鐘
        output = _format_output(route, etas)

        # 步行太短，不顯示第一步的步行導引
        self.assertNotIn("沿某路走一走", output)
        # 但要有班次資訊
        self.assertIn("307", output)
        self.assertIn("台北車站", output)

    def test_case_b_includes_walk_instruction(self):
        """Case B：步行 500m，輸出包含步行導引。"""
        try:
            _format_output = self._import_format_output()
        except Exception:
            self.skipTest("Cannot import mcp_server in this env")

        route = _route([_walk(500, instr="右轉進入忠孝路"), _transit()])
        etas = {"307|台北車站": 360}
        output = _format_output(route, etas)

        self.assertIn("右轉進入忠孝路", output)
        self.assertIn("307", output)

    def test_no_tdx_data_shows_note(self):
        """無 TDX ETA 時要提示「Google 預估」。"""
        try:
            _format_output = self._import_format_output()
        except Exception:
            self.skipTest("Cannot import mcp_server in this env")

        route = _route([_transit()])
        etas = {}   # 沒有 TDX 資料
        output = _format_output(route, etas)
        self.assertIn("Google", output)

    def test_metro_uses_metro_emoji(self):
        """捷運應使用 🚇 emoji。"""
        try:
            _format_output = self._import_format_output()
        except Exception:
            self.skipTest("Cannot import mcp_server in this env")

        route = _route([_transit(route="板南線", vehicle="SUBWAY")])
        etas = {}
        output = _format_output(route, etas)
        self.assertIn("🚇", output)

    def test_bus_uses_bus_emoji(self):
        """公車應使用 🚌 emoji。"""
        try:
            _format_output = self._import_format_output()
        except Exception:
            self.skipTest("Cannot import mcp_server in this env")

        route = _route([_transit(route="307", vehicle="BUS")])
        etas = {"307|台北車站": 180}
        output = _format_output(route, etas)
        self.assertIn("🚌", output)


# ---------------------------------------------------------------------------
#  _parse_time
# ---------------------------------------------------------------------------

class TestParseTime(unittest.TestCase):

    def _get_parse_time(self):
        with patch("mcp.server.fastmcp.FastMCP"):
            from src.mcp_server import _parse_time
        return _parse_time

    def test_empty_string_uses_now(self):
        try:
            _parse_time = self._get_parse_time()
        except Exception:
            self.skipTest("Cannot import")

        from datetime import datetime
        result = _parse_time("")
        now = datetime.now()
        # 應該是今天
        self.assertEqual(result.date(), now.date())

    def test_hhmm_format(self):
        try:
            _parse_time = self._get_parse_time()
        except Exception:
            self.skipTest("Cannot import")

        result = _parse_time("09:30")
        self.assertEqual(result.hour, 9)
        self.assertEqual(result.minute, 30)

    def test_invalid_returns_now(self):
        try:
            _parse_time = self._get_parse_time()
        except Exception:
            self.skipTest("Cannot import")

        from datetime import datetime
        result = _parse_time("not-a-time")
        now = datetime.now()
        self.assertEqual(result.date(), now.date())


if __name__ == "__main__":
    unittest.main(verbosity=2)
