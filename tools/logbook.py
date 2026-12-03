# -*- coding: utf-8 -*-
"""統一的日誌出口。

三份檔案，各有各的用途：

  logs/app.log        一般執行與錯誤（輪替，單檔 2MB、留 5 份）
                      網路失敗、資料檔缺漏、例外堆疊都在這。

  logs/queries.jsonl  每次查詢一行 JSON——這份才是改進系統的燃料。
                      記下：輸入、走哪條定位路徑、精度、命中什麼、最近場站多遠、
                      耗時，以及自動標記的「可疑旗標」。

  logs/build.log      建資料時的統計與資料品質警告（來源筆數、配對距離異常、
                      別名定位失敗…）。

可疑旗標（flags）是後續分析的分群依據：
  fail           查不到，完全沒結果
  low_precision  只定位到路段或行政區中心，不是門牌
  fuzzy          地標靠模糊比對（子序列）命中，有誤判風險
  far            最近的場站超過 800 公尺，可能是涵蓋空白區
  no_lots        定位成功但篩選條件把場站全濾掉了
  marked_wrong   使用者自己標記這筆結果不對
"""
from __future__ import print_function
import datetime
import io
import json
import logging
import logging.handlers
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGDIR = os.path.join(ROOT, "logs")
APP_LOG = os.path.join(LOGDIR, "app.log")
QUERY_LOG = os.path.join(LOGDIR, "queries.jsonl")
BUILD_LOG = os.path.join(LOGDIR, "build.log")

FAR_METERS = 800            # 超過這距離就標記為涵蓋空白
LOW_PRECISION = ("road", "district")
_loggers = {}


def _ensure_dir():
    if not os.path.isdir(LOGDIR):
        os.makedirs(LOGDIR)


def get_logger(name="app", to_build_log=False, console_level=logging.WARNING):
    """取得已設定好的 logger。檔案記 INFO 以上，主控台只顯示警告以上。"""
    key = (name, to_build_log)
    if key in _loggers:
        return _loggers[key]
    _ensure_dir()
    lg = logging.getLogger(name)
    lg.setLevel(logging.INFO)
    lg.propagate = False
    if not lg.handlers:
        path = BUILD_LOG if to_build_log else APP_LOG
        fh = logging.handlers.RotatingFileHandler(
            path, maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-7s %(name)s | %(message)s",
            "%Y-%m-%d %H:%M:%S"))
        lg.addHandler(fh)
        ch = logging.StreamHandler(sys.stderr)
        ch.setLevel(console_level)
        ch.setFormatter(logging.Formatter("（%(levelname)s）%(message)s"))
        lg.addHandler(ch)
    _loggers[key] = lg
    return lg


def now_iso():
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def flags_for(rec):
    """依查詢結果自動標記可疑之處，之後 log_report.py 就靠這些分群。"""
    out = []
    if not rec.get("ok"):
        out.append("fail")
        return out
    if rec.get("level") in LOW_PRECISION:
        out.append("low_precision")
    if rec.get("mode") == "landmark" and (rec.get("tier") or 0) >= 3:
        out.append("fuzzy")
    top = rec.get("top")
    if not rec.get("n_results"):
        out.append("no_lots")
    elif top and top.get("m", 0) > FAR_METERS:
        out.append("far")
    if rec.get("marked_wrong"):
        out.append("marked_wrong")
    return out


def log_query(rec, path=QUERY_LOG):
    """寫一行查詢紀錄。寫檔失敗不能影響查詢本身，所以整段包起來。"""
    try:
        _ensure_dir()
        rec = dict(rec)
        rec.setdefault("ts", now_iso())
        rec["flags"] = flags_for(rec)
        with io.open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec["flags"]
    except Exception as exc:
        try:
            get_logger().warning("查詢紀錄寫入失敗：%s", exc)
        except Exception:
            pass
        return []


def read_queries(path=QUERY_LOG):
    """讀回查詢紀錄；壞掉的行跳過不讓整份報表掛掉。"""
    out, bad = [], 0
    if not os.path.exists(path):
        return out, bad
    for line in io.open(path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            bad += 1
    return out, bad
