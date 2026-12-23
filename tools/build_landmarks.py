# -*- coding: utf-8 -*-
"""建全台地標索引：打名字就能定位，不必背地址。

來源：OpenStreetMap 台灣區全檔（Geofabrik，約 340MB，ODbL 授權）
地址：用全台門牌索引反查最近的門牌
輸出：data/landmarks.json   （要先跑過 build_geo_tw.py）

用法：python tools/build_landmarks.py [taiwan-latest.osm.pbf]    不給路徑就自動下載
"""
import io
import json
import os
import re
import sys
import urllib.request

import osmium

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import logbook  # noqa: E402
from geocode import Geocoder, NearestDoor  # noqa: E402

blog = logbook.get_logger("build.landmarks", to_build_log=True)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "cache", "taiwan-latest.osm.pbf")
URL = "https://download.geofabrik.de/asia/taiwan-latest.osm.pbf"
OUT = os.path.join(ROOT, "data", "landmarks.json")
CURATED = os.path.join(ROOT, "tools", "landmarks.json")
KEYS = ["tourism", "historic", "leisure", "office", "healthcare", "aeroway", "man_made",
        "craft", "club", "amenity", "shop", "building", "railway", "public_transport",
        "place", "natural"]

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
    (("place", "city"), 90), (("place", "town"), 82), (("place", "suburb"), 78),
    (("place", "island"), 80), (("place", "village"), 62), (("place", None), 52),
    (("natural", "beach"), 78), (("natural", "peak"), 72), (("natural", "water"), 72),
    (("natural", "hot_spring"), 78), (("natural", None), 45),
    (("club", None), 40), (("railway", None), 50), (("public_transport", None), 50),
]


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


NAME_KEYS = ["name", "name:zh", "name:zh-Hant", "alt_name", "official_name",
             "short_name", "old_name", "loc_name"]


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


def station_aliases(tags):
    """OSM 的車站只寫「花蓮」「士林」，補上一般人會打的寫法。"""
    if tags.get("railway") != "station" or not tags.get("name"):
        return []
    stem = re.sub(r"(火車站|車站|站)$", "", tags["name"].strip())
    kind = tags.get("station") or ""
    owner = " ".join(tags.get(k, "") for k in ("operator", "network", "name:en", "official_name"))
    if "高鐵" in owner or "高速鐵路" in owner or "High Speed" in owner or "THSR" in owner:
        return ["高鐵%s站" % stem.replace("高鐵", "")]
    if kind in ("subway", "light_rail", "monorail") or tags.get("subway") == "yes":
        return ["捷運%s站" % stem, "%s捷運站" % stem, "%s站" % stem]
    return ["%s火車站" % stem, "%s車站" % stem, "%s站" % stem]


def elements(path):
    """逐一吐出 (類型, lat, lon, 標籤)。面狀地物取外框中心。"""
    for o in osmium.FileProcessor(path).with_areas().with_filter(osmium.filter.KeyFilter("name")):
        tags = dict((t.k, t.v) for t in o.tags)
        if not any(k in tags for k in KEYS) or junk(tags):
            continue
        if o.is_node():
            yield "node", o.location.lat, o.location.lon, tags
        elif o.is_area():
            pts = [(n.lat, n.lon) for ring in o.outer_rings() for n in ring if n.location.valid()]
            if pts:
                ys, xs = [p[0] for p in pts], [p[1] for p in pts]
                yield ("way" if o.from_way() else "relation",
                       (min(ys) + max(ys)) / 2, (min(xs) + max(xs)) / 2, tags)


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else CACHE
    if not os.path.exists(src):
        os.makedirs(os.path.dirname(src), exist_ok=True)
        print("下載 OSM 台灣檔 ...")
        urllib.request.urlretrieve(URL, src)

    raw = []
    for kind, lat, lon, tags in elements(src):
        w = weight_of(tags)
        if w > 0:
            raw.append((w + {"relation": 6, "way": 4}.get(kind, 0), lat, lon, tags))
    raw.sort(key=lambda r: -r[0])
    print("OSM 地標 %d 筆，反查地址 ..." % len(raw))

    # 同名地標全台各地都有（中山國小…），所以每個縣市各留最重要的一個
    door, best = NearestDoor(), {}
    for w, lat, lon, tags in raw:
        names = [n for n in names_of(tags) + station_aliases(tags)
                 if len(n) >= 2 and not re.match(r"^[\d\s\-]+$", n)]
        if not names:
            continue
        county, town, addr = door.at(lat, lon)
        kind = next((tags[k] for k in KEYS if k in tags), "")
        for nm in names:
            best.setdefault((nm.replace("臺", "台"), county),
                            {"n": nm, "a": addr, "y": round(lat, 5), "x": round(lon, 5),
                             "w": w, "t": kind, "c": county, "d": town})
    print("去重後 %d 筆" % len(best))

    gc, nc = Geocoder(), 0
    for alias, addr in json.load(io.open(CURATED, encoding="utf-8")).items():
        if alias.startswith("_"):
            continue
        g = gc.geocode(addr if re.match(r"^.{2}[縣市]", addr) else "台北市" + addr)
        if "error" in g:
            blog.warning("手寫別名定位失敗：%s -> %s（%s）", alias, addr, g["error"])
            continue
        county, town, _ = door.at(g["lat"], g["lon"])
        best[(alias.replace("臺", "台"), county)] = {
            "n": alias, "a": g["matched"], "y": round(g["lat"], 5), "x": round(g["lon"], 5),
            "w": 999, "t": "curated", "c": county, "d": town}
        nc += 1

    rows = [dict(v, k=k[0]) for k, v in best.items()]
    rows.sort(key=lambda r: (-r["w"], r["k"]))
    with io.open(OUT, "w", encoding="utf-8") as f:
        json.dump({"count": len(rows), "source": "OpenStreetMap (ODbL) + 手寫別名",
                   "landmarks": rows}, f, ensure_ascii=False, separators=(",", ":"))
    msg = "地標 %d 筆（含手寫別名 %d），%.1f MB" % (len(rows), nc, os.path.getsize(OUT) / 1e6)
    print(msg)
    blog.info(msg)


if __name__ == "__main__":
    main()
