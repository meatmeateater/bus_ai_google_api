# ==========================================
# 請將以下 import 放在你的主程式最上方
# ==========================================
import sys

# 【重要】將 TaipeiBusAI 的專案資料夾路徑加入系統路徑，這樣 Python 才找得到 src 資料夾
# 請將下方的路徑改成你解壓縮後的實際絕對路徑
sys.path.insert(0, r"E:\ME\busai 爬蟲\TaipeiBusAI-v2")

# 載入可以自動解析 JSON 的路線規劃函數
from src.mcp_server import plan_transit_from_json


# ==========================================
# 以下是放在你 #API 區塊的執行程式碼
# ==========================================

# 1. 假設這是 LLM 丟給你的 JSON 字串 
# (注意：如果 LLM 沒有給「起點」，系統會預設使用「台北車站」)
json_str = '{"目的地": "忠孝新生", "中繼地": "", "交通方式": "公車"}'

# 2. 直接將 JSON 字串丟進去，它會在內部自動拆解並呼叫 API
result = plan_transit_from_json(
    json_payload=json_str, 
    default_origin="台北車站"  # 你可以在這裡設定預設的出發地
)

# 3. 印出結果 (這個 result 就是可以直接餵給語音 TTS 或直接輸出的純文字)
print(result)
