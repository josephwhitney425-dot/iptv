#!/usr/bin/env python3
"""
订阅源聚合器 —— 把多个上游清单合成一份可直接给 myTV 用的 m3u。

要解决的问题
------------
之前 playlists/ 里的清单是手工整理出来的静态文件：有人手动抓一次、
手动挑一遍，然后它就一直是那个日期。上游频道换域名、加频道、删频道，
这里完全感知不到。

但"换成一个现成的公开源"也不对。实测过两条路：

  1. Guovin/iptv-api 的 gd 分支
     清单质量很高（1619 台，央视+各省台齐全，带 EPG/台标），
     但那是 2026-08-27 的产物，Actions 已经停了三个月。
     文件头的"更新时间"写着 8-27 —— 拿它当日常源，看的是三个月前的死链。

  2. iptv-org/iptv
     确实每天在更新（实测最新提交就在几小时前），
     但它的中国区只有 158 台，且以海外华人频道为主，
     央视、卫视、地方台基本没有 —— 因为它只收录"公开且合法"的流。

所以正确做法既不是"手工维护"，也不是"直接用别人的"，
而是：**以本地的实测清单为骨，用活跃上游做增量补充，最后统一去重归一**。

本脚本做的事
------------
  1. 读多个上游（本地文件 + 远程 URL）
  2. 频道名归一（"CCTV1"/"CCTV-1"/"央视一套" 认成同一个台）
  3. 同一频道保留多个线路，但按优先级排序，不重复刷屏
  4. 分组名归一（"央视频道"/"央视"/"📺央视频道" → "央视频道"）
  5. 成人/敏感分组默认剔除，不污染家庭清单
  6. 输出：合并后的 m3u + 一份统计报告

用法
----
    python aggregate.py                    # 用默认配置聚合
    python aggregate.py --out merged.m3u   # 指定输出
    python aggregate.py --stats            # 只打印统计，不写文件
"""
import argparse
import os
import re
import sys
import time
from collections import OrderedDict

WS = os.path.dirname(os.path.abspath(__file__))

# 本地运行：清单在 playlists/ 下
# CI 运行（GitHub Actions）：清单在 deploy/seed/ 下 —— 那边只放要发布的
# 基线清单，不能把整个 playlists/（含成人分组、历史垃圾）搬进仓库。
_SEED = os.path.join(WS, "deploy", "seed")
PLAYLISTS = _SEED if os.path.isdir(_SEED) else os.path.join(WS, "playlists")
OUT_DIR = os.path.join(WS, "deploy") if os.path.isdir(os.path.dirname(_SEED)) and os.path.isdir(_SEED) else PLAYLISTS

for _d in (PLAYLISTS, OUT_DIR):
    if not os.path.isdir(_d):
        os.makedirs(_d, exist_ok=True)

# ---------------------------------------------------------------- 上游配置
#
# 每个上游给一个权重：本地实测过的清单权重最高（真在电视上验过），
# 远程活跃源次之。权重只影响"同频道多线路时的排序"，不决定去留，
# 所以某个上游挂了不会让结果整体坍塌。
#
# 注意 kind 字段：local 读本地文件，remote 走 HTTP。
UPSTREAMS = [
    # 本地实测清单：125 台是逐条探测过真实可播的，可信度最高
    {"name": "实测可播",     "kind": "local",  "file": "live-verified.m3u", "weight": 100},
    # 本地全量精选：431 台，含央视/卫视/地方/电影，覆盖面广
    {"name": "全量精选",     "kind": "local",  "file": "tv-clean.m3u",      "weight": 90},
    # 家庭频道：239 台，按家庭成员偏好整理过
    {"name": "家庭频道",     "kind": "local",  "file": "family.m3u",        "weight": 80},
    # 私有频道：39 台，自留
    {"name": "私有频道",     "kind": "local",  "file": "private.m3u",       "weight": 70},
    # 活跃远程源：补海外/记录片/新闻等本地清单没有的品类。
    # 这个源每天在更，作为增量最合适。
    {"name": "iptv-org全球", "kind": "remote",
     "url": "https://iptv-org.github.io/iptv/index.m3u", "weight": 30},
]

# 分组名归一：把各种写法收拢到统一的中文分组
GROUP_ALIAS = {
    "央视频道": "央视频道", "央视": "央视频道", "📺央视频道": "央视频道",
    "cctv": "央视频道", "CCTV": "央视频道",
    "卫视频道": "卫视频道", "卫视": "卫视频道", "🛰️卫视频道": "卫视频道",
    "地方频道": "地方频道", "地方": "地方频道", "☘️地方频道": "地方频道",
    "电影频道": "电影频道", "电影": "电影频道", "🎬电影频道": "电影频道",
    "电视剧": "电视剧",
    "儿童频道": "儿童频道", "少儿": "儿童频道", "🧒儿童频道": "儿童频道",
    "纪录频道": "纪录频道", "纪录": "纪录频道", "📽️纪录频道": "纪录频道",
    "音乐频道": "音乐频道", "音乐": "音乐频道",
    "新闻": "新闻频道", "News": "新闻频道", "news": "新闻频道",
    "体育": "体育频道", "Sports": "体育频道",

    # iptv-org 用的是英文分组名，量还很大（General 2730、Entertainment 854…）。
    # 不归一的话中文台会被这些英文桶稀释掉，用户翻清单时先看到一堆外语台。
    "General": "综合", "general": "综合",
    "Entertainment": "娱乐", "entertainment": "娱乐",
    "Religious": "宗教", "religious": "宗教",
    "Music": "音乐", "music": "音乐",
    "Movies": "电影", "movies": "电影",
    "Series": "剧集", "series": "剧集",
    "Kids": "儿童", "kids": "儿童",
    "Documentary": "纪录", "documentary": "纪录",
    "Education": "教育", "education": "教育",
    "Legislative": "政务", "legislative": "政务",
    "Sports": "体育", "sports": "体育",
    "News": "新闻", "news": "新闻",
    "Shop": "购物", "shop": "购物",
    "Weather": "气象", "weather": "气象",
    "Comedy": "喜剧", "comedy": "喜剧",
    "Family": "家庭", "family": "家庭",
    "Culture": "文化", "culture": "文化",
    "Auto": "汽车", "auto": "汽车",
    "Travel": "旅游", "travel": "旅游",
    "Food": "美食", "food": "美食",
    "Business": "财经", "business": "财经",
    "Undefined": "未分类", "undefined": "未分类",
}

# 默认剔除的分组：成人内容不该出现在家庭电视的默认清单里。
# 想保留就传 --keep-adult。
EXCLUDE_GROUPS = {"成人频道", "成人", "Adult", "XXX", "Porn"}

# 频道名归一的替换表：把常见别名映射到规范名
NAME_CANON = [
    # CCTV 系列：CCTV1 / CCTV-1 / CCTV 1 全部收成 CCTV-1
    (re.compile(r"^CCTV[\s\-_]*(\d+)(\s*[高清HD]*)?$", re.I), lambda m: "CCTV-" + m.group(1)),
    (re.compile(r"^CCTV[\s\-_]*(\d+)[\s\-_]*[（(]?(\d)?[)）]?$", re.I), lambda m: "CCTV-" + m.group(1)),
    # 央视一套/二套 这类中文叫法
    (re.compile(r"^央视(.+?)套$"), lambda m: "央视" + m.group(1) + "套"),
]

# 中文数字 → 阿拉伯，仅用于"央视X套"对齐 CCTV-X
CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
          "九": 9, "十": 10, "十一": 11, "十二": 12, "十三": 13, "十四": 14,
          "十五": 15, "十六": 16, "十七": 17}

# 频道名清洗：去掉清晰度/画质标记，避免"湖南卫视"和"湖南卫视HD"被当成两个台。
#
# 坑：iptv-org 的写法是 "CCTV-1 (720p)"，画质在括号里。
# 早先只写 720P?\b.*$ 时，匹配到 "720P" 就停，留下半个左括号
# "CCTV-1 ("，于是它跟本地的 "CCTV1" 认不成同一个台。
# 这里先把整个括号块作为一个可选单元吃掉。
QUALITY_SUFFIX = re.compile(
    r"[\s\-_]*[\(（]?\s*(高清|超清|蓝光|标清|HD|FHD|UHD|4K|8K|1080[PI]?|720[PI]?|576[PI]?|480[PI]?|SD)"
    r"\s*[\)）]?\s*$", re.I)

# 括号里还可能带语言/地区标记，例如 "CCTV-1 (China)"，一并剥掉
TRAILING_PAREN = re.compile(r"\s*[\(（][^\)）]*[\)）]\s*$")


def canon_name(raw):
    """把频道名归一成可比较的键。用于判断"是不是同一个台"。"""
    n = raw.strip()
    # 反复剥：长名字可能同时带画质和括号标记，例如
    # "CCTV-1 HD (1080p)" → 先剥画质 → "CCTV-1 HD" → 再剥画质 → "CCTV-1"
    for _ in range(3):
        before = n
        n = QUALITY_SUFFIX.sub("", n)
        n = TRAILING_PAREN.sub("", n)
        n = n.strip(" -_·|")
        if n == before:
            break
    # CCTV 系列特殊处理：这是最容易出现多种写法的一族
    m = re.match(r"^CCTV[\s\-_]*(\d+)$", n, re.I)
    if m:
        return "CCTV-" + m.group(1)
    # 央视N套 → CCTV-N，这样两套命名能合到一起
    m = re.match(r"^央视([一二三四五六七八九十]+)套$", n)
    if m and m.group(1) in CN_NUM:
        return "CCTV-" + str(CN_NUM[m.group(1)])
    return n


def canon_group(raw):
    """分组名归一。认不出来的原样保留，不硬塞进"未分类"。"""
    g = (raw or "").strip()
    if g in GROUP_ALIAS:
        return GROUP_ALIAS[g]
    low = g.lower()
    for k, v in GROUP_ALIAS.items():
        if k.lower() == low:
            return v
    # 带 emoji 前缀的（📺央视频道）剥一层再看
    stripped = re.sub(r"^[^\w\u4e00-\u9fa5]+", "", g).strip()
    if stripped in GROUP_ALIAS:
        return GROUP_ALIAS[stripped]
    return g or "未分类"


class Entry:
    """一条频道记录。同一个 (canon_name) 下可以有多条 url。"""
    __slots__ = ("name", "group", "logo", "urls", "weight", "key", "best_weight")

    def __init__(self, name, group, logo, key):
        self.name = name
        self.group = group
        self.logo = logo
        self.key = key
        self.urls = []
        self.weight = -1
        # 显示名要跟着"最可信的那个源"走：本地清单叫 CCTV13，
        # iptv-org 叫 CCTV-13 (1080p)。前者更干净，应该显示前者。
        self.best_weight = -1

    def add(self, url, weight, display_name, display_group, display_logo):
        if url in self.urls:
            return
        self.urls.append(url)
        if weight > self.weight:
            self.weight = weight
        # 用权重最高的那条决定用户看到的名称/分组/台标
        if weight > self.best_weight:
            self.best_weight = weight
            self.name = display_name
            self.group = display_group
            if display_logo:
                self.logo = display_logo


def parse_m3u(text):
    """解析 m3u，产出 (name, group, logo, url)。容忍缺字段。"""
    name = group = logo = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            # 属性在逗号之前，频道名在逗号之后
            head, _, tail = line.rpartition(",")
            name = tail.strip() or None
            m = re.search(r'group-title="([^"]*)"', head)
            group = m.group(1) if m else None
            m = re.search(r'tvg-logo="([^"]*)"', head)
            logo = m.group(1) if m else None
            continue
        if line.startswith("#"):
            continue
        if line.startswith(("http://", "https://", "rtmp://", "rtsp://")):
            if name:
                yield name, group, logo, line
            # 一条 EXTINF 后跟多条 url 也算合法，保留 name 继续吃下一条


def read_local(fn):
    p = os.path.join(PLAYLISTS, fn)
    if not os.path.exists(p):
        print("  跳过（文件不存在）：" + fn)
        return ""
    with open(p, encoding="utf-8", errors="ignore") as f:
        return f.read()


def read_remote(url, timeout=60):
    import urllib.request
    req = urllib.request.Request(url, headers={
        # iptv-org 的 Pages 对 UA 敏感，带上更稳
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36"
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def aggregate(keep_adult=False, include_remote=True):
    """跑一遍聚合。返回 (entries, report)。"""
    book = OrderedDict()   # canon_name -> Entry
    report = []

    for up in UPSTREAMS:
        if up["kind"] == "remote" and not include_remote:
            continue
        t0 = time.time()
        try:
            if up["kind"] == "local":
                text = read_local(up["file"])
            else:
                text = read_remote(up["url"])
        except Exception as e:
            print("  [%s] 拉取失败：%s" % (up["name"], e))
            report.append((up["name"], -1, -1, 0.0, str(e)))
            continue

        if not text:
            report.append((up["name"], 0, 0, 0.0, "空"))
            continue

        raw = 0
        added = 0
        skipped_adult = 0
        for name, group, logo, url in parse_m3u(text):
            raw += 1
            g = canon_group(group)
            if not keep_adult and g in EXCLUDE_GROUPS:
                skipped_adult += 1
                continue
            key = canon_name(name)
            if not key:
                continue

            # 显示名/分组也要归一，否则用户看到的是各源的原始写法：
            #   CCTV13（本地，央视频道）
            #   CCTV-13 (1080p)（iptv-org，综合）
            # 明明同一个台，在清单里却是两行、还分属两个组。
            # 这里让"能识别出规范名"的频道统一使用规范名 + 官方分组。
            disp_name = name.strip()
            disp_group = g
            if key.startswith("CCTV-"):
                disp_name = key
                disp_group = "央视频道"

            e = book.get(key)
            if e is None:
                e = Entry(disp_name, disp_group, logo, key)
                book[key] = e
            e.add(url, up["weight"], disp_name, disp_group, logo)
            added += 1

        dt = time.time() - t0
        note = "剔除成人 %d" % skipped_adult if skipped_adult else ""
        report.append((up["name"], raw, added, dt, note))
        print("  [%-10s] 读入 %5d 条，接受 %5d 条，%.1fs %s"
              % (up["name"], raw, added, dt, note))

    # 排序：分组内按权重（可信度）降序，同权重按名字
    #
    # 分组顺序不能写死：本地清单只有中文分组，而 iptv-org 会带来几十个
    # 外语分组。写死顺序的结果是外语桶排在后面但也占位，用户往下翻
    # 半天全是外文台。改成动态判断：**中文频道占比高的分组排前面**，
    # 这样"央视频道/地方频道"天然靠前，而 General/Religious 沉到后面。
    order = ["央视频道", "卫视频道", "地方频道", "电影频道", "电视剧",
             "儿童频道", "纪录频道", "音乐频道", "新闻频道", "体育频道"]

    def zh_ratio(group, book):
        members = [e for _, e in book.items() if e.group == group]
        if not members:
            return 0.0
        zh = sum(1 for e in members if re.search(r"[\u4e00-\u9fa5]", e.name))
        return zh / float(len(members))

    # 一次性算完每个分组的中文化比例。写在排序函数里会是 O(n²)
    # —— 11855 条逐条重扫，实测要卡好几秒。
    ratio_cache = {}
    gstat = {}
    for _, e in book.items():
        t = gstat.setdefault(e.group, [0, 0])
        t[0] += 1
        if re.search(r"[\u4e00-\u9fa5]", e.name):
            t[1] += 1
    for g, (tot, zh) in gstat.items():
        ratio_cache[g] = zh / float(tot) if tot else 0.0

    def sort_key(item):
        name, e = item
        if e.group in order:
            return (0, order.index(e.group), -e.weight, e.name)
        return (1, -ratio_cache.get(e.group, 0.0), -e.weight, e.name)

    sorted_items = sorted(book.items(), key=sort_key)
    return sorted_items, report


def write_m3u(items, path, max_urls_per_channel=3):
    """写 m3u。每个频道最多保留 N 条线路，避免同一台刷十几行。"""
    lines = ["#EXTM3U"]
    n_ch = 0
    n_url = 0
    for key, e in items:
        if not e.urls:
            continue
        n_ch += 1
        for u in e.urls[:max_urls_per_channel]:
            attr = ['tvg-name="%s"' % e.name]
            if e.logo:
                attr.append('tvg-logo="%s"' % e.logo)
            attr.append('group-title="%s"' % e.group)
            lines.append("#EXTINF:-1 %s,%s" % (" ".join(attr), e.name))
            lines.append(u)
            n_url += 1
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return n_ch, n_url


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(OUT_DIR, "aggregated.m3u"))
    ap.add_argument("--stats", action="store_true", help="只统计不写文件")
    ap.add_argument("--keep-adult", action="store_true", help="保留成人分组")
    ap.add_argument("--no-remote", action="store_true", help="只用本地源，不联网")
    ap.add_argument("--max-urls", type=int, default=3)
    args = ap.parse_args()

    print("聚合并购开始…（清单目录：%s）" % PLAYLISTS)
    items, report = aggregate(keep_adult=args.keep_adult,
                              include_remote=not args.no_remote)

    total_url = sum(len(e.urls) for _, e in items)
    print("\n合并结果：%d 个频道（去重后），%d 条线路" % (len(items), total_url))

    groups = {}
    for _, e in items:
        groups[e.group] = groups.get(e.group, 0) + 1
    print("分组分布：")
    for g, c in sorted(groups.items(), key=lambda x: -x[1])[:14]:
        print("  %-10s %4d" % (g, c))

    if args.stats:
        return

    n_ch, n_url = write_m3u(items, args.out, args.max_urls)
    print("\n已写入：%s（%d 频道 / %d 线路）" % (args.out, n_ch, n_url))


if __name__ == "__main__":
    main()