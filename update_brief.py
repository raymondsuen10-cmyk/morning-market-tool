#!/usr/bin/env python3
"""
環球經濟晨早新聞 · 每 3 小時自動更新腳本（零第三方依賴，純 Python 3 標準庫）

功能：
1. 從 Yahoo Finance 公開報價接口更新美股指數、亞太指數、美債息、外匯、金銀銅油及大型股表現。
2. 從 Google News（香港繁中）與 CNBC Markets RSS 更新最新環球經濟及美股升跌新聞。
3. 輸出標準 JSON (`brief_data.json`)，可直接配合 `global_market_brief.html` 的「連線即時資料源」使用。

使用方式：
  python3 update_brief.py --once      # 立即抓取並產生 brief_data.json
  python3 update_brief.py --daemon    # 常駐背景，對齊香港時間每 3 小時更新一次
  python3 update_brief.py --serve     # 啟動本機 API 伺服器 (http://127.0.0.1:8765/api/brief) 並每 3 小時更新
"""

from __future__ import annotations

import argparse
import html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

HKT = timezone(timedelta(hours=8))
BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR / "brief_data.json"
USER_AGENT = "Mozilla/5.0 (compatible; GlobalMorningBrief/1.0)"

US_INDEX_SYMBOLS = [
    ("^GSPC", "SPX", "標普 500", False),
    ("^DJI", "DJI", "道瓊斯指數", False),
    ("^IXIC", "IXIC", "納斯達克綜合", False),
    ("^RUT", "RUT", "羅素 2000", False),
    ("^SOX", "SOX", "費城半導體", False),
    ("^VIX", "VIX", "VIX 恐慌指數", True),
]

ASIA_SYMBOLS = [
    ("^HSI", "恒生指數 HSI"),
    ("^N225", "日經 225"),
    ("^KS11", "韓國 KOSPI"),
    ("^STOXX", "歐洲 STOXX 600"),
]

CROSS_ASSET_SYMBOLS = [
    ("DX-Y.NYB", "美元指數 (DXY)", ""),
    ("EURUSD=X", "歐元 / 美元", ""),
    ("USDJPY=X", "美元 / 日圓", ""),
    ("GC=F", "紐約期金", "$"),
    ("SI=F", "現貨白銀", "$"),
    ("HG=F", "紐約期銅", "$"),
    ("CL=F", "WTI 原油", "$"),
    ("BZ=F", "布蘭特原油", "$"),
]

MOVER_SYMBOLS = [
    ("AAPL", "蘋果 Apple"),
    ("MSFT", "微軟 Microsoft"),
    ("NVDA", "Nvidia"),
    ("GOOGL", "Alphabet"),
    ("AMZN", "亞馬遜 Amazon"),
    ("META", "Meta"),
    ("TSLA", "Tesla"),
    ("AVGO", "博通 Broadcom"),
    ("AMD", "AMD"),
    ("NFLX", "Netflix"),
    ("BA", "波音 Boeing"),
    ("AMAT", "應用材料 AMAT"),
    ("LRCX", "科林研發 LRCX"),
    ("QCOM", "高通 Qualcomm"),
]

RSS_FEEDS = [
    (
        "Google News 財經(香港)",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("美股 OR 聯儲局 OR 標普500 OR 納指 OR 美債")
        + "&hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    ),
    (
        "CNBC Markets",
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
    ),
    (
        "Google News US Markets",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("US stock market S&P 500 Dow Nasdaq Fed Treasury yield")
        + "&hl=en-US&gl=US&ceid=US:en",
    ),
]


def http_get(url: str, timeout: int = 12) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_yahoo_quote(symbol: str) -> dict[str, Any] | None:
    encoded = urllib.parse.quote(symbol, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?interval=1d&range=5d"
    try:
        raw = http_get(url, timeout=10)
        payload = json.loads(raw.decode("utf-8"))
        result = payload["chart"]["result"][0]
        meta = result["meta"]
        price = float(meta["regularMarketPrice"])
        mkt_ts = meta.get("regularMarketTime")
        mkt_date = datetime.fromtimestamp(mkt_ts, tz=timezone.utc).date() if mkt_ts else None

        timestamps = result.get("timestamp") or []
        closes = (result.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
        prior_closes = []
        for ts, close in zip(timestamps, closes):
            if close is None:
                continue
            bar_date = datetime.fromtimestamp(ts, tz=timezone.utc).date()
            if mkt_date is None or bar_date < mkt_date:
                prior_closes.append(float(close))

        if prior_closes:
            prev = prior_closes[-1]
        else:
            prev = float(meta.get("previousClose") or meta.get("chartPreviousClose") or price)

        diff = price - prev
        pct = (diff / prev * 100.0) if prev else 0.0
        return {"price": price, "diff": diff, "pct": pct}
    except Exception:
        return None


def strip_html(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def classify_news(title: str, desc: str) -> tuple[str, str, str, str]:
    blob = f"{title} {desc}".lower()
    if any(k in blob for k in ("chip", "nvidia", "semiconductor", "amd", "tsmc", "ai chip", "晶片", "半導體", "台積電", "輝達")):
        return ("科技與晶片", "高衝擊", "warn", "留意板塊波動")
    if any(k in blob for k in ("fed", "fomc", "rate", "yield", "treasury", "inflation", "pce", "cpi", "聯儲", "美債", "債息", "利率", "通脹", "加息", "減息")):
        return ("聯儲局與債息", "高衝擊", "warn", "宏觀利率主導")
    if any(k in blob for k in ("crude", "brent", "wti", "oil price", "gold", "silver", "copper", "iran", "houthi", "saudi", "hormuz", "油價", "原油", "黃金", "金價", "白銀", "期銅", "中東", "胡塞", "霍爾木茲", "沙特", "戰爭")):
        return ("地緣與油金", "中衝擊", "warn", "商品風險溢價")
    if any(k in blob for k in ("hang seng", "hong kong", "china", "nikkei", "boj", "yen", "kospi", "恒指", "港股", "中國", "日本", "日圓", "亞洲")):
        return ("亞太與港股", "中衝擊", "soft", "亞太資金動向")
    return ("美股焦點", "高衝擊", "soft", "焦點市況")


def fetch_rss_news(max_items: int = 12) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    now_hkt = datetime.now(HKT)

    for source_name, url in RSS_FEEDS:
        try:
            raw = http_get(url, timeout=12)
            root = ET.fromstring(raw)
        except Exception:
            continue

        for node in root.findall(".//item")[:8]:
            title = strip_html(node.findtext("title", ""))
            if not title or title.lower() in seen_titles:
                continue
            seen_titles.add(title.lower())
            desc = strip_html(node.findtext("description", ""))
            pub_raw = node.findtext("pubDate", "")
            try:
                pub_dt = parsedate_to_datetime(pub_raw).astimezone(HKT)
                pub_str = pub_dt.strftime("%Y-%m-%d %H:%M HKT")
            except Exception:
                pub_str = now_hkt.strftime("%Y-%m-%d %H:%M HKT")

            category, impact, impact_type, sentiment = classify_news(title, desc)
            summary = desc[:160] + ("…" if len(desc) > 160 else "") if desc else title
            sent_dir = "down" if any(k in title.lower() for k in ("fall", "drop", "slump", "plunge", "跌", "受壓", "低")) else "up"
            items.append(
                {
                    "id": f"rss-{len(items) + 1}",
                    "category": category,
                    "impact": impact,
                    "impactType": impact_type,
                    "sentiment": sentiment,
                    "sentDir": sent_dir,
                    "time": pub_str,
                    "title": title,
                    "summary": summary,
                    "detail": desc or summary,
                    "marketImpact": "請點擊原新聞或配合當日美股指數及債息走勢判讀短線衝擊。",
                    "source": source_name,
                    "tickers": "MACRO · US",
                }
            )
            if len(items) >= max_items:
                return items
    return items


def fmt_price(value: float, prefix: str = "", decimals: int = 2) -> str:
    return f"{prefix}{value:,.{decimals}f}"


def fmt_signed(value: float, suffix: str = "", decimals: int = 2) -> str:
    sign = "+" if value >= 0 else ""
    return f"{sign}{value:,.{decimals}f}{suffix}"


def build_brief() -> dict[str, Any]:
    now_hkt = datetime.now(HKT)
    us_indices = []
    for ysym, code, name, invert_good in US_INDEX_SYMBOLS:
        q = fetch_yahoo_quote(ysym)
        if not q:
            continue
        dir_str = "up" if q["diff"] >= 0 else "down"
        us_indices.append(
            {
                "symbol": code,
                "name": name,
                "price": fmt_price(q["price"]),
                "change": fmt_signed(q["diff"]),
                "pct": fmt_signed(q["pct"], "%"),
                "dir": dir_str,
                "note": "即時抓自 Yahoo Finance",
                "invertGood": invert_good,
            }
        )

    asia_indices = []
    for ysym, name in ASIA_SYMBOLS:
        q = fetch_yahoo_quote(ysym)
        if not q:
            continue
        asia_indices.append(
            {
                "name": name,
                "price": fmt_price(q["price"]),
                "pct": fmt_signed(q["pct"], "%"),
                "dir": "up" if q["diff"] >= 0 else "down",
                "note": fmt_signed(q["diff"], " 點"),
            }
        )

    cross_assets = []
    for ysym, name, prefix in CROSS_ASSET_SYMBOLS:
        q = fetch_yahoo_quote(ysym)
        if not q:
            continue
        decimals = 4 if "EUR" in ysym else 2
        cross_assets.append(
            {
                "name": name,
                "level": fmt_price(q["price"], prefix, decimals),
                "pct": fmt_signed(q["pct"], "%"),
                "dir": "up" if q["diff"] >= 0 else "down",
                "note": "Yahoo Finance 最新報價",
            }
        )

    yield_curve = []
    for tenor, ysym in [("3M", "^IRX"), ("5Y", "^FVX"), ("10Y", "^TNX"), ("30Y", "^TYX")]:
        q = fetch_yahoo_quote(ysym)
        if q:
            bps = round(q["diff"] * 100)
            yield_curve.append({"tenor": tenor, "value": round(q["price"], 2), "delta": f"{bps:+d}"})

    mover_rows = []
    for ysym, name in MOVER_SYMBOLS:
        q = fetch_yahoo_quote(ysym)
        if not q:
            continue
        mover_rows.append(
            {
                "ticker": ysym,
                "name": name,
                "price": fmt_price(q["price"], "$"),
                "pct": fmt_signed(q["pct"], "%"),
                "pct_num": q["pct"],
                "reason": "Yahoo Finance 單日變動",
            }
        )
    mover_rows.sort(key=lambda r: r["pct_num"], reverse=True)
    gainers = [{k: v for k, v in r.items() if k != "pct_num"} for r in mover_rows[:5] if r["pct_num"] >= 0]
    losers = [{k: v for k, v in r.items() if k != "pct_num"} for r in sorted(mover_rows, key=lambda x: x["pct_num"])[:5] if r["pct_num"] < 0]

    news = fetch_rss_news(max_items=12)

    if not us_indices and not news:
        raise RuntimeError("無法連線外部財經數據源（Yahoo Finance / RSS）。請檢查網絡連線。")

    spx = next((i for i in us_indices if i["symbol"] == "SPX"), None)
    dji = next((i for i in us_indices if i["symbol"] == "DJI"), None)
    ixic = next((i for i in us_indices if i["symbol"] == "IXIC"), None)
    summary_parts = []
    if spx:
        summary_parts.append(f"標普 500 報 {spx['price']}（{spx['pct']}）")
    if dji:
        summary_parts.append(f"道指報 {dji['price']}（{dji['pct']}）")
    if ixic:
        summary_parts.append(f"納指報 {ixic['price']}（{ixic['pct']}）")
    exec_summary = (
        f"自動更新（{now_hkt.strftime('%Y-%m-%d %H:%M HKT')}）："
        + ("、".join(summary_parts) if summary_parts else "已抓取最新環球財經頭條")
        + f"。共整理 {len(news)} 則最新國際經濟與美股焦點新聞。"
    )

    return {
        "updatedAt": now_hkt.strftime("%Y-%m-%d %H:%M HKT"),
        "usSessionDate": now_hkt.strftime("%Y-%m-%d"),
        "sourceMode": "即時連線更新",
        "execSummary": exec_summary,
        "usIndices": us_indices,
        "yieldCurve": yield_curve or [{"tenor": "10Y", "value": 0.0, "delta": "0"}],
        "asiaIndices": asia_indices,
        "gainers": gainers,
        "losers": losers,
        "crossAssets": cross_assets,
        "news": news,
        "calendar": [
            {
                "day": "自動更新提醒",
                "timeHKT": "每 3 小時整點",
                "timeET": "00/03/06/09/12/15/18/21 HKT",
                "event": "本機 RSS 與 Yahoo Finance 自動同步",
                "impact": "提示",
                "detail": "建議搭配 `brief_data.json` 及本工具介面定時檢視最新經濟數據與美股動態。",
            }
        ],
    }


def save_brief() -> dict[str, Any]:
    data = build_brief()
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{datetime.now(HKT).strftime('%Y-%m-%d %H:%M:%S HKT')}] 已更新 {DATA_FILE}（新聞 {len(data['news'])} 則、美股指數 {len(data['usIndices'])} 個）")
    return data


def seconds_until_next_3h_slot() -> float:
    now = datetime.now(HKT)
    next_hour = ((now.hour // 3) + 1) * 3
    if next_hour >= 24:
        target = (now + timedelta(days=1)).replace(hour=0, minute=0, second=5, microsecond=0)
    else:
        target = now.replace(hour=next_hour, minute=0, second=5, microsecond=0)
    return max(60.0, (target - now).total_seconds())


def daemon_loop() -> None:
    while True:
        try:
            save_brief()
        except Exception as exc:
            print(f"[警告] 更新失敗：{exc}")
        wait_s = seconds_until_next_3h_slot()
        print(f"[排程] 將於 {wait_s / 60:.1f} 分鐘後（下一個 3 小時整點 HKT）再次更新。")
        time.sleep(wait_s)


class BriefHandler(BaseHTTPRequestHandler):
    STATIC_MAP = {
        "/": ("index.html", "text/html; charset=utf-8"),
        "/index.html": ("index.html", "text/html; charset=utf-8"),
        "/brief_data.json": ("brief_data.json", "application/json; charset=utf-8"),
        "/manifest.json": ("manifest.json", "application/manifest+json; charset=utf-8"),
        "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
        "/icon-512.png": ("icon-512.png", "image/png"),
    }

    def do_GET(self) -> None:
        clean_path = self.path.split("?", 1)[0]
        if clean_path == "/api/brief":
            if not DATA_FILE.exists():
                try:
                    save_brief()
                except Exception as exc:
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"))
                    return
            body = DATA_FILE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if clean_path in self.STATIC_MAP:
            filename, ctype = self.STATIC_MAP[clean_path]
            fpath = BASE_DIR / filename
            if fpath.exists():
                body = fpath.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store" if filename.endswith(".json") else "public, max-age=300")
                self.end_headers()
                self.wfile.write(body)
                return

        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write("Not found\n".encode("utf-8"))

    def log_message(self, format: str, *args: Any) -> None:
        return


def main() -> None:
    parser = argparse.ArgumentParser(description="環球經濟晨早新聞每 3 小時自動更新器")
    parser.add_argument("--once", action="store_true", help="立即執行一次抓取並儲存 brief_data.json")
    parser.add_argument("--daemon", action="store_true", help="對齊香港時間每 3 小時常駐更新")
    parser.add_argument("--serve", action="store_true", help="啟動本機 API 伺服器並在背景每 3 小時自動更新")
    parser.add_argument("--port", type=int, default=8765, help="API 伺服器埠號（預設 8765）")
    args = parser.parse_args()

    if args.serve:
        t = threading.Thread(target=daemon_loop, daemon=True)
        t.start()
        server = HTTPServer(("127.0.0.1", args.port), BriefHandler)
        print(f"API 已啟動：http://127.0.0.1:{args.port}/api/brief （每 3 小時自動更新）")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n已停止伺服器。")
        return

    if args.daemon:
        daemon_loop()
        return

    save_brief()


if __name__ == "__main__":
    main()
