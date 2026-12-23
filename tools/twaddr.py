# -*- coding: utf-8 -*-
"""全台地址的文字正規化。web/index.html 裡有一份對應的 JavaScript，兩邊規則要一致。"""
import re

_TRANS = {0xFF10 + i: str(i) for i in range(10)}
_TRANS.update({ord("臺"): "台", ord("巿"): "市", ord("－"): "-", ord("—"): "-", ord("　"): None,
               ord(" "): None})
_CN = {c: i for i, c in enumerate("零一二三四五六七八九")}


def norm_text(s):
    return (s or "").translate(_TRANS).strip()


def cn2int(s):
    if s.isdigit():
        return int(s)
    if "十" in s:
        a, _, b = s.partition("十")
        return (_CN[a] if a else 1) * 10 + (_CN[b] if b else 0)
    return _CN[s]


def norm_seg(s):
    """「中山路二段」與「中山路2段」統一成阿拉伯數字。"""
    return re.sub(r"([一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九])段",
                  lambda m: "%d段" % cn2int(m.group(1)), s)
