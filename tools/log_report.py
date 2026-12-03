# -*- coding: utf-8 -*-
"""把 logs/queries.jsonl 讀成一份「下一步該改什麼」的清單。

    python tools/log_report.py                 # 全部紀錄
    python tools/log_report.py --days 30       # 只看最近 30 天
    python tools/log_report.py --json          # 機器可讀
    python tools/log_report.py --suggest       # 只印可直接貼進 landmarks.json 的候選

報告分四塊，每塊都對應一個具體的改進動作：

  1. 查不到（fail）              -> 要補地標別名，或路名解析沒處理到的寫法
  2. 模糊命中（fuzzy）＋標錯     -> 比對規則或權重要調，或該加手寫別名壓過去
  3. 定位不準（low_precision）   -> 使用者習慣少打門牌號，或門牌庫缺該路段
  4. 涵蓋空白（far / no_lots）   -> 那個區域兩家都沒場站，或篩選條件太嚴
"""
from __future__ import print_function
import argparse
import collections
import datetime
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import logbook  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CURATED = os.path.join(ROOT, "tools", "landmarks.json")


def within_days(rec, days):
    if not days:
        return True
    try:
        ts = datetime.datetime.fromisoformat(rec["ts"])
    except (KeyError, ValueError):
        return True
    now = datetime.datetime.now().astimezone()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=now.tzinfo)
    return (now - ts).days <= days


def bar(n, total, width=28):
    filled = int(round(width * n / float(total))) if total else 0
    return "█" * filled + "·" * (width - filled)


def section(title, rows, empty="（沒有）"):
    out = ["", title, "─" * 66]
    out.extend(rows if rows else ["  " + empty])
    return out


def analyse(recs):
    total = len(recs)
    ok = [r for r in recs if r.get("ok")]
    flagged = collections.Counter()
    for r in recs:
        for f in r.get("flags", []):
            flagged[f] += 1

    fails = collections.Counter(r["q"] for r in recs if not r.get("ok"))
    fail_reason = collections.Counter(
        (r.get("error") or "")[:40] for r in recs if not r.get("ok"))

    fuzzy = collections.Counter()
    fuzzy_detail = {}
    for r in ok:
        if "fuzzy" in r.get("flags", []):
            fuzzy[r["q"]] += 1
            fuzzy_detail[r["q"]] = r.get("matched", "")

    wrong = collections.Counter()
    wrong_detail = {}
    for r in recs:
        if r.get("marked_wrong"):
            wrong[r["q"]] += 1
            wrong_detail[r["q"]] = (r.get("matched") or r.get("error") or "",
                                    r.get("note") or "")

    low = collections.Counter()
    for r in ok:
        if "low_precision" in r.get("flags", []):
            low[r["q"]] += 1

    far = []
    for r in ok:
        if "far" in r.get("flags", []) and r.get("top"):
            far.append((r["top"]["m"], r["q"], r["top"]["name"]))
    far.sort(reverse=True)

    nolots = collections.Counter(r["q"] for r in ok if "no_lots" in r.get("flags", []))

    modes = collections.Counter(r.get("mode") for r in ok)
    levels = collections.Counter(r.get("level") for r in ok)
    sources = collections.Counter(r.get("source") for r in ok if r.get("source"))
    brands = collections.Counter(r["top"]["brand"] for r in ok if r.get("top"))
    lots = collections.Counter(
        (r["top"]["brand"], r["top"]["name"]) for r in ok if r.get("top"))
    dists = sorted(r["top"]["m"] for r in ok if r.get("top"))
    times = sorted(r.get("ms", 0) for r in recs)

    def pct(vals, p):
        return vals[min(len(vals) - 1, int(len(vals) * p))] if vals else 0

    return {
        "total": total, "ok": len(ok), "fail": total - len(ok),
        "flags": dict(flagged),
        "fails": fails, "fail_reason": fail_reason,
        "fuzzy": fuzzy, "fuzzy_detail": fuzzy_detail,
        "wrong": wrong, "wrong_detail": wrong_detail,
        "low": low, "far": far, "nolots": nolots,
        "modes": dict(modes), "levels": dict(levels), "sources": dict(sources),
        "brands": dict(brands), "lots": lots,
        "dist_p50": pct(dists, 0.5), "dist_p90": pct(dists, 0.9),
        "ms_p50": pct(times, 0.5), "ms_p90": pct(times, 0.9),
    }


def suggestions(a):
    """可以直接動手的候選：查不到 / 模糊命中 / 被標錯 的字串。"""
    try:
        have = set(json.load(io.open(CURATED, encoding="utf-8")))
    except (IOError, ValueError):
        have = set()
    out = []
    for q, n in a["wrong"].most_common():
        out.append((n, q, "被標記為錯誤", a["wrong_detail"].get(q, ("", ""))[0]))
    for q, n in a["fails"].most_common():
        if q not in have:
            out.append((n, q, "查不到", ""))
    for q, n in a["fuzzy"].most_common():
        if q not in have:
            out.append((n, q, "模糊命中待確認", a["fuzzy_detail"].get(q, "")))
    return out


def render(a, days):
    L = []
    scope = "最近 %d 天" % days if days else "全部"
    L.append("台北停車場查詢・日誌分析（%s，共 %d 筆查詢）" % (scope, a["total"]))
    L.append("=" * 66)
    if not a["total"]:
        L.append("還沒有任何查詢紀錄。跑幾次 find_parking.py 之後再回來看。")
        return "\n".join(L)

    okp = 100.0 * a["ok"] / a["total"]
    L.append("  成功 %d（%.0f%%）  失敗 %d" % (a["ok"], okp, a["fail"]))
    L.append("  定位路徑：" + "、".join("%s %d" % (k or "?", v)
                                   for k, v in sorted(a["modes"].items(),
                                                      key=lambda x: -x[1])))
    L.append("  精度分布：" + "、".join("%s %d" % (k or "?", v)
                                   for k, v in sorted(a["levels"].items(),
                                                      key=lambda x: -x[1])))
    if a["sources"]:
        L.append("  地標來源：" + "、".join("%s %d" % (k, v)
                                       for k, v in sorted(a["sources"].items(),
                                                          key=lambda x: -x[1])))
    L.append("  最近場站距離：中位數 %d m，第90百分位 %d m" % (a["dist_p50"], a["dist_p90"]))
    L.append("  查詢耗時：中位數 %d ms，第90百分位 %d ms" % (a["ms_p50"], a["ms_p90"]))
    if a["flags"]:
        L.append("  旗標統計：" + "、".join("%s %d" % (k, v)
                                       for k, v in sorted(a["flags"].items(),
                                                          key=lambda x: -x[1])))

    L += section("① 查不到的輸入　→ 補別名或修路名解析",
                 ["  %3d 次  %s" % (n, q) for q, n in a["fails"].most_common(20)])
    if a["fail_reason"]:
        L.append("  失敗原因分佈：")
        for reason, n in a["fail_reason"].most_common(6):
            L.append("     %3d 次  %s" % (n, reason))

    L += section("② 模糊命中／被標錯　→ 調權重或加手寫別名",
                 ["  %3d 次  %-18s 目前對到：%s" % (n, q, a["fuzzy_detail"].get(q, ""))
                  for q, n in a["fuzzy"].most_common(15)] +
                 ["  ✗ %2d 次  %-18s 當時給的是：%s%s"
                  % (n, q, a["wrong_detail"].get(q, ("", ""))[0],
                     "（備註：%s）" % a["wrong_detail"][q][1]
                     if a["wrong_detail"].get(q, ("", ""))[1] else "")
                  for q, n in a["wrong"].most_common(15)])

    L += section("③ 定位只到路段／行政區　→ 門牌庫或使用習慣",
                 ["  %3d 次  %s" % (n, q) for q, n in a["low"].most_common(15)])

    L += section("④ 涵蓋空白：最近場站 > 800m　→ 這些地區兩家都沒場站",
                 ["  %5d m  %-20s 只找得到 %s" % (m, q, name)
                  for m, q, name in a["far"][:15]] +
                 ["  （篩選後無場站）%3d 次  %s" % (n, q)
                  for q, n in a["nolots"].most_common(10)])

    if a["lots"]:
        top = a["lots"].most_common(10)
        mx = top[0][1]
        L += section("⑤ 最常被選中的場站（看得出你的活動範圍）",
                     ["  %-6s %-22s %s %d" % (b, n[:20], bar(c, mx), c)
                      for (b, n), c in top])

    sug = suggestions(a)
    if sug:
        L += section("⑥ 建議動作：把這些加進 tools/landmarks.json 再重建",
                     ["  %-18s %-14s %s" % (q, why, cur) for _, q, why, cur in sug[:20]])
        L.append("")
        L.append("  範例（填上正確地址後貼進 tools/landmarks.json）：")
        for _, q, _, _ in sug[:5]:
            L.append('    "%s": "〇〇區〇〇路〇段〇號",' % q)
        L.append("  改完跑：python tools/build_landmarks.py")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description="查詢日誌分析")
    ap.add_argument("--days", type=int, default=0, help="只看最近 N 天（0 = 全部）")
    ap.add_argument("--json", action="store_true", help="輸出 JSON")
    ap.add_argument("--suggest", action="store_true", help="只印待處理候選")
    ap.add_argument("--file", default=logbook.QUERY_LOG, help="指定日誌檔")
    args = ap.parse_args()

    recs, bad = logbook.read_queries(args.file)
    if bad:
        print("（有 %d 行壞掉的紀錄已跳過）" % bad, file=sys.stderr)
    recs = [r for r in recs if within_days(r, args.days)]
    a = analyse(recs)

    if args.suggest:
        for n, q, why, cur in suggestions(a):
            print("%3d次 %-18s %-14s %s" % (n, q, why, cur))
        return
    if args.json:
        out = dict(a)
        for k in ("fails", "fail_reason", "fuzzy", "wrong", "low", "nolots", "lots"):
            out[k] = [{"key": list(x) if isinstance(x, tuple) else x, "n": c}
                      for x, c in a[k].most_common()]
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    print(render(a, args.days))


if __name__ == "__main__":
    main()
