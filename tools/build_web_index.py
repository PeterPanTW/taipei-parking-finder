# -*- coding: utf-8 -*-
"""把場站主檔與門牌定位庫壓成網頁版可直接載入的 JSON。

輸出（預設到 web/）：
  web/lots.json       232 個場站（精簡欄位）
  web/geo.json        門牌定位索引：路段中心點 + 巷中心點 + 門牌（差分編碼的整數）

座標一律以 1e-5 度（約 1.1 公尺）為單位的整數儲存，並在群組內做差分，
檔案因此比原始 sqlite 小一個量級，仍保有門牌級精度。
"""
from __future__ import print_function
import io
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import logbook  # noqa: E402

blog = logbook.get_logger("build.web", to_build_log=True)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "geocode.sqlite")
LOTS = os.path.join(ROOT, "data", "parking_lots.json")
OUTDIR = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "web")
SCALE = 100000.0


def q(v):
    return int(round(v * SCALE))


def build_lots():
    src = json.load(io.open(LOTS, encoding="utf-8"))
    out = []
    for l in src["lots"]:
        out.append({
            "b": 0 if l["brand"] == "嘟嘟房" else 1,
            "n": l["name"],
            "d": l["district"],
            "a": l["address"],
            "y": l["lat"], "x": l["lon"],
            "c": l.get("car_space") or 0,
            "h": l.get("hours") or "",
            "f": l.get("fee_hourly") or "",
            "t": {True: 1, False: 0}.get(l.get("hourly"), -1),      # 可臨停
            "s": {True: 1, False: 0}.get(l.get("suv_ok"), -1),      # 可停休旅車
            "e": 1 if l.get("ev_charger") else 0,
            "m": l.get("max_height"),
            "src": "+".join(l.get("sources") or []),
        })
    return {"brands": ["嘟嘟房", "台灣聯通"],
            "city_data_updated": src.get("city_data_updated", ""),
            "count": len(out), "lots": out}


def build_places():
    """地標索引（網頁版）：鍵、顯示名、地址、座標（整數化）、權重。"""
    path = os.path.join(ROOT, "data", "landmarks.json")
    if not os.path.exists(path):
        print("（沒有 data/landmarks.json，網頁版地標索引略過）")
        return {"scale": int(SCALE), "rows": []}
    src = json.load(io.open(path, encoding="utf-8"))
    rows = []
    for r in src["landmarks"]:
        name, addr = r["n"], r["a"] or ""
        # 顯示名跟鍵一樣時不重複存；地址開頭的「臺北市」也省掉
        rows.append([r["k"], "" if name.replace("臺", "台") == r["k"] else name,
                     addr[3:] if addr.startswith("臺北市") else addr,
                     q(r["y"]), q(r["x"]), r["w"]])
    return {"scale": int(SCALE), "rows": rows}


def build_geo():
    con = sqlite3.connect(DB)
    dists, roads = {}, {}

    def di(d):
        return dists.setdefault(d, len(dists))

    def ri(r):
        return roads.setdefault(r, len(roads))

    road_pts = [[di(d), ri(r), q(la), q(lo)]
                for d, r, la, lo in con.execute("SELECT dist, road, lat, lon FROM roads")]
    lane_pts = [[di(d), ri(r), ln, q(la), q(lo)]
                for d, r, ln, la, lo in
                con.execute("SELECT dist, road, lane, lat, lon FROM lanes")]

    groups, cur, key = [], None, None
    rows = con.execute("SELECT dist, road, lane, num, AVG(lat), AVG(lon) FROM addr "
                       "GROUP BY dist, road, lane, num ORDER BY dist, road, lane, num")
    for d, r, lane, num, la, lo in rows:
        k = (d, r, lane)
        if k != key:
            cur = [di(d), ri(r), lane, [], [], []]
            groups.append(cur)
            key, last = k, None
        cur[3].append(num)
        cur[4].append(q(la))
        cur[5].append(q(lo))
    con.close()

    # 群組內差分：第一筆存絕對值，之後存與前一筆的差
    for g in groups:
        for col in (3, 4, 5):
            vals = g[col]
            g[col] = [vals[0]] + [vals[i] - vals[i - 1] for i in range(1, len(vals))]

    dl = [None] * len(dists)
    for k, v in dists.items():
        dl[v] = k
    rl = [None] * len(roads)
    for k, v in roads.items():
        rl[v] = k
    return {"scale": int(SCALE), "districts": dl, "roads": rl,
            "road_pts": road_pts, "lane_pts": lane_pts, "groups": groups}


def main():
    if not os.path.isdir(OUTDIR):
        os.makedirs(OUTDIR)
    for name, var, data in (("lots", "LOTS", build_lots()),
                            ("places", "PLACES", build_places()),
                            ("geo", "GEO", build_geo())):
        blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        # .js 用 UTF-8 BOM 寫出：外部 script 沒有 HTTP charset 時，BOM 能確保
        # 瀏覽器以 UTF-8 解析，不會把中文讀成亂碼。
        for path, text, enc in (
                (os.path.join(OUTDIR, name + ".json"), blob, "utf-8"),
                (os.path.join(OUTDIR, name + ".js"), "window.%s=%s;\n" % (var, blob),
                 "utf-8-sig")):
            io.open(path, "w", encoding=enc).write(text)
            print("%-12s %7.2f MB" % (os.path.basename(path), os.path.getsize(path) / 1e6))
            blog.info("網頁版 %s：%.2f MB", os.path.basename(path), os.path.getsize(path) / 1e6)


if __name__ == "__main__":
    main()
