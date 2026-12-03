# -*- coding: utf-8 -*-
"""台北市離線地址定位（門牌級），搭配 data/geocode.sqlite。"""
import os, sqlite3, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from addrlib import parse_address

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "geocode.sqlite")

# 精度等級：越小越準
LEVELS = {
    "door": (1, "門牌精確命中"),
    "door_sub": (2, "同門牌（忽略「之」號）"),
    "door_near": (3, "同路段/巷弄最接近的門牌"),
    "lane": (4, "巷中心點"),
    "road": (5, "路段中心點"),
    "district": (6, "行政區中心點"),
}


class Geocoder(object):
    def __init__(self, db=DB):
        if not os.path.exists(db):
            raise SystemExit("找不到 %s，請先執行 tools/build_geocoder.py" % db)
        self.con = sqlite3.connect(db)
        self.con.row_factory = sqlite3.Row

    def _q(self, sql, args=()):
        return self.con.execute(sql, args).fetchall()

    def _roads(self, road, dist):
        """回傳實際存在的路名候選（處理使用者沒寫「段」的情況）。"""
        if not road:
            return []
        cand = [r["road"] for r in self._q(
            "SELECT DISTINCT road FROM roads WHERE road=?" +
            (" AND dist=?" if dist else ""), (road,) + ((dist,) if dist else ()))]
        if cand:
            return cand
        like = road + "%段"
        cand = [r["road"] for r in self._q(
            "SELECT DISTINCT road FROM roads WHERE road LIKE ?" +
            (" AND dist=?" if dist else ""), (like,) + ((dist,) if dist else ()))]
        if cand:
            return cand
        # 最後嘗試：去掉段再前綴比對（例：使用者寫錯段號）
        base = road.split("段")[0].rstrip("0123456789")
        if base and base != road:
            return [r["road"] for r in self._q(
                "SELECT DISTINCT road FROM roads WHERE road LIKE ?", (base + "%",))]
        return []

    def geocode(self, text):
        """回傳 dict(lat, lon, level, level_desc, matched, parsed) 或 None。"""
        p = parse_address(text)
        if p.get("outside"):
            return {"error": "本系統只涵蓋臺北市，輸入看起來在%s" % p["outside"], "parsed": p}
        dist, roads = p["district"], self._roads(p["road"], p["district"])
        if not roads and dist:                       # 只給行政區：回行政區中心點
            r = self._q("SELECT dist, '' AS road, AVG(lat) AS lat, AVG(lon) AS lon, "
                        "SUM(n) AS n FROM roads WHERE dist=?", (dist,))
            if r and r[0]["lat"]:
                row = r[0]
                return {"lat": row["lat"], "lon": row["lon"], "level": "district",
                        "level_desc": LEVELS["district"][1], "rank": LEVELS["district"][0],
                        "matched": "臺北市" + dist + "（全區中心）", "parsed": p}
        if not roads:
            return {"error": "查不到路名：%s" % (p["road"] or text), "parsed": p}
        ph = "(" + ",".join("?" * len(roads)) + ")"
        dcl = " AND dist=?" if dist else ""
        dargs = (dist,) if dist else ()
        lane, alley, num, sub = p["lane"] or 0, p["alley"] or 0, p["num"], p["sub"]

        def done(row, level, road_used=None):
            return {
                "lat": row["lat"], "lon": row["lon"], "level": level,
                "level_desc": LEVELS[level][1], "rank": LEVELS[level][0],
                "matched": self._label(row, road_used), "parsed": p,
            }

        if num is not None:
            r = self._q("SELECT * FROM addr WHERE road IN %s%s AND lane=? AND alley=? "
                        "AND num=? AND sub=? LIMIT 1" % (ph, dcl),
                        tuple(roads) + dargs + (lane, alley, num, sub))
            if r:
                return done(r[0], "door")
            if sub:
                r = self._q("SELECT * FROM addr WHERE road IN %s%s AND lane=? AND alley=? "
                            "AND num=? ORDER BY sub LIMIT 1" % (ph, dcl),
                            tuple(roads) + dargs + (lane, alley, num))
                if r:
                    return done(r[0], "door_sub")
            r = self._q("SELECT * FROM addr WHERE road IN %s%s AND lane=? AND alley=? "
                        "ORDER BY ABS(num-?) LIMIT 1" % (ph, dcl),
                        tuple(roads) + dargs + (lane, alley, num))
            if r:
                return done(r[0], "door_near")
            if alley:      # 弄可能沒收錄，退到巷
                r = self._q("SELECT * FROM addr WHERE road IN %s%s AND lane=? "
                            "ORDER BY ABS(num-?) LIMIT 1" % (ph, dcl),
                            tuple(roads) + dargs + (lane, num))
                if r:
                    return done(r[0], "door_near")
            if lane:       # 巷可能沒收錄，退到路段門牌
                r = self._q("SELECT * FROM addr WHERE road IN %s%s AND lane=0 "
                            "ORDER BY ABS(num-?) LIMIT 1" % (ph, dcl),
                            tuple(roads) + dargs + (num,))
                if r:
                    return done(r[0], "door_near")
        if lane:
            r = self._q("SELECT * FROM lanes WHERE road IN %s%s AND lane=? "
                        "ORDER BY n DESC LIMIT 1" % (ph, dcl),
                        tuple(roads) + dargs + (lane,))
            if r:
                return done(r[0], "lane")
        r = self._q("SELECT * FROM roads WHERE road IN %s%s ORDER BY n DESC LIMIT 1" % (ph, dcl),
                    tuple(roads) + dargs)
        if r:
            return done(r[0], "road")
        return {"error": "無法定位：%s" % text, "parsed": p}

    @staticmethod
    def _label(row, road_used=None):
        k = row.keys()
        s = "臺北市" + row["dist"] + row["road"]
        if "lane" in k and row["lane"]:
            s += "%d巷" % row["lane"]
        if "alley" in k and row["alley"]:
            s += "%d弄" % row["alley"]
        if "num" in k and row["num"]:
            s += "%d號" % row["num"]
            if row["sub"]:
                s += "之%d" % row["sub"]
        return s
