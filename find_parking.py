# -*- coding: utf-8 -*-
"""台北市「嘟嘟房 / 台灣聯通」最近停車場查詢。

    python find_parking.py 台北市信義區市府路45號
    python find_parking.py 小巨蛋 --top 5
    python find_parking.py 大安區信義路4段236號 --brand 嘟嘟房
    python find_parking.py 中山區長春路17號 --route        # 加算實際行車距離/時間
    python find_parking.py 信義區松高路11號 --live         # 加查即時剩餘車位
    python find_parking.py 內湖區瑞光路399號 --suv         # 只看可停休旅車/9人座
    python find_parking.py --file addresses.txt --json     # 批次，輸出 JSON

預設排除「純月租場」（無法臨停），要全部看請加 --all。
"""
from __future__ import print_function
import argparse
import io
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from geocode import Geocoder  # noqa: E402
from places import Places  # noqa: E402
import logbook  # noqa: E402

log = logbook.get_logger("find_parking")

LOTS_JSON = os.path.join(ROOT, "data", "parking_lots.json")
CITY_LIVE = "https://tcgbusfs.blob.core.windows.net/blobtcmsv/TCMSV_allavailable.json"
TONLIN_WS = "wss://www.taiwan-parking.com.tw/ada/public"
TONLIN_ORIGIN = "https://www.taiwan-parking.com.tw"
OSRM = "https://router.project-osrm.org/table/v1/driving/"
NEARBY_M = 2000          # 這個直線距離內都沒有場站，就要特別標註
WALK_MPM = 80.0          # 步行速度：80 公尺/分鐘
ROUTE_CANDIDATES = 3     # --route 時先取直線前 top*N 名再用路網距離重排


def google_maps_url(name, lat, lon):
    """精確座標 + 自訂名稱的 Google 地圖連結。

    用的是 Google 舊版但至今仍支援的 `q=名稱@緯度,經度` 寫法：既不犧牲座標精度
    （不像查地址文字可能被 Google 配對到隔壁棟），開啟後地圖上顯示的也是我們
    給的名稱而不是一串看不懂的經緯度數字。使用者可在地圖頁面裡再點一次
    「路線」才會進入真正的導航模式；Google 目前的官方 URL API
    （developers.google.com/maps/documentation/urls）沒有「精確座標+自訂標籤」
    的對應參數，要做到同等效果得先用 Places API 查出 place_id，那就得要金鑰了。
    """
    return "https://www.google.com/maps?q=" + urllib.parse.quote("%s@%f,%f" % (name, lat, lon))


def haversine(lat1, lon1, lat2, lon2):
    """兩點直線距離（公尺）。"""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def load_lots():
    return json.load(io.open(LOTS_JSON, encoding="utf-8"))


ADDRESSY = re.compile(r"[0-9]+\s*(號|巷|弄|段)|(路|街|大道)$|(路|街|大道)[0-9]")


def looks_like_address(text):
    """有門牌號、巷弄段，或以路/街/大道結尾 -> 當地址處理；其餘先當地標。"""
    return bool(ADDRESSY.search(halfwidth(text)))


def halfwidth(s):
    return "".join(chr(ord(c) - 0xFEE0) if "０" <= c <= "９" else c for c in (s or ""))


def live_city():
    """臺北市停管處即時空位 {場站id: 剩餘小型車位}。"""
    try:
        req = urllib.request.Request(CITY_LIVE, headers={"User-Agent": "parking-finder/1.0"})
        doc = json.loads(urllib.request.urlopen(req, timeout=25).read().decode("utf-8"))
        return dict((p["id"], p.get("availablecar")) for p in doc["data"]["park"])
    except Exception as exc:
        log.warning("停管處即時車位查詢失敗：%s", exc)
        return {}


def live_tonlin():
    """台灣聯通官方即時剩餘車位 {parking_id: 剩餘}。需要 websocket-client。"""
    try:
        from websocket import create_connection
        ws = create_connection(TONLIN_WS, origin=TONLIN_ORIGIN, timeout=30)
        ws.send(json.dumps({"entity": "parking", "action": "list_parkings",
                            "payload": {"row": 10000, "page": 1, "county": "台北市",
                                        "district": "", "parking_type": ""}}))
        out = {}
        for _ in range(8):
            doc = json.loads(ws.recv())
            if doc.get("parkings"):
                for p in doc["parkings"]:
                    if p.get("is_remain"):
                        out[str(p.get("parking_id"))] = p.get("remain_space")
                break
        ws.close()
        return out
    except Exception as exc:
        log.warning("台灣聯通即時車位查詢失敗：%s", exc)
        return {}


def osrm_table(src, dsts):
    """一次查完所有目標的行車距離（公尺）與時間（秒）。失敗回傳全 None。"""
    pts = ";".join("%f,%f" % (p[1], p[0]) for p in [src] + list(dsts))
    url = "%s%s?sources=0&annotations=distance,duration" % (OSRM, pts)
    try:
        doc = json.loads(urllib.request.urlopen(url, timeout=30).read().decode("utf-8"))
        dist = (doc.get("distances") or [[]])[0][1:]
        dur = (doc.get("durations") or [[]])[0][1:]
        out = []
        for i in range(len(dsts)):
            d = dist[i] if i < len(dist) else None
            t = dur[i] if i < len(dur) else None
            out.append(None if d is None else (d, t))
        return out
    except Exception as exc:
        log.warning("行車距離查詢失敗（OSRM）：%s", exc)
        return [None] * len(dsts)


def as_landmark(hit, others):
    r = {"lat": hit["lat"], "lon": hit["lon"], "level": "landmark",
         "level_desc": {"curated": "地標（內建別名）", "google": "地標（Google Places）"}
                       .get(hit["source"], "地標（OpenStreetMap）"),
         "rank": 2, "matched": hit["name"] + ("（%s）" % hit["address"] if hit["address"] else ""),
         "tier": hit.get("tier"), "source": hit.get("source"), "mode": "landmark"}
    if others:
        r["alternatives"] = [o["name"] for o in others]
    return r


CURATED = os.path.join(ROOT, "tools", "landmarks.json")


def load_curated():
    """手寫別名表；地標索引還沒建好時當後備。"""
    try:
        d = json.load(io.open(CURATED, encoding="utf-8"))
    except (IOError, ValueError):
        return {}
    return dict((k.replace("臺", "台"), v) for k, v in d.items() if not k.startswith("_"))


def curated_hit(q, geocoder, curated):
    key = q.replace("臺", "台").replace(" ", "")
    if key not in curated:
        return None
    g = geocoder.geocode(curated[key])
    if "error" in g:
        return None
    g["matched"] = "%s（%s）" % (q, g["matched"])
    g["level_desc"] += "・地標對照"
    return g


def resolve(query_text, geocoder, places, use_google=True, curated=None):
    """地址或地標 -> 定位結果。看起來像地址就先查門牌，否則先查地標。"""
    q = (query_text or "").strip()
    curated = curated or {}
    if looks_like_address(q):
        r = geocoder.geocode(q)
        if "error" not in r:
            return r
        hit, others = places.resolve(q, use_google)
        return as_landmark(hit, others) if hit else r

    hit, others = places.resolve(q, use_google=False)
    if hit:
        return as_landmark(hit, others)
    c = curated_hit(q, geocoder, curated)
    if c:
        return c
    r = geocoder.geocode(q)
    if "error" not in r:
        return r
    if use_google:
        hit = places.google(q)
        if hit:
            return as_landmark(hit, [])
    return r


def keep(lot, brand, include_monthly_only, suv_only):
    if brand and lot["brand"] != brand:
        return False
    if not include_monthly_only and lot.get("hourly") is False:
        return False
    if suv_only and lot.get("suv_ok") is not True:
        return False
    return True


def rank(origin, lots, top, brand=None, include_monthly_only=False, suv_only=False):
    rows = [dict(l) for l in lots if keep(l, brand, include_monthly_only, suv_only)]
    for l in rows:
        l["straight_m"] = int(round(haversine(origin[0], origin[1], l["lat"], l["lon"])))
    rows.sort(key=lambda l: l["straight_m"])
    return rows[:top]


def record(address, g, best, opt, elapsed_ms):
    """把這次查詢寫進 logs/queries.jsonl。回傳自動標記的旗標。"""
    if opt.no_log:
        return []
    rec = {"q": address, "ok": "error" not in g,
           "filters": {"brand": opt.brand, "suv": bool(opt.suv),
                       "include_monthly": bool(opt.all), "top": opt.top,
                       "route": bool(opt.route), "live": bool(opt.live)},
           "ms": elapsed_ms, "note": opt.note, "marked_wrong": bool(opt.wrong)}
    if "error" in g:
        rec["error"] = g["error"]
        rec["parsed"] = g.get("parsed")
    else:
        rec.update({"mode": g.get("mode", "address"), "level": g.get("level"),
                    "tier": g.get("tier"), "source": g.get("source"),
                    "matched": g.get("matched"), "lat": g.get("lat"), "lon": g.get("lon"),
                    "alts": g.get("alternatives", []), "n_results": len(best)})
        if best:
            b = best[0]
            rec["top"] = {"key": b.get("key"), "brand": b["brand"], "name": b["name"],
                          "m": b["straight_m"], "drive_m": b.get("drive_m")}
    return logbook.log_query(rec)


def query(address, geocoder, lots, places, opt, live=None, curated=None):
    t0 = time.time()
    g = resolve(address, geocoder, places, not opt.no_google, curated)
    if "error" in g:
        record(address, g, [], opt, int((time.time() - t0) * 1000))
        return {"query": address, "error": g["error"], "parsed": g.get("parsed")}
    origin = (g["lat"], g["lon"])
    pick = lambda n: rank(origin, lots, n, opt.brand, opt.all, opt.suv)
    closest = pick(1)
    none_nearby = bool(closest) and closest[0]["straight_m"] > NEARBY_M
    if opt.route:
        best = pick(max(opt.top * ROUTE_CANDIDATES, opt.top + 4))
        legs = osrm_table(origin, [(x["lat"], x["lon"]) for x in best])
        for l, rt in zip(best, legs):
            if rt and rt[0] is not None:
                l["drive_m"] = int(round(rt[0]))
                if rt[1] is not None:
                    l["drive_min"] = round(rt[1] / 60.0, 1)
        best.sort(key=lambda l: l.get("drive_m", l["straight_m"] * 1.4))
        best = best[:opt.top]
    else:
        best = pick(opt.top)
    for l in best:
        l["walk_min"] = round(l["straight_m"] / WALK_MPM, 1)
        l["map_url"] = google_maps_url("%s %s" % (l["brand"], l["name"]), l["lat"], l["lon"])
        if live:
            av = None
            if l["brand"] == "台灣聯通" and l.get("code"):
                av = live["tonlin"].get(str(l["code"]))
            if av is None and l.get("city_id"):
                av = live["city"].get(l["city_id"])
            l["available_car"] = av
    flags = record(address, g, best, opt, int((time.time() - t0) * 1000))
    return {"query": address,
            "origin": {"lat": g["lat"], "lon": g["lon"]},
            "matched_address": g["matched"],
            "precision": g["level_desc"],
            "precision_rank": g["rank"],
            "alternatives": g.get("alternatives", []),
            "flags": flags,
            "none_within_2km": none_nearby,
            "results": best}


FLAG_TEXT = {
    "low_precision": "定位只到路段/行政區，不是門牌",
    "fuzzy": "地標是模糊比對來的，請確認是不是你要的",
    "far": "最近的場站超過 800 公尺",
    "no_lots": "篩選條件把場站全濾掉了",
    "marked_wrong": "已標記為錯誤",
}


def flags(lot):
    out = []
    if lot.get("hourly") is False:
        out.append("純月租")
    if lot.get("suv_ok") is True:
        out.append("可停休旅車")
    elif lot.get("suv_ok") is False:
        out.append("車高限" + str(lot.get("max_height")) + "m")
    if lot.get("ev_charger"):
        out.append("充電樁")
    return "・".join(out)


def fmt(res, opt):
    if "error" in res:
        return "X 查詢：%s\n  %s" % (res["query"], res["error"])
    out = ["■ 查詢：%s" % res["query"],
           "  定位：%s  (%.6f, %.6f)  精度：%s"
           % (res["matched_address"], res["origin"]["lat"], res["origin"]["lon"],
              res["precision"])]
    if res.get("alternatives"):
        out.append("  也可能是：" + "、".join(res["alternatives"]))
    far = res.get("none_within_2km")
    shown = [f for f in res.get("flags") or [] if not (far and f == "far")]
    if shown:
        out.append("  ⚑ " + "、".join(FLAG_TEXT.get(f, f) for f in shown))
    if far:
        out.append("  ⚠ 2 公里內沒有符合條件的合約停車場，以下最靠近的場站全部都超過 2 公里")
    if not res["results"]:
        out.append("  找不到符合條件的停車場")
        return "\n".join(out)
    b = res["results"][0]
    out.append("  → 最近：%s %s（直線 %d 公尺，步行約 %s 分）"
               % (b["brand"], b["name"], b["straight_m"], b["walk_min"]))
    out.append("")
    for i, l in enumerate(res["results"], 1):
        head = "  %2d. %s %s" % (i, l["brand"], l["name"])
        tail = "直線 %dm／步行 %s分" % (l["straight_m"], l["walk_min"])
        if opt.route and l.get("drive_m"):
            tail += "｜行車 %dm／%s分" % (l["drive_m"], l.get("drive_min", "?"))
        if opt.live:
            av = l.get("available_car")
            tail += "｜空位 %s" % ("無資料" if av in (None, -9) else av)
        if far:
            tail += "｜> 2 公里"
        out.append("%s  —  %s" % (head, tail))
        line2 = "      %s" % l["address"]
        if l.get("car_space"):
            line2 += "｜小型車 %s 格" % l["car_space"]
        fl = flags(l)
        if fl:
            line2 += "｜" + fl
        out.append(line2)
        if l.get("hours"):
            out.append("      營業 %s" % l["hours"][:40])
        if l.get("fee_hourly"):
            out.append("      臨停 %s" % l["fee_hourly"][:90])
        if l.get("map_url"):
            out.append("      地圖 %s" % l["map_url"])
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="台北市嘟嘟房/台灣聯通最近停車場查詢")
    ap.add_argument("address", nargs="*", help="地址或地標（可給多筆）")
    ap.add_argument("--file", help="批次查詢：每行一個地址的文字檔")
    ap.add_argument("--brand", choices=["嘟嘟房", "台灣聯通"], help="只看單一品牌")
    ap.add_argument("--top", type=int, default=3, help="列出幾筆（預設 3）")
    ap.add_argument("--route", action="store_true", help="加算實際行車距離/時間（需網路）")
    ap.add_argument("--live", action="store_true", help="加查即時剩餘車位（需網路）")
    ap.add_argument("--suv", action="store_true", help="只看可停休旅車/9人座的場站")
    ap.add_argument("--all", action="store_true", help="連純月租場也列出")
    ap.add_argument("--no-google", action="store_true",
                    help="即使設了金鑰也不要呼叫 Google Places")
    ap.add_argument("--no-log", action="store_true",
                    help="這次查詢不要寫進 logs/queries.jsonl")
    ap.add_argument("--wrong", action="store_true",
                    help="標記這次的結果是錯的（會記進日誌，供 log_report 彙整）")
    ap.add_argument("--note", help="附一句說明到這次的日誌紀錄")
    ap.add_argument("--json", action="store_true", help="輸出 JSON")
    opt = ap.parse_args()

    queries = list(opt.address)
    if opt.file:
        queries += [x.strip() for x in io.open(opt.file, encoding="utf-8") if x.strip()]
    if not queries:
        ap.error("請給地址，或用 --file")

    data = load_lots()
    geocoder = Geocoder()
    places = Places()
    curated = load_curated()
    live = {"city": live_city(), "tonlin": live_tonlin()} if opt.live else None
    res = [query(q, geocoder, data["lots"], places, opt, live, curated) for q in queries]

    if opt.json:
        print(json.dumps({"city_data_updated": data.get("city_data_updated"),
                          "lot_count": data.get("count"), "queries": res},
                         ensure_ascii=False, indent=1))
    else:
        print("\n\n".join(fmt(r, opt) for r in res))


if __name__ == "__main__":
    main()
