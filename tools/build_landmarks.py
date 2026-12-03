# -*- coding: utf-8 -*-
"""建台北市地標索引：打完名字就能定位，不必背地址。

資料源：OpenStreetMap（Overpass API，免金鑰）台北市行政區內所有有名字的地點——
        美術館、飯店、醫院、學校、公園、百貨、捷運站、廟宇、大樓……
地址：   優先用 OSM 自己的 addr:* 標籤；沒有的話用 data/geocode.sqlite 反查最近的門牌。
輸出：   data/landmarks.json

用法：python tools/build_landmarks.py            # 有快取就沿用
      python tools/build_landmarks.py --refresh  # 重新向 Overpass 抓（數分鐘）
"""
from __future__ import print_function
import argparse
import io
import json
import math
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import logbook  # noqa: E402

blog = logbook.get_logger("build.landmarks", to_build_log=True)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "cache")
DB = os.path.join(ROOT, "data", "geocode.sqlite")
OUT = os.path.join(ROOT, "data", "landmarks.json")
CURATED = os.path.join(ROOT, "tools", "landmarks.json")

OVERPASS = ["https://overpass-api.de/api/interpreter"]   # 其他公用鏡像從本機連不上
REQ_TIMEOUT = 240
BBOX = "24.95,121.44,25.22,121.68"      # 台北市外擴一點；之後用門牌格網篩回市內
RETRY_WAIT = [15, 30, 60, 90, 120, 180]  # Overpass 公用站常忙線，退避重試
UA = "taipei-parking-finder/1.0 (local route-planning tool)"

# 分批抓：公用 Overpass 一次吃太大就會 504，拆小比較穩
KEY_GROUPS = [
    ("tourism", ['["tourism"]']),
    ("civic", ['["historic"]', '["man_made"]', '["aeroway"]', '["office"]',
               '["healthcare"]', '["craft"]', '["club"]']),
    ("leisure", ['["leisure"]']),
    ("amenity_big", ['["amenity"~"^(hospital|clinic|university|college|school|theatre|'
                     'cinema|library|arts_centre|exhibition_centre|conference_centre|'
                     'townhall|courthouse|place_of_worship|marketplace|bus_station|'
                     'embassy|community_centre|police|fire_station|kindergarten|'
                     'social_facility|public_building|post_office|bank)$"]'],),
    ("amenity_rest", ['["amenity"~"^(restaurant|cafe|fast_food|bar|pub|food_court|'
                      'ice_cream|pharmacy|veterinary|dentist|doctors|nightclub|'
                      'fuel|car_rental|car_wash|driving_school|internet_cafe)$"]'],),
    ("shop", ['["shop"]']),
    ("building", ['["building"]']),
    ("transit", ['["railway"]', '["public_transport"]']),
]

# 這些值是地圖家具／重複節點，不是人會拿來指路的地標
DROP = {
    "amenity": {"bicycle_rental", "bicycle_parking", "bicycle_repair_station", "parking",
                "parking_space", "parking_entrance", "motorcycle_parking", "vending_machine",
                "waste_basket", "waste_disposal", "bench", "toilets", "drinking_water",
                "atm", "telephone", "post_box", "shelter", "recycling", "charging_station",
                "car_sharing", "fountain", "clock", "smoking_area", "bbq", "hunting_stand"},
    "man_made": {"surveillance", "street_cabinet", "utility_pole", "manhole", "water_tap",
                 "pipeline", "pole", "mast", "monitoring_station", "survey_point"},
    "railway": {"switch", "signal", "level_crossing", "crossing", "buffer_stop", "milestone",
                "subway_entrance", "railway_crossing", "tram_stop"},
    "public_transport": {"platform", "stop_position", "stop_area_group"},
    "leisure": {"pitch", "picnic_table", "playground", "fitness_station", "slipway"},
    "building": {"roof", "hut", "shed", "garage", "garages", "carport", "service"},
}

# 分數越高，同名競爭時越優先；也用來決定模糊比對的排序
WEIGHT = [
    (("tourism", "museum"), 100), (("tourism", "attraction"), 95),
    (("tourism", "gallery"), 92), (("tourism", "zoo"), 92),
    (("tourism", "theme_park"), 90), (("tourism", "hotel"), 88),
    (("tourism", "hostel"), 70), (("tourism", "motel"), 70),
    (("tourism", "viewpoint"), 65), (("tourism", "artwork"), 40),
    (("historic", None), 85),
    (("railway", "station"), 95), (("public_transport", "station"), 93),
    (("aeroway", "aerodrome"), 98), (("aeroway", "terminal"), 90),
    (("amenity", "hospital"), 95), (("amenity", "university"), 95),
    (("amenity", "college"), 88), (("amenity", "school"), 80),
    (("amenity", "theatre"), 88), (("amenity", "cinema"), 85),
    (("amenity", "library"), 85), (("amenity", "arts_centre"), 88),
    (("amenity", "exhibition_centre"), 92), (("amenity", "conference_centre"), 88),
    (("amenity", "townhall"), 90), (("amenity", "courthouse"), 88),
    (("amenity", "place_of_worship"), 82), (("amenity", "marketplace"), 82),
    (("amenity", "bus_station"), 90), (("amenity", "embassy"), 80),
    (("amenity", "community_centre"), 72), (("amenity", "clinic"), 62),
    (("amenity", "police"), 70), (("amenity", "fire_station"), 70),
    (("amenity", "bank"), 45), (("amenity", "restaurant"), 48),
    (("amenity", "cafe"), 42), (("amenity", "fast_food"), 40),
    (("amenity", "pharmacy"), 45), (("amenity", "kindergarten"), 55),
    (("shop", "department_store"), 92), (("shop", "mall"), 92),
    (("shop", "supermarket"), 60), (("shop", "convenience"), 32),
    (("leisure", "park"), 85), (("leisure", "stadium"), 90),
    (("leisure", "sports_centre"), 80), (("leisure", "garden"), 70),
    (("leisure", "nature_reserve"), 75),
    (("office", "government"), 82), (("office", None), 50),
    (("healthcare", None), 60), (("man_made", "tower"), 80),
    (("building", "train_station"), 92), (("building", "retail"), 60),
    (("building", "hotel"), 80), (("building", "hospital"), 85),
    (("building", "public"), 62), (("building", "commercial"), 48),
    (("building", None), 35), (("shop", None), 40), (("amenity", None), 45),
    (("tourism", None), 60), (("leisure", None), 55), (("craft", None), 40),
    (("club", None), 40), (("railway", None), 50), (("public_transport", None), 50),
]


def overpass(query, tag, refresh):
    """抓一批，存快取。公用站忙線時換站＋退避重試。"""
    path = os.path.join(CACHE, "osm_%s.json" % tag)
    if not refresh and os.path.exists(path):
        doc = json.load(io.open(path, encoding="utf-8"))
        print("  [%s] 用快取 %d 筆" % (tag, len(doc.get("elements", []))))
        return doc
    last = None
    for attempt, wait in enumerate(RETRY_WAIT):
        for host in OVERPASS:
            try:
                print("  [%s] 第%d輪 %s ..." % (tag, attempt + 1, host.split("/")[2]))
                req = urllib.request.Request(
                    host, data=urllib.parse.urlencode({"data": query}).encode("utf-8"),
                    headers={"User-Agent": UA,
                             "Content-Type": "application/x-www-form-urlencoded"})
                raw = urllib.request.urlopen(req, timeout=REQ_TIMEOUT).read().decode("utf-8")
                doc = json.loads(raw)
                if not os.path.isdir(CACHE):
                    os.makedirs(CACHE)
                io.open(path, "w", encoding="utf-8").write(raw)
                print("  [%s] %d 筆（%.1f MB）"
                      % (tag, len(doc.get("elements", [])), len(raw) / 1e6))
                blog.info("Overpass %s：%d 筆（%.1f MB，第%d輪）",
                          tag, len(doc.get("elements", [])), len(raw) / 1e6, attempt + 1)
                return doc
            except Exception as exc:
                last = exc
                print("  [%s] %s 失敗：%s" % (tag, host.split("/")[2], exc))
                blog.warning("Overpass %s 第%d輪失敗：%s", tag, attempt + 1, exc)
        print("  [%s] 等 %d 秒再試" % (tag, wait))
        time.sleep(wait)
    print("  [%s] 放棄：%s" % (tag, last))
    blog.error("Overpass %s 全部重試失敗，這批地標會缺：%s", tag, last)
    return {"elements": []}


QUERY_TMPL = """[out:json][timeout:420];
(
%s);
out center tags;
"""


def build_query(filters):
    body = "".join('  nwr["name"]%s(%s);\n' % (f, BBOX) for f in filters)
    return QUERY_TMPL % body


# ---------------------------------------------------------------- 整理

def weight_of(tags):
    best = 0
    for (k, v), w in WEIGHT:
        if k in tags and (v is None or tags[k] == v):
            best = max(best, w)
    if not best:
        return 0
    # 知名度訊號：有維基條目的地點，通常就是一般人口中的那一個
    if tags.get("wikidata") or tags.get("wikipedia"):
        best += 14
    if tags.get("name:en"):
        best += 4
    if tags.get("website") or tags.get("contact:website"):
        best += 2
    return best


def junk(tags):
    for k, bad in DROP.items():
        if tags.get(k) in bad:
            return True
    return False


CELL = 0.004          # 格網邊長（度），約 400 公尺


class Reverse(object):
    """把 25 萬筆門牌放進記憶體格網：用來（一）判斷是否在台北市內、（二）反查最近地址。

    SQLite 的 addr 表沒有空間索引，逐點掃描 7 萬次會太慢，所以一次載入建格網。
    """

    def __init__(self):
        self.grid = {}
        if not os.path.exists(DB):
            print("  ! 找不到 geocode.sqlite，略過地址反查")
            return
        con = sqlite3.connect(DB)
        n = 0
        for dist, road, lane, alley, num, sub, lat, lon in con.execute(
                "SELECT dist, road, lane, alley, num, sub, lat, lon FROM addr"):
            s = "臺北市" + dist + road
            if lane:
                s += "%d巷" % lane
            if alley:
                s += "%d弄" % alley
            s += "%d號" % num
            if sub:
                s += "之%d" % sub
            self.grid.setdefault((int(lat / CELL), int(lon / CELL)), []).append((lat, lon, s, dist))
            n += 1
        con.close()
        print("  門牌格網：%d 筆 / %d 格" % (n, len(self.grid)))

    def nearest(self, lat, lon, limit_m=150.0):
        """回傳 (地址, 行政區, 距離公尺)；範圍內沒有門牌就回 (None, None, None)。"""
        if not self.grid:
            return None, None, None
        gy, gx = int(lat / CELL), int(lon / CELL)
        best, bd = None, limit_m ** 2
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for ay, ax, s, dist in self.grid.get((gy + dy, gx + dx), ()):
                    d = ((ay - lat) * 111000.0) ** 2 + ((ax - lon) * 100500.0) ** 2
                    if d < bd:
                        bd, best = d, (s, dist)
        if not best:
            return None, None, None
        return best[0], best[1], math.sqrt(bd)


def addr_from_tags(t):
    if not t.get("addr:street") and not t.get("addr:housenumber"):
        return ""
    parts = ["臺北市", t.get("addr:district", ""), t.get("addr:street", "")]
    if t.get("addr:lane"):
        parts.append(t["addr:lane"] + "巷")
    if t.get("addr:alley"):
        parts.append(t["addr:alley"] + "弄")
    if t.get("addr:housenumber"):
        parts.append(t["addr:housenumber"] + "號")
    return "".join(p for p in parts if p)


NAME_KEYS = ["name", "name:zh", "name:zh-Hant", "alt_name", "official_name",
             "short_name", "old_name", "loc_name", "name:zh_pinyin"]


def names_of(tags):
    out = []
    for k in NAME_KEYS:
        v = tags.get(k)
        if not v:
            continue
        for piece in re.split(r"[;；]", v):
            piece = piece.strip()
            if piece and piece not in out:
                out.append(piece)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()

    elements = []
    for tag, filters in KEY_GROUPS:
        doc = overpass(build_query(filters), tag, args.refresh)
        elements.extend(doc.get("elements", []))
        time.sleep(3)
    print("OSM 原始元素 %d 筆" % len(elements))

    rev = Reverse()
    best = {}
    outside = 0
    for e in elements:
        t = e.get("tags") or {}
        if junk(t):
            continue
        lat = e.get("lat") or (e.get("center") or {}).get("lat")
        lon = e.get("lon") or (e.get("center") or {}).get("lon")
        if lat is None or lon is None:
            continue
        w = weight_of(t)
        if w <= 0:
            continue
        # 用門牌格網把 bbox 裡的新北市地點濾掉，順便拿到地址與行政區
        near_addr, district, _ = rev.nearest(lat, lon, 250.0)
        if rev.grid and not district:
            outside += 1
            continue
        # relation/way 通常比散落的 node 完整，略加權
        w += {"relation": 6, "way": 4, "node": 0}.get(e["type"], 0)
        addr = addr_from_tags(t) or near_addr or ""
        kind = (t.get("tourism") or t.get("amenity") or t.get("shop") or t.get("leisure")
                or t.get("historic") or t.get("railway") or t.get("office")
                or t.get("building") or "")
        for nm in names_of(t):
            if len(nm) < 2 or re.match(r"^[\d\s\-]+$", nm):
                continue
            key = nm.replace("臺", "台")
            cur = best.get(key)
            if cur and cur["w"] >= w:
                continue
            best[key] = {"name": nm, "lat": round(lat, 6), "lon": round(lon, 6),
                         "w": w, "addr": addr, "district": district or "", "kind": kind}
    print("濾掉市外 %d 筆；去重後地標 %d 筆" % (outside, len(best)))
    blog.info("OSM 原始 %d 筆 -> 濾掉市外 %d 筆 -> 去重後 %d 筆",
              len(elements), outside, len(best))

    # 手寫別名表優先（tools/landmarks.json），它指向地址，建檔時解析成座標
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from geocode import Geocoder
    gc = Geocoder()
    curated = json.load(io.open(CURATED, encoding="utf-8"))
    nc = 0
    for alias, addr in curated.items():
        if alias.startswith("_"):
            continue
        g = gc.geocode(addr)
        if "error" in g:
            blog.warning("手寫別名定位失敗：%s -> %s（%s）", alias, addr, g.get("error"))
            continue
        best[alias.replace("臺", "台")] = {
            "name": alias, "lat": g["lat"], "lon": g["lon"], "w": 999,
            "addr": g["matched"], "district": "", "kind": "curated"}
        nc += 1
    print("併入手寫別名 %d 筆" % nc)

    rows = [{"k": k, "n": v["name"], "a": v["addr"], "y": v["lat"], "x": v["lon"],
             "w": v["w"], "t": v["kind"]} for k, v in best.items()]
    rows.sort(key=lambda r: (-r["w"], r["k"]))
    io.open(OUT, "w", encoding="utf-8").write(json.dumps(
        {"count": len(rows), "source": "OpenStreetMap (ODbL) + 手寫別名 + 臺北市門牌",
         "landmarks": rows}, ensure_ascii=False, separators=(",", ":")))
    print("寫出 %s（%d 筆，%.2f MB）"
          % (OUT, len(rows), os.path.getsize(OUT) / 1e6))


if __name__ == "__main__":
    main()
