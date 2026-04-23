# ===========================================================================
#  test_route_parser.py — route_parser.py 單元測試
# ===========================================================================

import sys
import os
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.route_parser import (
    ParsedRoute,
    WalkingSegment,
    TransitSegment,
    parse_directions,
    parse_all_routes,
    user_is_near_stop,
    _clean_html,
)
from src.tdx_client import _normalize_stop_name, _haversine_m


# ---------------------------------------------------------------------------
#  測試用 Fixtures（模擬 Google Directions API 回傳）
# ---------------------------------------------------------------------------

def _make_walk_step(distance_m: int, duration_sec: int, instruction: str) -> dict:
    return {
        "travel_mode": "WALKING",
        "distance": {"value": distance_m, "text": f"{distance_m} m"},
        "duration": {"value": duration_sec, "text": "1 分鐘"},
        "html_instructions": instruction,
    }


def _make_transit_step(
    route_name: str,
    vehicle_type: str,
    dep_stop: str,
    arr_stop: str,
    dep_lat: float = 25.047,
    dep_lon: float = 121.517,
    arr_lat: float = 25.033,
    arr_lon: float = 121.565,
    num_stops: int = 5,
    duration_sec: int = 600,
    dep_unix: int = 1714000000,
) -> dict:
    return {
        "travel_mode": "TRANSIT",
        "distance": {"value": 3000, "text": "3 公里"},
        "duration": {"value": duration_sec, "text": "10 分鐘"},
        "html_instructions": "",
        "transit_details": {
            "departure_stop": {
                "name": dep_stop,
                "location": {"lat": dep_lat, "lng": dep_lon},
            },
            "arrival_stop": {
                "name": arr_stop,
                "location": {"lat": arr_lat, "lng": arr_lon},
            },
            "num_stops": num_stops,
            "departure_time": {"value": dep_unix, "text": "09:00"},
            "line": {
                "short_name": route_name,
                "name": f"{route_name} 路",
                "vehicle": {"type": vehicle_type},
            },
        },
    }


def _make_raw_route(steps: list, total_sec: int = 1800, total_text: str = "30 分鐘") -> dict:
    return {
        "legs": [{
            "duration": {"value": total_sec, "text": total_text},
            "steps": steps,
        }]
    }


# ---------------------------------------------------------------------------
#  _clean_html
# ---------------------------------------------------------------------------

class TestCleanHtml(unittest.TestCase):

    def test_removes_tags(self):
        result = _clean_html("<b>沿忠孝東路</b>走")
        self.assertNotIn("<b>", result)
        self.assertIn("沿忠孝東路", result)

    def test_div_becomes_newline(self):
        result = _clean_html("第一行<div style='margin:5px'>第二行</div>")
        self.assertIn("\n", result)
        self.assertIn("第一行", result)
        self.assertIn("第二行", result)

    def test_html_entities(self):
        result = _clean_html("A &amp; B &lt;tag&gt; C&nbsp;D")
        self.assertIn("A & B", result)
        self.assertIn("C D", result)

    def test_empty_string(self):
        self.assertEqual(_clean_html(""), "")


# ---------------------------------------------------------------------------
#  _normalize_stop_name
# ---------------------------------------------------------------------------

class TestNormalizeStopName(unittest.TestCase):

    def test_tai_trad_swap(self):
        variants = _normalize_stop_name("台北車站")
        self.assertIn("臺北車站", variants)

    def test_tai_trad_reverse(self):
        variants = _normalize_stop_name("臺北車站")
        self.assertIn("台北車站", variants)

    def test_remove_metro_prefix(self):
        variants = _normalize_stop_name("捷運忠孝敦化站")
        self.assertIn("忠孝敦化站", variants)
        self.assertIn("忠孝敦化", variants)   # 去掉「站」結尾

    def test_remove_parentheses(self):
        variants = _normalize_stop_name("國父紀念館(仁愛路)")
        # 括號及內容應被移除
        cleaned = [v for v in variants if "仁愛路" not in v]
        self.assertTrue(len(cleaned) > 0)
        self.assertTrue(any("國父紀念館" == v for v in cleaned))

    def test_remove_station_suffix(self):
        variants = _normalize_stop_name("台北車站")
        self.assertIn("台北車", variants)   # 去「站」結尾


# ---------------------------------------------------------------------------
#  _haversine_m
# ---------------------------------------------------------------------------

class TestHaversine(unittest.TestCase):

    def test_same_point_is_zero(self):
        self.assertAlmostEqual(_haversine_m(25.0, 121.0, 25.0, 121.0), 0.0, places=1)

    def test_approx_100m(self):
        # 緯度差 ~0.001 度 ≈ 111m
        d = _haversine_m(25.000, 121.000, 25.001, 121.000)
        self.assertGreater(d, 90)
        self.assertLess(d, 130)


# ---------------------------------------------------------------------------
#  parse_directions — 基本解析
# ---------------------------------------------------------------------------

class TestParseDirections(unittest.TestCase):

    def _make_walk_transit_walk(self):
        return _make_raw_route([
            _make_walk_step(500, 360, "沿中山路走"),
            _make_transit_step("307", "BUS", "台北車站", "忠孝復興站"),
            _make_walk_step(200, 150, "右轉進入敦化南路"),
        ])

    def test_returns_parsed_route(self):
        raw = self._make_walk_transit_walk()
        result = parse_directions(raw)
        self.assertIsNotNone(result)
        self.assertIsInstance(result, ParsedRoute)

    def test_segment_count(self):
        raw = self._make_walk_transit_walk()
        result = parse_directions(raw)
        self.assertEqual(len(result.segments), 3)

    def test_segment_types(self):
        raw = self._make_walk_transit_walk()
        result = parse_directions(raw)
        self.assertIsInstance(result.segments[0], WalkingSegment)
        self.assertIsInstance(result.segments[1], TransitSegment)
        self.assertIsInstance(result.segments[2], WalkingSegment)

    def test_transit_fields(self):
        raw = self._make_walk_transit_walk()
        result = parse_directions(raw)
        ts: TransitSegment = result.segments[1]
        self.assertEqual(ts.route_name, "307")
        self.assertEqual(ts.vehicle_type, "BUS")
        self.assertEqual(ts.departure_stop, "台北車站")
        self.assertEqual(ts.arrival_stop, "忠孝復興站")

    def test_walking_distance(self):
        raw = self._make_walk_transit_walk()
        result = parse_directories(raw) if False else parse_directions(raw)
        ws: WalkingSegment = result.segments[0]
        self.assertEqual(ws.distance_m, 500)

    def test_first_walk_distance_property(self):
        raw = self._make_walk_transit_walk()
        result = parse_directions(raw)
        self.assertEqual(result.first_walk_distance_m, 500)

    def test_only_transit_first_walk_is_zero(self):
        raw = _make_raw_route([
            _make_transit_step("捷運板南線", "SUBWAY", "台北車站", "南港展覽館"),
        ])
        result = parse_directions(raw)
        self.assertEqual(result.first_walk_distance_m, 0)

    def test_missing_legs_returns_none(self):
        result = parse_directions({})
        self.assertIsNone(result)

    def test_heavy_rail_normalized_to_subway(self):
        """HEAVY_RAIL vehicle type 應被正規化成 SUBWAY。"""
        step = _make_transit_step("高鐵", "HEAVY_RAIL", "台北", "板橋")
        raw = _make_raw_route([step])
        result = parse_directions(raw)
        ts: TransitSegment = result.segments[0]
        self.assertEqual(ts.vehicle_type, "SUBWAY")


# ---------------------------------------------------------------------------
#  user_is_near_stop
# ---------------------------------------------------------------------------

class TestUserIsNearStop(unittest.TestCase):

    def _route_with_first_walk(self, distance_m: int) -> ParsedRoute:
        raw = _make_raw_route([
            _make_walk_step(distance_m, 60, "走一走"),
            _make_transit_step("307", "BUS", "A站", "B站"),
        ])
        return parse_directions(raw)

    def test_long_walk_not_near(self):
        route = self._route_with_first_walk(500)
        self.assertFalse(user_is_near_stop(route))

    def test_short_walk_is_near(self):
        route = self._route_with_first_walk(30)
        self.assertTrue(user_is_near_stop(route, threshold_m=80))

    def test_exactly_at_threshold_not_near(self):
        route = self._route_with_first_walk(80)
        self.assertFalse(user_is_near_stop(route, threshold_m=80))

    def test_first_segment_transit_is_near(self):
        raw = _make_raw_route([
            _make_transit_step("307", "BUS", "A站", "B站"),
        ])
        route = parse_directions(raw)
        self.assertTrue(user_is_near_stop(route))

    def test_empty_route_not_near(self):
        empty = ParsedRoute(total_duration_sec=0, total_duration_text="")
        self.assertFalse(user_is_near_stop(empty))


# ---------------------------------------------------------------------------
#  parse_all_routes — 多條路線排序
# ---------------------------------------------------------------------------

class TestParseAllRoutes(unittest.TestCase):

    def test_sorted_by_duration(self):
        fast = _make_raw_route(
            [_make_transit_step("307", "BUS", "A", "B")],
            total_sec=600, total_text="10 分鐘"
        )
        slow = _make_raw_route(
            [_make_transit_step("257", "BUS", "A", "C")],
            total_sec=1800, total_text="30 分鐘"
        )
        # 故意把慢的放前面
        results = parse_all_routes([slow, fast])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].total_duration_sec, 600)

    def test_skips_invalid_routes(self):
        valid = _make_raw_route([_make_transit_step("307", "BUS", "A", "B")])
        invalid = {}   # 缺少 legs
        results = parse_all_routes([invalid, valid])
        self.assertEqual(len(results), 1)

    def test_empty_input(self):
        self.assertEqual(parse_all_routes([]), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
