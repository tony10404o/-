#!/usr/bin/env python3
"""
TICC 活動行事曆 -> 永慶房屋活動 -> Discord 推播

用法:
    1. pip install requests beautifulsoup4
    2. 設定環境變數 DISCORD_BOT_TOKEN（機器人 Token）和
       DISCORD_CHANNEL_ID（要推播的頻道 ID）
    3. python ticc_yungching_notify.py            # 檢查並推播「新出現」的活動
       python ticc_yungching_notify.py --all      # 不管有沒有通知過，全部推播一次
       python ticc_yungching_notify.py --test     # 只送一則測試訊息，確認機器人可用
       python ticc_yungching_notify.py --dry-run  # 只在終端機印出結果，不推播、不記錄

已通知過的活動會記在同資料夾的 seen_events.json，避免重複推播。
活動日期有變動時，會視為新資訊再通知一次。

另外，活動開始日期是「明天」（以台北時間計算）時，會再發一則提醒，
每場活動只提醒一次。因此要每天定時執行，提醒才不會漏掉。
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ===== 可自行調整的設定 =====
KEYWORDS = ["永慶"]   # 活動名稱含任一關鍵字就會被抓到
MONTHS_AHEAD = 6      # 從本月起往後共檢查幾個月（含本月）
REQUEST_DELAY = 1.5   # 每個月份請求之間的間隔（秒），對網站客氣一點
# ===========================

CALENDAR_URL = (
    "https://www.ticc.com.tw/wSite/sp?xdUrl=/wSite/ap/lp_Activity_2.jsp"
    "&ctNode=318&CtUnit=96&BaseDSD=7&mp=1&s_showdate={y}-{m:02d}-01"
)
DETAIL_URL = (
    "https://www.ticc.com.tw/wSite/sp?xdUrl=/wSite/ap/cp_Activity.jsp"
    "&ctNode=318&mp=1&bId={bid}"
)
STATE_FILE = Path(__file__).with_name("seen_events.json")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TICC-notify-script/1.0)",
    "Accept-Language": "zh-TW,zh;q=0.9",
}


TAIPEI = timezone(timedelta(hours=8))


def today_tw():
    """台北時間的今天（GitHub 的主機是 UTC，不能直接用 date.today()）。"""
    return datetime.now(TAIPEI).date()


def month_list(n):
    """回傳從本月起 n 個 (年, 月)。"""
    today = today_tw()
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append((y, m))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def fetch_month(y, m):
    resp = requests.get(CALENDAR_URL.format(y=y, m=m), headers=HEADERS, timeout=30)
    resp.raise_for_status()
    resp.encoding = "utf-8"
    return resp.text


def parse_month(html, y, m):
    """從月曆 HTML 取出標題含關鍵字的活動，回傳 {bId: {...}}。"""
    soup = BeautifulSoup(html, "html.parser")
    events = {}
    total_links = 0

    for td in soup.find_all("td"):
        if td.find("td"):  # 略過外層含有巢狀 td 的格子
            continue
        links = [a for a in td.find_all("a", href=True) if "cp_Activity.jsp" in a["href"]]
        if not links:
            continue
        day_match = re.match(r"\s*(\d{1,2})\b", td.get_text(" ", strip=True))
        if not day_match:
            continue
        day = int(day_match.group(1))

        for a in links:
            total_links += 1
            bid_match = re.search(r"bId=(\d+)", a["href"])
            title = a.get_text(strip=True)
            if not bid_match or not any(k in title for k in KEYWORDS):
                continue
            bid = bid_match.group(1)
            ev = events.setdefault(
                bid, {"bid": bid, "title": title, "url": DETAIL_URL.format(bid=bid), "dates": []}
            )
            d = f"{y}-{m:02d}-{day:02d}"
            if d not in ev["dates"]:
                ev["dates"].append(d)

    return events, total_links


def collect_events():
    all_events = {}
    problems = []
    for i, (y, m) in enumerate(month_list(MONTHS_AHEAD)):
        if i:
            time.sleep(REQUEST_DELAY)
        try:
            html = fetch_month(y, m)
        except requests.RequestException as e:
            problems.append(f"{y}-{m:02d} 抓取失敗：{e}")
            continue
        events, total_links = parse_month(html, y, m)
        if total_links == 0:
            # 也可能該月真的沒有任何活動，但先提醒，萬一網站改版才看得出來
            problems.append(f"{y}-{m:02d} 頁面上沒有解析到任何活動（可能尚未開放或網站改版）")
        for bid, ev in events.items():
            if bid in all_events:
                for d in ev["dates"]:
                    if d not in all_events[bid]["dates"]:
                        all_events[bid]["dates"].append(d)
            else:
                all_events[bid] = ev
    for ev in all_events.values():
        ev["dates"].sort()
    return all_events, problems


def event_key(ev):
    return f"{ev['bid']}:{','.join(ev['dates'])}"


def format_dates(dates):
    if len(dates) == 1:
        return dates[0]
    return f"{dates[0]} ~ {dates[-1]}（共 {len(dates)} 天）"


def build_messages(events):
    lines = ["**TICC 行事曆：永慶房屋活動**"]
    for ev in sorted(events, key=lambda e: e["dates"][0]):
        lines.append(f"• {format_dates(ev['dates'])}　{ev['title']}\n  <{ev['url']}>")
    # Discord 單則訊息上限 2000 字，保守切成 1900
    chunks, cur = [], ""
    for line in lines:
        if len(cur) + len(line) + 1 > 1900:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur:
        chunks.append(cur)
    return chunks


NO_CONFIG_MSG = "請先設定環境變數 DISCORD_BOT_TOKEN 和 DISCORD_CHANNEL_ID"


def discord_config():
    """讀取環境變數，回傳 (Token, 頻道ID)；任一未設定回傳 None。"""
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    channel = os.environ.get("DISCORD_CHANNEL_ID", "").strip()
    if token and channel:
        return (token, channel)
    return None


def send_discord(cfg, text):
    token, channel = cfg
    resp = requests.post(
        f"https://discord.com/api/v10/channels/{channel}/messages",
        headers={
            "Authorization": f"Bot {token}",
            "User-Agent": "DiscordBot (ticc-yungching-notify, 1.0)",
        },
        json={"content": text},
        timeout=30,
    )
    if not resp.ok:
        # 常見：401 Token 錯誤、403 機器人沒有該頻道的發言權限、404 頻道 ID 錯誤
        print(f"[Discord 錯誤] HTTP {resp.status_code}：{resp.text[:300]}", file=sys.stderr)
        resp.raise_for_status()
    time.sleep(0.5)


def remind_key(ev):
    return f"remind:{ev['bid']}:{ev['dates'][0]}"


def build_reminder(events):
    lines = ["⏰ **明天有永慶房屋活動**"]
    for ev in sorted(events, key=lambda e: e["title"]):
        lines.append(f"• {format_dates(ev['dates'])}　{ev['title']}\n  <{ev['url']}>")
    return "\n".join(lines)


def load_seen():
    if STATE_FILE.exists():
        try:
            return set(json.loads(STATE_FILE.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            pass
    return set()


def save_seen(seen):
    STATE_FILE.write_text(
        json.dumps(sorted(seen), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="全部推播，不管是否通知過")
    ap.add_argument("--test", action="store_true", help="只送測試訊息")
    ap.add_argument("--dry-run", action="store_true", help="只印出，不推播")
    args = ap.parse_args()

    cfg = discord_config()

    if args.test:
        if not cfg:
            sys.exit(NO_CONFIG_MSG)
        send_discord(cfg, "✅ TICC 永慶活動通知：機器人測試成功")
        print("測試訊息已送出")
        return

    events, problems = collect_events()
    for p in problems:
        print("[警告]", p, file=sys.stderr)

    seen = load_seen()
    to_send = [ev for ev in events.values() if args.all or event_key(ev) not in seen]

    tomorrow = (today_tw() + timedelta(days=1)).isoformat()
    to_remind = [
        ev for ev in events.values()
        if ev["dates"][0] == tomorrow and (args.all or remind_key(ev) not in seen)
    ]

    print(f"共找到 {len(events)} 筆永慶活動，其中 {len(to_send)} 筆要推播新活動通知")
    for ev in sorted(to_send, key=lambda e: e["dates"][0]):
        print(f"  {format_dates(ev['dates'])}  {ev['title']}  {ev['url']}")
    print(f"明天（{tomorrow}）開始的活動：{len(to_remind)} 筆要發提醒")
    for ev in to_remind:
        print(f"  {ev['title']}  {ev['url']}")

    if args.dry_run or not (to_send or to_remind):
        return
    if not cfg:
        sys.exit(NO_CONFIG_MSG)

    if to_send:
        for chunk in build_messages(to_send):
            send_discord(cfg, chunk)
        seen.update(event_key(ev) for ev in to_send)
        save_seen(seen)  # 先存，萬一後面提醒失敗也不會重複發新活動通知
        print("已推播新活動並記錄")

    if to_remind:
        send_discord(cfg, build_reminder(to_remind))
        seen.update(remind_key(ev) for ev in to_remind)
        save_seen(seen)
        print("已發送明日提醒並記錄")


if __name__ == "__main__":
    main()
