# -*- coding: utf-8 -*-
"""建立台北市離線地址定位資料庫（門牌級精度）。

來源：臺北市民政局「臺北市門牌位置數值資料」(data.taipei，每月更新)
      1,159,286 筆門牌（含樓層），座標為 TWD97 TM2 (EPSG:3826)。
輸出：data/geocode.sqlite
      addr   : 門牌級座標（已去除樓層重複）
      lanes  : 路名+巷 的中心點（找不到門牌時的退路）
      roads  : 路名（含段）的中心點（最後退路）
用法：python tools/build_geocoder.py [本機CSV路徑]
      不給路徑則自動下載（約 125MB）。
"""
import csv, io, os, sqlite3, sys, urllib.request
from collections import defaultdict
from pyproj import Transformer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import logbook  # noqa: E402

blog = logbook.get_logger("build.geocoder", to_build_log=True)
from addrlib import norm_road, parse_number, half, CODE_DIST

CSV_URL = ("https://data.taipei/api/dataset/b7c8e724-1e98-45ee-a0bd-f3840623ed97"
           "/resource/ce76ca0c-7f94-4935-ab47-1d2a41ca2abb/download")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "geocode.sqlite")


def rows(path):
    if path and os.path.exists(path):
        fh = io.open(path, encoding="utf-8", newline="")
    else:
        print("downloading door-plate dataset (~125MB) ...")
        req = urllib.request.Request(CSV_URL, headers={"User-Agent": "taipei-parking-finder/1.0"})
        data = urllib.request.urlopen(req, timeout=600).read().decode("utf-8")
        fh = io.StringIO(data)
    rd = csv.reader(fh)
    next(rd, None)
    for r in rd:
        if len(r) >= 11:
            yield r


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else None
    seen = {}
    n = 0
    for r in rows(src):
        dist = CODE_DIST.get(r[1])
        if not dist:
            continue
        road = norm_road(r[4])
        area = half(r[5])
        lane = parse_number(r[6])[0] or 0
        alley = parse_number(r[7])[0] or 0
        num, sub = parse_number(r[8])
        if num is None:
            continue
        key = (dist, road, area, lane, alley, num, sub)
        if key not in seen:
            try:
                seen[key] = (float(r[9]), float(r[10]))
            except ValueError:
                continue
        n += 1
        if n % 200000 == 0:
            print("  read %d rows, %d unique door plates" % (n, len(seen)))
    print("read %d rows -> %d unique door plates" % (n, len(seen)))
    blog.info("門牌檔：讀 %d 列 -> 去重後 %d 筆門牌", n, len(seen))

    keys = list(seen)
    xs = [seen[k][0] for k in keys]
    ys = [seen[k][1] for k in keys]
    tf = Transformer.from_crs("EPSG:3826", "EPSG:4326", always_xy=True)
    lons, lats = tf.transform(xs, ys)

    if os.path.exists(DB):
        os.remove(DB)
    con = sqlite3.connect(DB)
    con.execute("PRAGMA journal_mode=OFF")
    con.execute("""CREATE TABLE addr(dist TEXT, road TEXT, area TEXT, lane INT,
                   alley INT, num INT, sub INT, lat REAL, lon REAL)""")
    con.executemany("INSERT INTO addr VALUES(?,?,?,?,?,?,?,?,?)",
                    ((k[0], k[1], k[2], k[3], k[4], k[5], k[6],
                      round(lats[i], 6), round(lons[i], 6)) for i, k in enumerate(keys)))
    con.execute("CREATE INDEX ix_addr ON addr(road, dist, lane, alley, num)")
    con.execute("CREATE INDEX ix_road ON addr(road)")

    lane_acc, road_acc = defaultdict(list), defaultdict(list)
    for i, k in enumerate(keys):
        pt = (lats[i], lons[i])
        lane_acc[(k[0], k[1], k[3])].append(pt)
        road_acc[(k[0], k[1])].append(pt)

    def centroids(acc):
        for k, pts in acc.items():
            yield k + (round(sum(p[0] for p in pts) / len(pts), 6),
                       round(sum(p[1] for p in pts) / len(pts), 6), len(pts))

    con.execute("CREATE TABLE lanes(dist TEXT, road TEXT, lane INT, lat REAL, lon REAL, n INT)")
    con.executemany("INSERT INTO lanes VALUES(?,?,?,?,?,?)", centroids(lane_acc))
    con.execute("CREATE INDEX ix_lanes ON lanes(road, dist, lane)")
    con.execute("CREATE TABLE roads(dist TEXT, road TEXT, lat REAL, lon REAL, n INT)")
    con.executemany("INSERT INTO roads VALUES(?,?,?,?,?)", centroids(road_acc))
    con.execute("CREATE INDEX ix_roads ON roads(road, dist)")
    con.commit()
    con.execute("VACUUM")
    con.close()
    print("wrote %s  (%.1f MB)  roads=%d lanes=%d" %
          (DB, os.path.getsize(DB) / 1e6, len(road_acc), len(lane_acc)))
    blog.info("定位庫建好：%.1f MB，路段 %d、巷 %d",
              os.path.getsize(DB) / 1e6, len(road_acc), len(lane_acc))


if __name__ == "__main__":
    main()
