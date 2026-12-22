# 環球經濟晨早快報 · 每 3 小時自動更新工具

零第三方依賴（純 Python 3 標準庫），自動從 Yahoo Finance 及 Google News / CNBC RSS 抓取昨晚美股收市表現、債息、外匯、金銀銅油與最新環球財經新聞。

## 快速開始

### 1. 立即更新一次
```bash
python3 update_brief.py --once
```
執行後會產生 `brief_data.json`。

### 2. 啟動本機即時 API（推薦配合前端小工具）
```bash
python3 update_brief.py --serve
```
預設啟動於 `http://127.0.0.1:8765/api/brief`，並在背景對齊香港時間（`00 / 03 / 06 / 09 / 12 / 15 / 18 / 21 HKT`）每 3 小時自動更新一次。  
把 `http://127.0.0.1:8765/api/brief` 貼入介面「**3小時自動更新設定**」分頁即可自動同步！

### 3. 背景定時更新（Linux / macOS）
```bash
python3 update_brief.py --daemon
```
或加入 `crontab -e`：
```cron
0 */3 * * * /usr/bin/python3 /path/to/morning-market-tool/update_brief.py --once
```

### 4. 免開機雲端自動更新（GitHub Actions）
把本資料夾上載至 GitHub repo，隨附的 `.github/workflows/update.yml` 便會每 3 小時免費自動更新 `brief_data.json`。
