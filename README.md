# 🚌 TaipeiBusAI v2 — Google Maps First 架構

以 Google Maps 為主路徑的台北大眾運輸 MCP Server，整合 TDX 即時到站資訊。

## ✨ 功能

| 功能 | 說明 |
|---|---|
| **任意地點輸入** | 起點/終點不需要是站牌名，任何 Google Maps 能識別的地名皆可 |
| **即時公車 ETA** | 透過 TDX API 查詢真實到站倒數（非靜態班表） |
| **步行導引** | 使用者不在站牌旁時，提供「往哪條路、看到什麼路牌轉彎」的文字導引 |
| **自動判斷距離** | 距第一個上車站 < 80m 自動省略步行說明，只回傳班次 |
| **公車/捷運/混合** | 支援指定交通方式偏好 |

## 🏗️ 架構

```
使用者 → LLM → MCP Server (plan_transit)
                  ├── Google Maps API  (路線規劃，主路徑)
                  │     └─ route_parser.py (解析回傳格式)
                  └── TDX API          (即時公車 ETA)
                        └─ cache_manager.py (30s TTL 快取)
```

## 🚀 安裝

```bash
# 1. Clone
git clone https://github.com/meatmeateater/TaipeiBusAI-v2.git
cd TaipeiBusAI-v2

# 2. 安裝依賴
pip install -r requirements.txt

# 3. 設定環境變數
cp .env.example .env
# 編輯 .env，填入：
# - TDX_CLIENT_ID / TDX_CLIENT_SECRET (https://tdx.transportdata.tw/)
# - GOOGLE_MAPS_API_KEY

# 4. 啟動 MCP Server
python -m src.mcp_server
```

## ⚙️ MCP 設定（Claude Desktop）

```json
{
  "mcpServers": {
    "taipei-transit-v2": {
      "command": "python",
      "args": ["-m", "src.mcp_server"],
      "cwd": "/path/to/TaipeiBusAI-v2"
    }
  }
}
```

## 📡 MCP Tool

### `plan_transit`

```
plan_transit(origin, destination, mode="transit", current_time="")
```

| 參數 | 說明 |
|---|---|
| `origin` | 起點（任意地址、地名） |
| `destination` | 終點（同上） |
| `mode` | `"bus"` / `"metro"` / `"transit"`（預設，最快） |
| `current_time` | 使用者當前時間，格式 `"HH:MM"` 或 ISO 8601，空白=伺服器時間 |

## 📁 專案結構

```
TaipeiBusAI-v2/
├── src/
│   ├── mcp_server.py     # MCP 主入口（plan_transit tool）
│   ├── gmaps_client.py   # Google Maps Directions API 封裝
│   ├── route_parser.py   # 解析 Google 回傳 + 步行判斷
│   ├── tdx_client.py     # TDX 公車 ETA API
│   └── cache_manager.py  # TTL 快取
├── config/
│   └── settings.py       # 全域常數
├── tests/                # 單元測試（WIP）
├── requirements.txt
└── .env.example
```

## 📝 授權

MIT License
