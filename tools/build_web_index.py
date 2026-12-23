# -*- coding: utf-8 -*-
"""把場站主檔與地標索引轉成網頁載入的 .js。門牌分片由 build_geo_tw.py 直接產生。

  web/lots.js      全台場站（開頁載入）
  web/places.js    主要地標（開頁載入）
  web/places2.js   其餘地標（主要地標查不到完全同名時才載入）

檔案都帶 UTF-8 BOM：伺服器沒送 charset 時，瀏覽器才不會把中文讀成亂碼。
"""
import io
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import logbook  # noqa: E402
from geocode import load_js  # noqa: E402

blog = logbook.get_logger("build.web", to_build_log=True)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
MAIN_WEIGHT = 80


def write(name, prefix, obj, suffix):
    path = os.path.join(WEB, name)
    with io.open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(prefix + json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + suffix)
    msg = "網頁版 %s：%.2f MB" % (name, os.path.getsize(path) / 1e6)
    print(msg)
    blog.info(msg)


def lots(idx):
    src = json.load(io.open(os.path.join(ROOT, "data", "parking_lots.json"), encoding="utf-8"))
    tri = {True: 1, False: 0}
    out = [{"b": 0 if l["brand"] == "嘟嘟房" else 1, "n": l["name"],
            "ct": idx["counties"].index(l["county"]), "d": l["district"], "a": l["address"],
            "y": l["lat"], "x": l["lon"], "c": l.get("car_space") or 0,
            "h": l.get("hours") or "", "f": l.get("fee_hourly") or "",
            "t": tri.get(l.get("hourly"), -1),        # 可臨停
            "s": tri.get(l.get("suv_ok"), -1),        # 可停休旅車
            "e": 1 if l.get("ev_charger") else 0, "m": l.get("max_height")}
           for l in src["lots"]]
    return {"brands": ["嘟嘟房", "台灣聯通"], "counties": idx["counties"], "count": len(out),
            "updated": src.get("fetched", ""), "city_data_updated": src.get("city_data_updated", ""),
            "lots": out}


def places(idx, rows):
    town = {(idx["counties"][t[0]], t[1]): i for i, t in enumerate(idx["towns"])}
    clean = lambda s: s.replace("|", "｜")
    s = idx["scale"]
    return {"n": "|".join(clean(r["n"]) for r in rows),
            "a": "|".join(clean(r["a"][len(r["c"]) + len(r["d"]):]) for r in rows),
            "t": [town[(r["c"], r["d"])] for r in rows],
            "y": [round(r["y"] * s) for r in rows], "x": [round(r["x"] * s) for r in rows],
            "w": [r["w"] for r in rows]}


def main():
    idx = load_js("index.js")
    write("lots.js", "window.LOTS=", lots(idx), ";")
    rows = json.load(io.open(os.path.join(ROOT, "data", "landmarks.json"), encoding="utf-8"))["landmarks"]
    write("places.js", "PLACEADD(", places(idx, [r for r in rows if r["w"] >= MAIN_WEIGHT]), ");")
    write("places2.js", "PLACEADD(", places(idx, [r for r in rows if r["w"] < MAIN_WEIGHT]), ");")

    page = os.path.join(WEB, "index.html")
    html = io.open(page, encoding="utf-8").read()
    html, n = re.subn(r'var VER="[^"]*"', 'var VER="%s"' % time.strftime("%Y%m%d%H%M"), html)
    assert n == 1
    with io.open(page, "w", encoding="utf-8", newline="") as f:
        f.write(html)


if __name__ == "__main__":
    main()
