# -*- coding: utf-8 -*-
"""地標名稱 -> 座標。

三層：
  1. data/landmarks.json  —— OSM 台北市地標索引（免金鑰、離線、含手寫別名）
  2. 模糊比對            —— 中文縮寫靠「子序列」命中（圓山飯店 -> 圓山大飯店）
  3. Google Places       —— 只有在設了金鑰、而且前兩層都沒中時才會用到
"""
from __future__ import print_function
import io
import json
import os
import re
import sys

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


class Places(object):
    def __init__(self, path=INDEX):
        self.rows = []
        self.exact = {}
        if os.path.exists(path):
            doc = json.load(io.open(path, encoding="utf-8"))
            self.rows = doc.get("landmarks", [])
            for r in self.rows:
                r["_n"] = norm(r["k"])
                self.exact.setdefault(r["_n"], r)

    # ---------- 本機索引 ----------
    def search(self, text, limit=5):
        """回傳候選清單，已排序，最前面的最可能。"""
        q = norm(text)
        if len(q) < 2:
            return []
        hit = self.exact.get(q)
        if hit:
            return [self._out(hit, 0)] + [c for c in self._fuzzy(q, limit)
                                          if c["key"] != hit["k"]][:limit - 1]
        return self._fuzzy(q, limit)

    def _fuzzy(self, q, limit):
        cands = []
        for r in self.rows:
            n = r["_n"]
            if q == n:
                tier = 0
            elif n.startswith(q):
                tier = 1
            elif q in n:
                tier = 2
            elif len(q) >= 2 and len(n) <= len(q) * 2 + 6 and is_subseq(q, n):
                # 縮寫通常從頭開始縮（圓山飯店 <- 圓山大飯店），首字相同的排前面
                tier = 3 if n[:1] == q[:1] else 4
            else:
                continue
            # 同一層內：權重高的優先，名字越接近查詢長度越優先
            cands.append((tier, -r["w"], len(n) - len(q), r))
        cands.sort(key=lambda c: c[:3])
        return [self._out(c[3], c[0]) for c in cands[:limit]]

    @staticmethod
    def _out(r, tier):
        return {"key": r["k"], "name": r["n"], "address": r["a"],
                "lat": r["y"], "lon": r["x"], "kind": r["t"],
                "tier": tier, "source": "curated" if r["t"] == "curated" else "osm"}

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
                "radius": 18000.0}},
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

    def resolve(self, text, use_google=True):
        """單一入口：回傳 (最佳結果, 其他候選)。都沒有就 (None, [])。"""
        hits = self.search(text)
        if hits:
            return hits[0], hits[1:]
        if use_google:
            g = self.google(text)
            if g:
                return g, []
        return None, []
