# TaipeiBusAI v2

以 Google Maps 為主路徑的台北大眾運輸路線規劃工具，整合 TDX 即時到站資訊。

## 功能

| 功能 | 說明 |
|---|---|
| 任意地點輸入 | 起點/終點不需要是站牌名，任何 Google Maps 能識別的地名皆可 |
| 即時公車 ETA | 透過 TDX API 查詢真實到站倒數（非靜態班表） |
| 步行導引 | 使用者不在站牌旁時，提供文字導引 |
| 自動判斷距離 | 距第一個上車站 < 80m 自動省略步行說明，只回傳班次 |
| 交通方式偏好 | 支援公車 / 捷運 / 最快（預設） |

## 架構

```
使用者 -> LLM -> plan_transit()
                  ├── Google Maps API  (路線規劃)
                  │     └─ route_parser.py (解析回傳)
                  └── TDX API          (即時公車 ETA)
                        └─ cache_manager.py (30s TTL 快取)
```

---

## 安裝（給協作者）

### 前置需求

- Python 3.11.7
- Google Maps API Key（需啟用 Directions API）
- TDX 帳號（https://tdx.transportdata.tw/ 免費申請）

### 步驟

```bash
# 1. 解壓 zip 或 clone
git clone https://github.com/meatmeateater/bus_ai_google_api.git
cd bus_ai_google_api

# 2. 安裝 Python 依賴
pip install -r requirements.txt

# 3. 建立 .env 檔案（從範本複製）
copy .env.example .env
# Linux/Mac 用: cp .env.example .env

# 4. 編輯 .env，填入真實的 API key
#    TDX_CLIENT_ID=xxx
#    TDX_CLIENT_SECRET=xxx
#    GOOGLE_MAPS_API_KEY=xxx

# 5. 驗證安裝是否成功
python -c "from src.mcp_server import plan_transit; print('OK')"
```

### 常見問題

| 錯誤 | 解法 |
|---|---|
| `ModuleNotFoundError: No module named 'tzdata'` | `pip install tzdata`（Windows 上 Python 3.11 需要）|
| `ZoneInfoNotFoundError: Asia/Taipei` | 同上 |
| `Google Maps client not initialized` | 檢查 `.env` 裡的 `GOOGLE_MAPS_API_KEY` 是否正確 |
| `TDX 客戶端初始化失敗` | 檢查 `.env` 裡的 `TDX_CLIENT_ID` 和 `TDX_CLIENT_SECRET` |

---

## 在你的程式中呼叫（直接 import）

```python
import sys
import json

# 1. 確保 Python 找得到專案資料夾
sys.path.insert(0, r"你的解壓路徑\bus_ai_google_api")
from src.mcp_server import plan_transit

# 2. 假設這是 LLM 丟給你的 JSON 字串
json_str = '{"目的地": "忠孝新生", "中繼地": "", "交通方式": "公車", "起點": "台北車站"}'
data = json.loads(json_str)

# 3. 拆解參數並呼叫
result = plan_transit(
    origin=data.get("起點", "台北車站"),   # 建議設定預設起點，防呆
    destination=data.get("目的地"), 
    mode=data.get("交通方式", "無")
)

print(result)
```

### plan_transit 參數

| 參數 | 型別 | 說明 |
|---|---|---|
| `origin` | str | 起點（任意地址、地名） |
| `destination` | str | 終點（同上） |
| `mode` | str | `"公車"` / `"bus"` / `"捷運"` / `"metro"` / `"無"` / `"none"` / 其他 = 最快路線 |

- 出發時間自動使用系統時間，不需要傳入
- 回傳值是純文字字串，可直接給 TTS 或 LLM

### 回傳範例

```
最快方案 - 預估 23 分鐘

[步行] 350m（約 5 分鐘）
   沿信義路五段往東走
   右轉進入松仁路

[公車] 搭乘【307】
   上車：信義松仁路口
   還有 4 分鐘
   下車：台北車站（8 站）
```

---

## 專案結構

```
bus_ai_google_api/
├── src/
│   ├── mcp_server.py     # 主入口（plan_transit 函數）
│   ├── gmaps_client.py   # Google Maps Directions API 封裝
│   ├── route_parser.py   # 解析 Google 回傳 + 步行判斷
│   ├── tdx_client.py     # TDX 公車 ETA API
│   └── cache_manager.py  # TTL 快取（30s ETA / 3600s 靜態）
├── config/
│   └── settings.py       # 全域常數
├── tests/                # 53 個單元測試
├── requirements.txt
├── .env.example          # 環境變數範本
└── .python-version       # pyenv 版本鎖定 3.11.7
```

## 測試

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

## 授權

MIT License
