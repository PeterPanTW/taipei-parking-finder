# -*- coding: utf-8 -*-
"""建全台門牌定位索引（網頁與 CLI 共用）。

來源：https://github.com/monkey1wizard/taiwan-address-data （彙整各縣市政府開放的門牌座標）
輸出：
  web/geo/index.js   縣市、鄉鎮市區、每條路在哪些鄉鎮（開頁時載入）
  web/geo/NNN.js     門牌分片，每片是同一縣市的數個鄉鎮（查到才載入）

用法：python tools/build_geo_tw.py [addr.tar.gz]     不給路徑就自動下載（約 110MB）
"""
from __future__ import print_function
import csv
import io
import json
import os
import re
import shutil
import sys
import tarfile
import urllib.request
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import logbook  # noqa: E402
from twaddr import norm_text, norm_seg  # noqa: E402

blog = logbook.get_logger("build.geo_tw", to_build_log=True)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "web", "geo")
CACHE = os.path.join(ROOT, "data", "cache", "addr_tw.tar.gz")
URL = "https://codeload.github.com/monkey1wizard/taiwan-address-data/tar.gz/HEAD"
SCALE = 100000
SHARD_BYTES = 450000

COUNTIES = [("63", "台北市"), ("65", "新北市"), ("68", "桃園市"), ("66", "台中市"),
            ("67", "台南市"), ("64", "高雄市"), ("10017", "基隆市"), ("10018", "新竹市"),
            ("10004", "新竹縣"), ("10005", "苗栗縣"), ("10007", "彰化縣"), ("10008", "南投縣"),
            ("10009", "雲林縣"), ("10020", "嘉義市"), ("10010", "嘉義縣"), ("10013", "屏東縣"),
            ("10002", "宜蘭縣"), ("10015", "花蓮縣"), ("10014", "台東縣"), ("10016", "澎湖縣"),
            ("09020", "金門縣"), ("09007", "連江縣")]
# 門牌檔沿用 2014 年行政區名，這幾個後來改制
RENAMED = {"員林鎮": "員林市", "頭份鎮": "頭份市"}

NUM_RE = re.compile(r"^(\d+)(?:之(\d+))?")
LANE_RE = re.compile(r"^(.*?)(\d+)巷$")
TOWN_RE = re.compile(r"^(.{1,3}?(?:[鎮市]區|[鄉鎮市區]))")   # 前鎮區、新市區不能切成前鎮、新市


def parse_num(s):
    m = NUM_RE.match(s)
    if not m:
        return None, 0
    sub = m.group(2)
    if not sub:
        tail = re.match(r"^\d+號之(\d+)", s)
        sub = tail.group(1) if tail else 0
    return int(m.group(1)), int(sub)


def fallback_road(r, county_name, town):
    """路、巷欄都空白的列：用完整地址裡「鄰」之後的地名，再沒有就用村里名（馬祖）。"""
    rest = norm_text(r["FULL_ADDR"])[len(county_name[r["COUNTY"]]) + len(town):]
    m = re.match(r"^(.+?[村里])?(?:\d+鄰)?(\D*)", rest)
    return norm_seg(m.group(2) or m.group(1) or "")


def read(path):
    """回傳 {鄉鎮代碼: {(路名, 巷, 弄, 號): (之號, y, x)}} 與鄉鎮名。"""
    county_name = dict(COUNTIES)
    data, town_name, n = defaultdict(dict), {}, 0
    tar = tarfile.open(path, "r|gz")
    for m in tar:
        p = m.name.split("/", 1)[-1]
        if not (p.startswith("roads/") and p.endswith(".csv")):
            continue
        text = tar.extractfile(m).read().decode("utf-8-sig")
        for r in csv.DictReader(io.StringIO(text, newline="")):
            n += 1
            town = r["TOWN"]
            if town not in town_name:
                rest = norm_text(r["FULL_ADDR"])[len(county_name[r["COUNTY"]]):]
                nm = TOWN_RE.match(rest).group(1)
                town_name[town] = (r["COUNTY"], RENAMED.get(nm, nm))
            num, sub = parse_num(norm_text(r["NUMBER"]))
            if num is None:
                continue
            road = norm_seg(norm_text(r["ROAD"]) + norm_text(r["SECTION"]))
            lane_txt, lane = norm_text(r["LANE"]), 0
            if lane_txt:
                lm = LANE_RE.match(lane_txt)
                if lm:
                    road, lane = road + lm.group(1), int(lm.group(2))
                else:
                    road += lane_txt
            am = re.match(r"^(\d+)", norm_text(r["ALLEY"]))
            if not road:
                road = fallback_road(r, county_name, town_name[town][1])
            if not road:
                continue
            key = (road, lane, int(am.group(1)) if am else 0, num)
            old = data[town].get(key)
            if old is None or sub < old[0]:
                data[town][key] = (sub, round(float(r["Y"]) * SCALE), round(float(r["X"]) * SCALE))
    return data, town_name, n


def pack(doors):
    """一個鄉鎮 -> [路名清單, 群組]。群組 = [路, 巷, 弄, '號,y,x,號,y,x…'(差分)]。"""
    groups = defaultdict(list)
    for (road, lane, alley, num), (_, y, x) in doors.items():
        groups[(road, lane, alley)].append((num, y, x))
    roads = sorted({k[0] for k in groups})
    ri = {r: i for i, r in enumerate(roads)}
    out = []
    for (road, lane, alley) in sorted(groups):
        flat, prev = [], (0, 0, 0)
        for d in sorted(groups[(road, lane, alley)]):
            flat += [d[0] - prev[0], d[1] - prev[1], d[2] - prev[2]]
            prev = d
        out.append([ri[road], lane, alley, ",".join(map(str, flat))])
    return roads, out


def js(path, call, obj):
    with io.open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write("%s(%s);" % (call, json.dumps(obj, ensure_ascii=False, separators=(",", ":"))))
    return os.path.getsize(path)


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else CACHE
    if not os.path.exists(src):
        os.makedirs(os.path.dirname(src), exist_ok=True)
        print("下載全台門牌 ...")
        urllib.request.urlretrieve(URL, src)
    data, town_name, n = read(src)
    doors = sum(len(v) for v in data.values())
    print("讀 %d 列 -> %d 個門牌點，%d 個鄉鎮市區" % (n, doors, len(data)))

    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    towns, roads_in, shard, total = [], defaultdict(list), -1, 0
    for ci, (code, _) in enumerate(COUNTIES):
        buf, size = {}, 0

        def flush():
            nonlocal buf, size, shard, total
            if buf:
                total += js(os.path.join(OUT, "%03d.js" % shard), "GEOADD", buf)
            buf, size = {}, 0

        for t in sorted(t for t in data if town_name[t][0] == code):
            roads, groups = pack(data[t])
            piece = len(json.dumps(groups, separators=(",", ":")))
            if not buf or size + piece > SHARD_BYTES:
                flush()
                shard += 1
            ti = len(towns)
            ys = [v[1] for v in data[t].values()]
            xs = [v[2] for v in data[t].values()]
            towns.append([ci, town_name[t][1], shard, sorted(ys)[len(ys) // 2],
                          sorted(xs)[len(xs) // 2]])
            for r in roads:
                roads_in[r].append(ti)
            buf[ti] = {"r": roads, "g": groups}
            size += piece
        flush()

    names = sorted(roads_in)
    # 鄉鎮序號以 36 進位、逗號分隔，比 JSON 陣列小
    b36 = lambda v: "0123456789abcdefghijklmnopqrstuvwxyz"[v] if v < 36 else b36(v // 36) + b36(v % 36)
    idx = {"scale": SCALE, "counties": [c[1] for c in COUNTIES], "towns": towns, "doors": doors,
           "shards": shard + 1, "roads": "|".join(names),
           "in": "|".join(",".join(b36(t) for t in roads_in[r]) for r in names)}
    isz = js(os.path.join(OUT, "index.js"), "GEOINDEX", idx)
    msg = "門牌點 %d、路名 %d、分片 %d 個共 %.1f MB、索引 %.2f MB" % (
        doors, len(names), shard + 1, total / 1e6, isz / 1e6)
    print(msg)
    blog.info(msg)


if __name__ == "__main__":
    main()
