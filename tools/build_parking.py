# -*- coding: utf-8 -*-
"""建出全台「嘟嘟房 / 台灣聯通」場站主檔（含經緯度）。

三個資料源合併：
  1. 嘟嘟房官網 WebMethod  p2_map.aspx/Search          -> 全台場站（官方座標）
     再逐場抓 p2_parklist.aspx/SearchDetail            -> 營業項目(臨停/月租)、費率、可否停休旅車
  2. 台灣聯通官網 WebSocket wss://.../ada/public        -> 全台場站（官方座標、
     車位數、車高限制、臨停/月租費率、即時剩餘車位）
  3. 臺北市停管處開放資料 TCMSV_alldesc.json           -> 只有台北市：車位數、費率、「即時空位」用的場站 id

輸出：data/parking_lots.json
用法：python tools/build_parking.py            # 全部重抓（嘟嘟房逐場抓明細，約 20 分鐘）
      python tools/build_parking.py --no-detail  # 跳過嘟嘟房逐場明細
      快取放在 data/cache/，重跑時自動沿用；加 --refresh 可強制重抓。
"""
from __future__ import print_function
import argparse
import csv
import io
import json
import math
import os
import re
import sys
import time
import urllib.request

from pyproj import Transformer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from geocode import Geocoder, NearestDoor  # noqa: E402
import logbook  # noqa: E402

blog = logbook.get_logger("build.parking", to_build_log=True)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "cache")
OUT = os.path.join(ROOT, "data", "parking_lots.json")

DODO_SEARCH = "https://www.dodohome.com.tw/p2_map.aspx/Search"
DODO_DETAIL = "https://www.dodohome.com.tw/p2_parklist.aspx/SearchDetail"
DODO_REFERER = "https://www.dodohome.com.tw/p2_map.aspx"
TONLIN_WS = "wss://www.taiwan-parking.com.tw/ada/public"
TONLIN_ORIGIN = "https://www.taiwan-parking.com.tw"
CITY_JSON = "https://tcgbusfs.blob.core.windows.net/blobtcmsv/TCMSV_alldesc.json"

UA = "taipei-parking-finder/1.0 (route planning; contact: local use)"
FIXES = os.path.join(ROOT, "tools", "lot_fixes.json")
MATCH_RADIUS_M = 180.0        # 官方場站 <-> 市府開放資料 的配對半徑


def jpost(url, payload, referer=None, timeout=60):
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": UA,
               "X-Requested-With": "XMLHttpRequest"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, data=body, headers=headers)
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))


def jget(url, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))


def cached(name, build, refresh=False):
    path = os.path.join(CACHE, name)
    if not refresh and os.path.exists(path):
        return json.load(io.open(path, encoding="utf-8"))
    data = build()
    if not os.path.isdir(CACHE):
        os.makedirs(CACHE)
    io.open(path, "w", encoding="utf-8").write(json.dumps(data, ensure_ascii=False))
    return data


def haversine(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def short_name(name, brand):
    """把兩邊的場站名化到同一個比較基準：去品牌前綴、去「停車場/場/站」尾綴。"""
    n = (name or "").replace("臺", "台").strip()
    n = re.sub(r"^(嘟嘟房|台灣聯通)", "", n)
    n = re.sub(r"\(.*?\)|（.*?）", "", n)
    n = re.sub(r"(停車場|車場)$", "", n)
    n = re.sub(r"(場|站)$", "", n)
    return n.strip()


# ---------------------------------------------------------------- 嘟嘟房

def fetch_dodo_list():
    """嘟嘟房全台場站表格（HTML 片段）-> 結構化清單。"""
    html = jpost(DODO_SEARCH, {"selCountry": "ALL", "selService": "", "strLat": "",
                               "strLng": ""}, DODO_REFERER)["d"]
    out = []
    for tr in re.findall(r"<tr>(.*?)</tr>", html, flags=re.S):
        tds = re.findall(r"<td class='f\d'[^>]*>(.*?)</td>", tr, flags=re.S)
        if len(tds) < 6:
            continue
        strip = lambda s: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip()
        code = re.search(r"CallParkDetail\('([^']+)'\)", tds[4])
        geo = re.search(r"X=([\d.]+)&?\w*=?.*?Y=([\d.]+)", tds[5])
        out.append({"code": code.group(1) if code else "",
                    "name": strip(tds[0]), "address": strip(tds[1]),
                    "tel": strip(tds[2]), "hours": strip(tds[3]),
                    "lon": float(geo.group(1)) if geo else None,
                    "lat": float(geo.group(2)) if geo else None})
    return out


# 明細陣列的欄位位置（對照 p2_parkdetail.aspx 的欄位標籤）
D_HOURS, D_ITEMS, D_TYPE, D_RENT, D_TEMP, D_SUV, D_STATUS = 4, 5, 6, 7, 8, 13, 24


def fetch_dodo_details(codes):
    out = {}
    for i, code in enumerate(codes, 1):
        try:
            out[code] = jpost(DODO_DETAIL, {"park_id": code},
                              DODO_REFERER + "?park_id=" + code, timeout=30)["d"]
        except Exception as exc:
            blog.warning("嘟嘟房明細抓取失敗 code=%s：%s", code, exc)
            out[code] = None
        if i % 25 == 0:
            print("  明細 %d/%d" % (i, len(codes)))
        time.sleep(0.15)
    return out


# ---------------------------------------------------------------- 台灣聯通

def fetch_tonlin_list():
    from websocket import create_connection
    ws = create_connection(TONLIN_WS, origin=TONLIN_ORIGIN, timeout=60)
    ws.send(json.dumps({"entity": "parking", "action": "list_parkings",
                        "payload": {"row": 10000, "page": 1, "county": "",
                                    "district": "", "parking_type": ""}}))
    lots = []
    for _ in range(8):
        doc = json.loads(ws.recv())
        if doc.get("parkings"):
            lots = doc["parkings"]
            break
    ws.close()
    return lots


# ---------------------------------------------------------------- 市府開放資料

def fetch_city_lots():
    doc = jget(CITY_JSON)
    tf = Transformer.from_crs("EPSG:3826", "EPSG:4326", always_xy=True)
    out = []
    for p in doc["data"]["park"]:
        name = p.get("name", "")
        brand = "嘟嘟房" if "嘟嘟房" in name else ("台灣聯通" if "聯通" in name else None)
        if not brand:
            continue
        try:
            x, y = float(p["tw97x"]), float(p["tw97y"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (150000 < x < 400000 and 2600000 < y < 2900000):
            continue
        lon, lat = tf.transform(x, y)
        out.append({"id": p["id"], "brand": brand, "name": name,
                    "district": p.get("area", ""),
                    "address": "臺北市" + p.get("area", "") + p.get("address", ""),
                    "lat": round(lat, 6), "lon": round(lon, 6),
                    "car": p.get("totalcar", 0), "motor": p.get("totalmotor", 0),
                    "service_time": p.get("serviceTime", ""),
                    "fee": re.sub(r"\s+", " ", p.get("payex") or "").strip(),
                    "ev_charger": p.get("ChargingStation", "0") == "1"})
    return {"updated": doc["data"].get("UPDATETIME", ""), "lots": out}


# ---------------------------------------------------------------- 合併

def build(args):
    print("1/3 嘟嘟房官網 ...")
    dodo = cached("dodo_list.json", fetch_dodo_list, args.refresh)
    dodo_tp = [d for d in dodo if d["lat"]]
    print("    全台 %d 場，有座標 %d 場" % (len(dodo), len(dodo_tp)))
    blog.info("嘟嘟房官網：全台 %d 場，有座標 %d 場", len(dodo), len(dodo_tp))
    details = {}
    if not args.no_detail:
        details = cached("dodo_details.json",
                         lambda: fetch_dodo_details([d["code"] for d in dodo_tp if d["code"]]),
                         args.refresh)

    print("2/3 台灣聯通官網 ...")
    tonlin = cached("tonlin_list.json", fetch_tonlin_list, args.refresh)
    tonlin_tp = [t for t in tonlin
                 if t.get("latitude") and t.get("is_visible")]
    print("    全台 %d 場，公開且有座標 %d 場" % (len(tonlin), len(tonlin_tp)))
    blog.info("台灣聯通官網：全台 %d 場，公開且有座標 %d 場", len(tonlin), len(tonlin_tp))

    print("3/3 臺北市停管處開放資料 ...")
    city = cached("city_lots.json", fetch_city_lots, args.refresh)
    print("    品牌場站 %d 筆（資料時間 %s）" % (len(city["lots"]), city["updated"]))
    blog.info("停管處開放資料：品牌場站 %d 筆，資料時間 %s", len(city["lots"]), city["updated"])

    lots = []
    for d in dodo_tp:
        det = details.get(d["code"]) or []
        get = lambda i: (det[i].strip() if len(det) > i and det[i] else "")
        items = get(D_ITEMS)
        lots.append({
            "key": "DODO-" + (d["code"] or d["name"]),
            "brand": "嘟嘟房", "name": d["name"], "code": d["code"],
            "address": d["address"].replace("台北市", "臺北市"),
            "lat": round(d["lat"], 6), "lon": round(d["lon"], 6),
            "hours": get(D_HOURS) or d["hours"],
            "items": items,
            "hourly": ("臨停" in items) if items else None,
            "monthly": ("月租" in items) if items else None,
            "lot_type": get(D_TYPE),
            "fee_hourly": get(D_TEMP),
            "fee_monthly": get(D_RENT),
            "suv_ok": ("可停休旅車" in get(D_SUV)) if get(D_SUV) else None,
            "status": get(D_STATUS),
            "tel": d["tel"],
            "sources": ["嘟嘟房官網"],
        })

    for t in tonlin_tp:
        title = t["title"]
        lots.append({
            "key": "TONLIN-" + str(t.get("parking_id") or t["id"]),
            "brand": "台灣聯通", "name": title, "code": str(t.get("parking_id") or ""),
            "address": t["address"].replace("台北市", "臺北市"),
            "lat": round(float(t["latitude"]), 6), "lon": round(float(t["longitude"]), 6),
            "hours": "", "items": "",
            "hourly": bool(t.get("is_temp")) and "純月租" not in title,
            "monthly": bool(t.get("is_rent")) or "月租" in title,
            "lot_type": "/".join(k for k, v in (("塔式", t.get("is_tower")),
                                                ("地下", t.get("is_underground")),
                                                ("平面", t.get("is_street")),
                                                ("車庫", t.get("is_garage"))) if v),
            "fee_hourly": re.sub(r"\s+", " ", (t.get("temp_description") or "")).strip(),
            "fee_monthly": str(t.get("rent_whole") or ""),
            "car_space": t.get("total_space") or 0,
            "max_height": t.get("max_height"),
            "suv_ok": None if t.get("max_height") in (None, 0) else float(t["max_height"]) >= 1.9,
            "remain_space": t.get("remain_space"),
            "remain_updated": t.get("remain_updated_at"),
            "status": "",
            "tel": t.get("contact_phone") or "",
            "sources": ["台灣聯通官網"],
        })

    # 把市府開放資料接上去（補車位數、費率、即時空位 id）。
    # 先比名稱（同名場站兩邊座標可能差數百公尺），再比距離；並且一對一配對，
    # 避免「潭美 / 潭二」這種相鄰但不同的場站被併成一筆。
    # 行政區一律由座標反查最近門牌：官網地址常有「高雄區苓雅區」這類筆誤，座標反而可靠
    door = NearestDoor()
    fixes = json.load(io.open(FIXES, encoding="utf-8"))
    for lot in lots:
        fix = fixes.get("%s %s" % (lot["brand"], lot["name"]))
        if fix and haversine(lot["lat"], lot["lon"], *fix["was"]) < 30:
            lot["lat"], lot["lon"] = fix["to"]
            lot["coord_fixed"] = fix["why"]
            blog.info("已修正官網座標：%s %s（%s）", lot["brand"], lot["name"], fix["why"])
        lot["county"], lot["district"], _ = door.at(lot["lat"], lot["lon"])

    pairs = []
    for li, lot in enumerate(lots):
        if lot["county"] != "台北市":
            continue
        for ci, c in enumerate(city["lots"]):
            if c["brand"] != lot["brand"]:
                continue
            dist = haversine(lot["lat"], lot["lon"], c["lat"], c["lon"])
            same_name = short_name(c["name"], c["brand"]) == short_name(lot["name"], lot["brand"])
            if same_name or dist < MATCH_RADIUS_M:
                pairs.append((0 if same_name else 1, dist, li, ci))
    pairs.sort()
    used_lot, matched = set(), {}
    for _, dist, li, ci in pairs:
        if li in used_lot or ci in matched:
            continue
        used_lot.add(li)
        matched[ci] = (li, dist)
    for ci, (li, bestd) in matched.items():
        lot, c = lots[li], city["lots"][ci]
        lot["city_id"] = c["id"]
        lot["city_name"] = c["name"]
        lot["match_dist_m"] = int(round(bestd))
        lot.setdefault("car_space", 0)
        if not lot["car_space"]:
            lot["car_space"] = c["car"]
        lot["motor_space"] = c["motor"]
        if not lot.get("fee_hourly"):
            lot["fee_hourly"] = c["fee"]
        if not lot.get("hours"):
            lot["hours"] = c["service_time"]
        lot["ev_charger"] = c["ev_charger"]
        lot["sources"].append("臺北市停管處")

    # 開放資料裡有、官方清單沒配到的，也留下來（可能是改名或未上官網）
    for i, c in enumerate(city["lots"]):
        if i in matched:
            continue
        lots.append({
            "key": "CITY-" + c["id"], "brand": c["brand"], "name": c["name"], "code": "",
            "county": "台北市", "district": c["district"], "address": c["address"],
            "lat": c["lat"], "lon": c["lon"], "hours": c["service_time"], "items": "",
            "hourly": None, "monthly": None, "lot_type": "",
            "fee_hourly": c["fee"], "fee_monthly": "",
            "car_space": c["car"], "motor_space": c["motor"], "max_height": None,
            "suv_ok": None, "status": "", "tel": "",
            "city_id": c["id"], "ev_charger": c["ev_charger"],
            "sources": ["臺北市停管處"],
        })

    for lot in lots:
        lot.setdefault("car_space", 0)
        lot.setdefault("city_id", None)

    lots.sort(key=lambda r: (r["brand"], r["county"], r["district"], r["name"]))
    meta = {
        "generated_hint": "由 tools/build_parking.py 產生",
        "sources": {
            "嘟嘟房官網": DODO_SEARCH,
            "台灣聯通官網": TONLIN_WS,
            "臺北市停管處開放資料": CITY_JSON,
        },
        "fetched": time.strftime("%Y-%m-%d", time.localtime(
            os.path.getmtime(os.path.join(CACHE, "dodo_list.json")))),
        "city_data_updated": city["updated"],
        "count": len(lots),
        "by_brand": {},
        "lots": lots,
    }
    for b in ("嘟嘟房", "台灣聯通"):
        meta["by_brand"][b] = sum(1 for l in lots if l["brand"] == b)
    io.open(OUT, "w", encoding="utf-8").write(json.dumps(meta, ensure_ascii=False, indent=1))
    write_csv(lots)
    only_city = sum(1 for l in lots if l["key"].startswith("CITY-"))
    print("\n寫出 %s\n  共 %d 場：%s\n  其中僅見於市府開放資料 %d 場"
          % (OUT, len(lots), meta["by_brand"], only_city))

    # 官網的座標與地址互相核對：差很多的要人工查證，確定官網錯了再寫進 lot_fixes.json
    gc = Geocoder()
    for l in lots:
        g = gc.geocode(l["address"])
        if g.get("level") != "door" or g.get("alternatives"):
            continue
        off = int(haversine(l["lat"], l["lon"], g["lat"], g["lon"]))
        if off > 500:
            blog.warning("座標與地址差 %dm：%s %s（%s）座標 %.5f,%.5f", off, l["brand"], l["name"],
                         l["address"], l["lat"], l["lon"])

    # 資料品質警訊：這些是下次改進時該優先檢查的
    blog.info("合併完成：共 %d 場 %s；僅見於市府資料 %d 場",
              len(lots), meta["by_brand"], only_city)
    far = [l for l in lots if (l.get("match_dist_m") or 0) > 150]
    for l in far:
        blog.warning("官方/市府配對距離偏大 %dm：%s ←→ %s（可能不是同一場）",
                     l["match_dist_m"], l["name"], l.get("city_name"))
    no_space = [l["name"] for l in lots if not l.get("car_space")]
    if no_space:
        blog.info("沒有車位數的場站 %d 個：%s", len(no_space), "、".join(no_space[:20]))
    no_fee = [l["name"] for l in lots if not l.get("fee_hourly")]
    if no_fee:
        blog.info("沒有臨停費率的場站 %d 個：%s", len(no_fee), "、".join(no_fee[:20]))
    unknown = [l["name"] for l in lots if l.get("hourly") is None]
    if unknown:
        blog.info("不確定能否臨停的場站 %d 個：%s", len(unknown), "、".join(unknown[:20]))


def cell(v):
    if isinstance(v, list):
        return "+".join(v)
    if isinstance(v, bool):
        return "是" if v else "否"
    return "" if v is None else v


def write_csv(lots):
    cols = [("brand", "品牌"), ("name", "場站名"), ("county", "縣市"), ("district", "行政區"),
            ("address", "地址"), ("lat", "緯度"), ("lon", "經度"), ("car_space", "小型車位"),
            ("hourly", "可臨停"), ("monthly", "可月租"), ("suv_ok", "可停休旅車"),
            ("max_height", "車高限制m"), ("hours", "營業時間"), ("fee_hourly", "臨停費率"),
            ("tel", "電話"), ("sources", "資料來源"), ("coord_fixed", "座標修正說明")]
    with io.open(OUT.replace(".json", ".csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([c[1] for c in cols])
        w.writerows([cell(l.get(k)) for k, _ in cols] for l in lots)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true", help="忽略 data/cache，全部重抓")
    ap.add_argument("--no-detail", action="store_true", help="跳過嘟嘟房逐場明細")
    build(ap.parse_args())


if __name__ == "__main__":
    main()
