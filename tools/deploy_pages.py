# -*- coding: utf-8 -*-
"""把網頁版同步到 GitHub repo 並推上去（GitHub Pages 會自動重新部署）。

    python tools/deploy_pages.py                    # 同步 + commit + push
    python tools/deploy_pages.py --rebuild          # 先重建 web/*.js 再同步
    python tools/deploy_pages.py --no-push          # 只同步與 commit，不推
    python tools/deploy_pages.py -m "更新場站資料"   # 自訂 commit 訊息

Git 倉庫刻意放在雲端硬碟「外面」（預設 C:/Users/A/gh/taipei-parking-finder），
因為 Google Drive 的同步程式會干擾 .git，容易把倉庫弄壞。
可用 --repo 或環境變數 PARKING_PAGES_REPO 指定別的位置。
"""
from __future__ import print_function
import argparse
import io
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import logbook  # noqa: E402

blog = logbook.get_logger("deploy", to_build_log=True)

DEFAULT_REPO = os.environ.get(
    "PARKING_PAGES_REPO",
    os.path.join(os.path.expanduser("~"), "gh", "taipei-parking-finder"))

# 網站本體：放在 repo 根目錄，GitHub Pages 才找得到 index.html
SITE = ["index.html", "lots.js", "places.js", "places2.js"]      # 另外整個 geo/ 資料夾
# 原始碼與資料：公開出去方便維護，但不含日誌與可重建的大檔
COPY = [
    ("find_parking.py", "find_parking.py"),
    ("requirements.txt", "requirements.txt"),
    ("README.md", "README.md"),
    ("tools/twaddr.py", "tools/twaddr.py"),
    ("tools/geocode.py", "tools/geocode.py"),
    ("tools/places.py", "tools/places.py"),
    ("tools/logbook.py", "tools/logbook.py"),
    ("tools/log_report.py", "tools/log_report.py"),
    ("tools/build_parking.py", "tools/build_parking.py"),
    ("tools/build_geo_tw.py", "tools/build_geo_tw.py"),
    ("tools/build_landmarks.py", "tools/build_landmarks.py"),
    ("tools/build_web_index.py", "tools/build_web_index.py"),
    ("tools/deploy_pages.py", "tools/deploy_pages.py"),
    ("tools/landmarks.json", "tools/landmarks.json"),
    ("tools/lot_fixes.json", "tools/lot_fixes.json"),
    ("data/parking_lots.json", "data/parking_lots.json"),
    ("data/parking_lots.csv", "data/parking_lots.csv"),
]

GITIGNORE = """# 查詢紀錄只留在本機，不要公開
logs/
# 可重建的大檔
data/cache/
data/landmarks.json
web/
*.json.bak
# 金鑰絕對不要進版控
google_api_key.txt
.env
__pycache__/
*.pyc
.DS_Store
"""

ATTRIBUTION = """# 資料來源與授權

**程式碼**以 MIT 授權釋出（見 LICENSE）。**資料**各有授權：

## 地標（places.js、places2.js）

衍生自 OpenStreetMap。© OpenStreetMap 貢獻者（https://www.openstreetmap.org/copyright），
依 Open Database License (ODbL) 1.0 授權（https://opendatacommons.org/licenses/odbl/）。
再散布時必須維持 ODbL 授權並保留本出處聲明。

## 門牌（geo/）

各縣市政府開放的門牌位置資料，依政府資料開放授權條款第 1 版（https://data.gov.tw/license）使用，
經 taiwan-address-data（https://github.com/monkey1wizard/taiwan-address-data）彙整。

## 停車場場站（data/parking_lots.json、lots.js）

- 嘟嘟房、台灣聯通官方網站公開的場站資訊。
- 臺北市停車管理工程處開放資料，依政府資料開放授權條款第 1 版使用。

本專案為民間自製的查詢工具，與嘟嘟房、台灣聯通及各級政府均無隸屬或合作關係。
場站資訊與費率以現場公告為準，使用本工具所生之任何損失，作者不負責任。
"""

MIT = """MIT License

Copyright (c) 2026 PeterPanTW

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""


def run(args, cwd, check=True):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if p.stdout.strip():
        print(p.stdout.strip())
    if check and p.returncode != 0:
        print(p.stderr.strip(), file=sys.stderr)
        raise SystemExit("指令失敗：%s" % " ".join(args))
    return p


def put(src, dst):
    if not os.path.exists(src):
        print("  ! 來源不存在，跳過：%s" % src)
        return 0
    d = os.path.dirname(dst)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    shutil.copy2(src, dst)
    return os.path.getsize(dst)


def main():
    ap = argparse.ArgumentParser(description="同步網頁版到 GitHub Pages 倉庫")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="本機 git 倉庫路徑")
    ap.add_argument("--rebuild", action="store_true", help="先跑 build_web_index.py")
    ap.add_argument("--no-push", action="store_true", help="不要 push")
    ap.add_argument("-m", "--message", default="更新場站與地標資料", help="commit 訊息")
    a = ap.parse_args()

    if a.rebuild:
        print("重建網頁版資料 ...")
        run([sys.executable, "-X", "utf8", os.path.join("tools", "build_web_index.py")], ROOT)

    if not os.path.isdir(a.repo):
        os.makedirs(a.repo)
    print("同步到 %s" % a.repo)

    total = 0
    for name in SITE:
        total += put(os.path.join(ROOT, "web", name), os.path.join(a.repo, name))
    geo = os.path.join(a.repo, "geo")
    if os.path.isdir(geo):
        shutil.rmtree(geo)
    shutil.copytree(os.path.join(ROOT, "web", "geo"), geo, ignore=shutil.ignore_patterns("desktop.ini"))
    total += sum(os.path.getsize(os.path.join(geo, f)) for f in os.listdir(geo))
    for old in ("geo.js", "tools/addrlib.py", "tools/build_geocoder.py", "data/landmarks.json"):
        if os.path.exists(os.path.join(a.repo, old)):
            os.remove(os.path.join(a.repo, old))
    for src, dst in COPY:
        total += put(os.path.join(ROOT, src), os.path.join(a.repo, dst))
    io.open(os.path.join(a.repo, ".gitignore"), "w", encoding="utf-8").write(GITIGNORE)
    io.open(os.path.join(a.repo, "ATTRIBUTION.md"), "w", encoding="utf-8").write(ATTRIBUTION)
    io.open(os.path.join(a.repo, "LICENSE"), "w", encoding="utf-8").write(MIT)
    # 讓 GitHub Pages 原封不動輸出，不要套 Jekyll（底線開頭的檔名會被吃掉）
    io.open(os.path.join(a.repo, ".nojekyll"), "w", encoding="utf-8").write("")
    print("  共 %.2f MB" % (total / 1e6))

    if not os.path.isdir(os.path.join(a.repo, ".git")):
        print("倉庫還沒初始化，先 git init（之後用 gh repo create 建遠端）")
        run(["git", "init", "-b", "main"], a.repo)

    run(["git", "add", "-A"], a.repo)
    st = run(["git", "status", "--porcelain"], a.repo)
    if not st.stdout.strip():
        print("沒有變更，不用 commit。")
        return
    run(["git", "commit", "-m", a.message], a.repo)
    blog.info("deploy：已 commit「%s」", a.message)
    if a.no_push:
        print("（--no-push，停在這裡）")
        return
    p = run(["git", "push"], a.repo, check=False)
    if p.returncode != 0:
        print(p.stderr.strip(), file=sys.stderr)
        print("push 失敗。第一次請先建遠端：")
        print('  cd "%s"' % a.repo)
        print("  gh repo create taipei-parking-finder --public --source=. --push")
        raise SystemExit(1)
    print("已推送，GitHub Pages 約 1 分鐘後更新。")
    blog.info("deploy：已 push")


if __name__ == "__main__":
    main()
