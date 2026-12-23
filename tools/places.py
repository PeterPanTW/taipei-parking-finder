# -*- coding: utf-8 -*-
"""地標名稱 -> 座標。

三層：
  1. data/landmarks.json  —— OSM 全台地標索引（免金鑰、離線、含手寫別名）
  2. 模糊比對            —— 中文縮寫靠「子序列」命中（圓山飯店 -> 圓山大飯店）
  3. Google Places       —— 只有在設了金鑰、而且前兩層都沒中時才會用到
"""
from __future__ import print_function
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from twaddr import norm_text  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(ROOT, "data", "landmarks.json")
KEYFILE = os.path.join(ROOT, "google_api_key.txt")

FULLWIDTH = dict((chr(0xFF10 + i), str(i)) for i in range(10))
TRIM = re.compile(r"[\s　·・\-—–_()（）【】\[\]「」『』,，.。、/]+")


def norm(s):
    s = "".join(FULLWIDTH.get(c, c) for c in (s or ""))
    s = s.replace("臺", "台")
    s = TRIM.sub("", s)
    return s.lower()


def is_subseq(short, long_):
    """short 的每個字都依序出現在 long_ 裡（中文縮寫最常見的形態）。"""
    i = 0
    for ch in long_:
        if i < len(short) and ch == short[i]:
            i += 1
    return i == len(short)


TAIPEI_BONUS = 15          # 同名地點沒指定縣市時，台北稍微優先


class Places(object):
    def __init__(self, geocoder, path=INDEX):
        self.gc = geocoder
        self.rows = json.load(io.open(path, encoding="utf-8"))["landmarks"]
        for i, r in enumerate(self.rows):
            r["_n"], r["_i"] = norm(r["n"]), i

    # ---------- 本機索引（與 web/index.html 的 matchPlaces / searchPlaces 同一套規則） ----------
    def _match(self, q, counties=None, towns=None):
        if len(q) < 2:
            return []
        out = []
        for r in self.rows:
            n = r["_n"]
            if n == q:
                tier = 0
            elif n.startswith(q):
                tier = 1
            elif q in n:
                tier = 2
            elif len(n) <= len(q) * 2 + 6 and is_subseq(q, n):
                # 縮寫通常從頭開始縮（圓山飯店 <- 圓山大飯店），首字相同的排前面
                tier = 3 if n[0] == q[0] else 4
            else:
                continue
            if counties and r["c"] not in counties:
                continue
            if towns and (r["c"], r["d"]) not in towns:
                continue
            w = r["w"] + (TAIPEI_BONUS if r["c"] == "台北市" else 0)
            out.append(((tier, -w, len(n) - len(q), r["_i"]), r))
        out.sort(key=lambda c: c[0])
        return out

    def search(self, text):
        full = self._match(norm(text))
        if full and full[0][0][0] == 0:
            return full
        # 「台中歌劇院」「高雄市中正公園」：拆出縣市、鄉鎮當篩選條件再找一次
        g = self.gc
        cs, rest, _ = g._county(norm_text(text))
        ts, rest = g._town(rest, cs, False)
        if cs or ts:
            part = self._match(norm(rest), {g.counties[c] for c in cs or ()},
                               {(g.counties[g.towns[t][0]], g.towns[t][1]) for t in ts})
            if part and (not full or part[0][0][0] <= full[0][0][0]):
                return part
        return full

    # ---------- Google 補充層 ----------
    @staticmethod
    def api_key():
        key = os.environ.get("GOOGLE_MAPS_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key and os.path.exists(KEYFILE):
            key = io.open(KEYFILE, encoding="utf-8").read().strip()
        return key or ""

    def google(self, text):
        """用 Google Places Text Search 找；沒金鑰或失敗就回 None。"""
        key = self.api_key()
        if not key:
            return None
        import urllib.request
        body = json.dumps({
            "textQuery": text,
            "languageCode": "zh-TW",
            "regionCode": "TW",
            "maxResultCount": 1,
            "locationBias": {"circle": {
                "center": {"latitude": 25.0478, "longitude": 121.5319},
                "radius": 50000.0}},
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://places.googleapis.com/v1/places:searchText", data=body,
            headers={"Content-Type": "application/json", "X-Goog-Api-Key": key,
                     "X-Goog-FieldMask":
                         "places.displayName,places.formattedAddress,places.location"})
        try:
            doc = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8"))
            p = (doc.get("places") or [None])[0]
            if not p:
                return None
            loc = p["location"]
            return {"key": text, "name": p["displayName"]["text"],
                    "address": p.get("formattedAddress", ""),
                    "lat": loc["latitude"], "lon": loc["longitude"],
                    "kind": "google", "tier": 0, "source": "google"}
        except Exception as exc:
            print("（Google Places 查詢失敗：%s）" % exc, file=sys.stderr)
            return None

    def resolve(self, text):
        """回傳 (最佳結果, 其他候選名稱)。都沒有就 (None, [])。"""
        hits = self.search(text)
        if not hits:
            return None, []
        key, p = hits[0]
        where = lambda r: r["c"] + r["d"]
        seen, others = {(p["_n"], where(p))}, []
        for _, r in hits[1:40]:
            if (r["_n"], where(r)) in seen or len(others) >= 5:
                continue
            seen.add((r["_n"], where(r)))
            far = r["_n"] == p["_n"] or r["c"] != p["c"]
            others.append(r["n"] + ("（%s）" % where(r) if far else ""))
        return {"name": p["n"], "address": p["a"], "lat": p["y"], "lon": p["x"], "tier": key[0],
                "source": "curated" if p["t"] == "curated" else "osm"}, others
