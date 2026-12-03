# -*- coding: utf-8 -*-
"""台北市地址正規化與解析（供建檔與查詢共用）。"""
import re

FULLWIDTH = {chr(0xFF10 + i): str(i) for i in range(10)}
CN_DIGIT = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
            "七": 7, "八": 8, "九": 9, "十": 10}
NUM2CN = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七", 8: "八", 9: "九"}

DISTRICTS = ["松山區", "信義區", "大安區", "中山區", "中正區", "大同區",
             "萬華區", "文山區", "南港區", "內湖區", "士林區", "北投區"]
DIST_CODE = {d: "63000%03d" % ((i + 1) * 10) for i, d in enumerate(DISTRICTS)}
CODE_DIST = {v: k for k, v in DIST_CODE.items()}


def half(s):
    """全形數字轉半形，並統一常見異體字。"""
    s = "".join(FULLWIDTH.get(c, c) for c in s or "")
    return s.replace("臺", "台").replace("—", "-").replace("－", "-").strip()


def cn2int(s):
    """中文數字轉整數（只需處理 1~99，給「段」用）。"""
    s = s.strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s in CN_DIGIT:
        return CN_DIGIT[s]
    if s.startswith("十"):
        return 10 + CN_DIGIT.get(s[1:], 0) if len(s) > 1 else 10
    if "十" in s:
        a, _, b = s.partition("十")
        return CN_DIGIT.get(a, 0) * 10 + (CN_DIGIT.get(b, 0) if b else 0)
    return None


def norm_road(road):
    """路名正規化：段一律用阿拉伯數字（南京東路五段 / 南京東路5段 -> 南京東路5段）。"""
    r = half(road)
    r = re.sub(r"\s+", "", r)

    def _seg(m):
        v = cn2int(m.group(1))
        return ("%d段" % v) if v else m.group(0)

    r = re.sub(r"([一二三四五六七八九十0-9]{1,3})段", _seg, r)
    return r


NUM_RE = re.compile(r"^(\d+)(?:\s*[-之]\s*(\d+))?")


def parse_number(s):
    """解析「號」欄位：'91號二樓' -> (91, 0)；'91號之2' -> (91, 2)。回傳 (號, 之)。"""
    s = half(s)
    s = s.split("號")[0] if "號" in s else s
    m = NUM_RE.match(s)
    if not m:
        return None, 0
    return int(m.group(1)), int(m.group(2) or 0)


DIST_RE = re.compile(r"([一-鿿]{1,3}區)")
LANE_RE = re.compile(r"(\d+)巷")
ALLEY_RE = re.compile(r"(\d+)弄")
HAO_RE = re.compile(r"(\d+)(?:[-之](\d+))?號")


def parse_address(text):
    """把使用者輸入的地址拆成 {district, road, lane, alley, num, sub}。

    由右往左逐段剝離，避免單一正規式在欄位全為選用時整體空匹配。
    路名中的「段」一律正規化成阿拉伯數字。
    """
    t = half(text)
    t = re.sub(r"\s+", "", t)
    t = re.sub(r"^(台灣|中華民國)", "", t)
    t = re.sub(r"^\d{3,6}", "", t)           # 郵遞區號
    outside = ""
    m = re.match(r"^(新北市|基隆市|桃園市|新竹市|新竹縣|台中市|高雄市|台南市|宜蘭縣|"
                 r"花蓮縣|台東縣|苗栗縣|彰化縣|南投縣|雲林縣|嘉義市|嘉義縣|屏東縣|"
                 r"澎湖縣|金門縣|連江縣|台北縣)", t)
    if m:
        outside = m.group(1)
        t = t[m.end():]
    t = re.sub(r"^台北市|^台北", "", t)
    for cn, ar in (("一段", "1段"), ("二段", "2段"), ("三段", "3段"), ("四段", "4段"),
                   ("五段", "5段"), ("六段", "6段"), ("七段", "7段"), ("八段", "8段"),
                   ("九段", "9段"), ("十段", "10段")):
        t = t.replace(cn, ar)

    dist = ""
    m = DIST_RE.search(t[:8])
    if m and m.group(1).replace("台", "臺") in DISTRICTS:
        dist = m.group(1).replace("台", "臺")
        t = t[m.end():]

    num = sub = None
    m = HAO_RE.search(t)
    if m:
        num, sub = int(m.group(1)), int(m.group(2) or 0)
        if not sub:                                   # 「7號之2」寫法（之在號之後）
            m2 = re.match(r"[之\-](\d+)", t[m.end():])
            if m2:
                sub = int(m2.group(1))
    lane = alley = None
    m = LANE_RE.search(t)
    if m:
        lane = int(m.group(1))
    m = ALLEY_RE.search(t)
    if m:
        alley = int(m.group(1))

    cut = len(t)
    for rx in (LANE_RE, ALLEY_RE, HAO_RE):
        m = rx.search(t)
        if m:
            cut = min(cut, m.start())
    road = t[:cut]
    road = re.sub(r"[,，、\s]+$", "", road)
    road = re.sub(r"^[一-鿿]{2,4}里", "", road)   # 村里名
    road = re.sub(r"^\d+鄰", "", road)
    return {
        "raw": text,
        "outside": outside,
        "district": dist,
        "road": norm_road(road),
        "lane": lane,
        "alley": alley,
        "num": num,
        "sub": sub or 0,
    }
