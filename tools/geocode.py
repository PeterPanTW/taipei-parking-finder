# -*- coding: utf-8 -*-
"""全台離線地址定位，讀 web/geo/ 的門牌分片（由 build_geo_tw.py 產生）。

與 web/index.html 的 geocode() 是同一套演算法，改一邊就要改另一邊。
"""
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from twaddr import norm_text, norm_seg  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEO = os.path.join(ROOT, "web", "geo")
if not os.path.isdir(GEO):
    GEO = os.path.join(ROOT, "geo")          # GitHub 上的版本，網站檔案直接放在根目錄

LEVELS = {"door": (1, "門牌精確命中"), "near": (3, "同路段最接近的門牌"), "lane": (4, "巷中心點"),
          "road": (5, "路段中心點"), "district": (6, "行政區中心點")}
OLD_COUNTY = {"台北縣": "新北市", "桃園縣": "桃園市", "台中縣": "台中市", "台南縣": "台南市",
              "高雄縣": "高雄市"}
HAO = re.compile(r"(\d+)(?:[-之]\d+)?號")
TAIL_NUM = re.compile(r"(\d+)(?:[-之]\d+)?$")
LANE = re.compile(r"(\d+)巷")
ALLEY = re.compile(r"(\d+)弄")
MAX_ALTS = 5


def load_js(name):
    text = io.open(os.path.join(GEO, name), encoding="utf-8-sig").read()
    return json.loads(text[text.index("(") + 1:text.rindex(")")])


def unpack(packed):
    v = list(map(int, packed.split(",")))
    out, n, y, x = [], 0, 0, 0
    for i in range(0, len(v), 3):
        n, y, x = n + v[i], y + v[i + 1], x + v[i + 2]
        out.append((n, y, x))
    return out


class Geocoder(object):
    def __init__(self):
        idx = load_js("index.js")
        self.scale, self.counties, self.towns = idx["scale"], idx["counties"], idx["towns"]
        self.roads = dict(zip(idx["roads"].split("|"),
                              ([int(t, 36) for t in s.split(",")] for s in idx["in"].split("|"))))
        self.by_base = {}
        for r in self.roads:
            base = re.sub(r"\d+段$", "", r)
            if base != r:
                self.by_base.setdefault(base, []).append(r)
        self._shards = {}

    # ------------------------------------------------ 解析
    def _county(self, t):
        """回傳 (可能的縣市序號集合或 None, 剩下的字串, 是否為省略「縣市」的寫法)。"""
        for old, new in OLD_COUNTY.items():
            if t.startswith(old):
                return {self.counties.index(new)}, t[3:], False
        for i, c in enumerate(self.counties):
            if t.startswith(c):
                return {i}, t[3:], False
        bare = {i for i, c in enumerate(self.counties) if t.startswith(c[:2])}
        return (bare, t[2:], True) if bare else (None, t, False)

    def _town(self, t, counties, loose):
        """回傳 (符合的鄉鎮序號集合, 剩下的字串)。loose 時容許省略「區」等字。"""
        best, hit = 0, set()
        for i, town in enumerate(self.towns):
            if counties is not None and town[0] not in counties:
                continue
            name, n = town[1], 0
            stem = name[:-1]
            if t.startswith(name) or (len(stem) > 1 and t.startswith(stem)
                                      and t[len(stem):len(stem) + 1] in tuple("鄉鎮市區")):
                n = len(name)
            elif loose and len(stem) > 1 and t.startswith(stem):
                n = len(stem)
            if n and n >= best:
                hit = hit | {i} if n == best else {i}
                best = n
        return hit, t[best:]

    def _road_names(self, road):
        """可能的路名：原樣、去掉村里名、補上沒寫的「段」。"""
        cands = [road] + [road[i + 1:] for i, ch in enumerate(road[:5])
                          if i and ch in "村里" and i + 1 < len(road)]
        for r in cands:
            hit = ([r] if r in self.roads else []) + self.by_base.get(r, [])
            if hit:
                return hit
        return []

    def _parses(self, text):
        """依序產生解析方式，前面的比較嚴格。"""
        t = re.sub(r"[,，、\s]", "", norm_seg(norm_text(text)))
        t = re.sub(r"^\d{3,6}(?=\D)", "", t)
        t = re.sub(r"^(台灣省?|中華民國)(?=.)", "", t)
        cs, rest, bare = self._county(t)
        starts = [(None, t)] if bare else []
        starts.append((cs, rest) if cs is not None else (None, t))
        for loose in (False, True):
            for counties, s in starts:
                towns, tail = self._town(s, counties, loose)
                if loose and not towns:
                    continue
                yield counties, towns, tail

    @staticmethod
    def _split(t):
        t = re.sub(r"\d+鄰", "", t)
        lane, alley = LANE.search(t), ALLEY.search(t)
        num = HAO.search(t) or (TAIL_NUM.search(t) if not re.search(r"[巷弄號段]$", t) else None)
        cut = min([m.start() for m in (lane, alley, num) if m] or [len(t)])
        g = lambda m: int(m.group(1)) if m else None
        road = re.sub(r"[臨附建特]$", "", t[:cut])          # 臨87號、建246號
        return road, g(lane) or 0, g(alley) or 0, g(num)

    # ------------------------------------------------ 定位
    def _town_groups(self, ti):
        sh = self.towns[ti][2]
        if sh not in self._shards:
            self._shards[sh] = load_js("%03d.js" % sh)
        d = self._shards[sh][str(ti)]
        if "m" not in d:
            d["m"] = {}
            for g in d["g"]:
                d["m"].setdefault(d["r"][g[0]], []).append(g)
        return d["m"]

    def _match(self, ti, road, lane, alley, num):
        """在一個鄉鎮的一條路上找最好的點。回傳 (排序鍵, 層級, y, x, 巷, 弄, 號) 或 None。"""
        best = None
        for g in self._town_groups(ti).get(road, ()):
            lane_miss = 0 if g[1] == lane else (1 if g[1] == 0 else 2)
            if lane_miss == 2:
                continue
            alley_miss = 0 if g[2] == alley else 1
            pts = unpack(g[3])
            if num is None:
                mid = pts[len(pts) // 2]
                key = (lane_miss, alley_miss, -len(pts))
                level = "lane" if lane and not lane_miss else "road"
                cand = (key, level, mid[1], mid[2], g[1] if lane else 0, g[2] if alley else 0, None)
            else:
                p = min(pts, key=lambda q: abs(q[0] - num))
                gap = abs(p[0] - num)
                exact = not lane_miss and not alley_miss and not gap
                key = (lane_miss, alley_miss, gap)
                cand = (key, "door" if exact else "near", p[1], p[2], g[1], g[2], p[0])
            if best is None or cand[0] < best[0]:
                best = cand
        return best

    def label(self, ti, road="", lane=0, alley=0, num=None):
        c, name = self.towns[ti][0], self.towns[ti][1]
        return "%s%s%s%s%s%s" % (self.counties[c], name, road, "%d巷" % lane if lane else "",
                                 "%d弄" % alley if alley else "", "%d號" % num if num else "")

    def _answer(self, level, y, x, matched, alts=()):
        return {"lat": y / self.scale, "lon": x / self.scale, "level": level,
                "level_desc": LEVELS[level][1], "rank": LEVELS[level][0], "matched": matched,
                "alternatives": list(alts)[:MAX_ALTS]}

    def geocode(self, text):
        area = None
        for counties, towns, tail in self._parses(text):
            if towns and not tail and area is None:
                area = min(towns)
            road, lane, alley, num = self._split(tail)
            names = self._road_names(road) if road else []
            pairs = [(ti, r) for r in names for ti in self.roads[r]
                     if (not towns or ti in towns)
                     and (counties is None or self.towns[ti][0] in counties)]
            if not pairs:
                continue
            # 沒寫縣市又不只一個縣市有這條路：先用排最前面的縣市（台北優先），其餘列為候選
            order = sorted({self.towns[ti][0] for ti, _ in pairs})
            found = []
            for ti, r in pairs:
                if self.towns[ti][0] == order[0]:
                    m = self._match(ti, r, lane, alley, num)
                    if m:
                        found.append((m, ti, r))
            if not found:
                continue
            found.sort(key=lambda f: (f[0][0], f[2] != names[0]))
            m, ti, r = found[0]
            alts = [self.label(t2, r2, m2[4], m2[5], m2[6]) for m2, t2, r2 in found[1:]
                    if m2[0] == m[0] and t2 != ti] if num is not None else []
            typed = text if road == "" else tail
            alts += [self.counties[c] + typed for c in order[1:]] if not towns else []
            return self._answer(m[1], m[2], m[3], self.label(ti, r, m[4], m[5], m[6]), alts)
        if area is not None:
            t = self.towns[area]
            return self._answer("district", t[3], t[4], self.label(area) + "（中心點）")
        return {"error": "查不到這個地址：%s" % text}


class NearestDoor(object):
    """座標 -> 最近的門牌（建地標與場站主檔用；整批載入，約需 1GB 記憶體）。"""
    CELL = 250            # 1e-5 度，約 270 公尺

    def __init__(self):
        import numpy as np
        self.np, self.gc = np, Geocoder()
        ys, xs, meta, ref = [], [], [], []
        for sh in range(load_js("index.js")["shards"]):
            for ti, d in load_js("%03d.js" % sh).items():
                for g in d["g"]:
                    v = np.array(list(map(int, g[3].split(","))), dtype=np.int64).reshape(-1, 3).cumsum(0)
                    ys.append(v[:, 1])
                    xs.append(v[:, 2])
                    ref.append(np.stack([np.full(len(v), len(meta)), v[:, 0]], 1))
                    meta.append((int(ti), d["r"][g[0]], g[1], g[2]))
        y, x, r = np.concatenate(ys), np.concatenate(xs), np.concatenate(ref)
        cell = self._cell(y, x)
        o = np.argsort(cell, kind="stable")
        self.y, self.x, self.ref, self.cell, self.meta = y[o], x[o], r[o], cell[o], meta

    def _cell(self, y, x):
        return (y // self.CELL) * 1000000 + x // self.CELL

    def at(self, lat, lon):
        """回傳 (縣市, 鄉鎮, 地址)。附近 250 公尺沒有門牌時地址只到鄉鎮。"""
        np, s = self.np, self.gc.scale
        y, x = round(lat * s), round(lon * s)
        for radius in (1, 6, 40):            # 先找鄰近格子，山區、海邊才逐步放大
            c = self._cell(y + np.arange(-radius, radius + 1) * self.CELL, x)
            lo, hi = np.searchsorted(self.cell, c - radius), np.searchsorted(self.cell, c + radius + 1)
            idx = np.concatenate([np.arange(a, b) for a, b in zip(lo, hi)])
            if len(idx):
                break
        near = len(idx) > 0
        yy, xx = (self.y[idx], self.x[idx]) if near else (self.y, self.x)
        d2 = (yy - y) ** 2 + ((xx - x) * 0.91) ** 2
        k = int(d2.argmin())
        i = int(idx[k]) if near else k
        ti, road, lane, alley = self.meta[self.ref[i][0]]
        t = self.gc.towns[ti]
        ok = d2[k] < 225 ** 2
        addr = self.gc.label(ti, road, lane, alley, int(self.ref[i][1])) if ok else self.gc.label(ti)
        return self.gc.counties[t[0]], t[1], addr
