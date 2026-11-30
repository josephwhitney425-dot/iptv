# IPTV 订阅源（自动刷新）

给 myTV / TiviMate / TVBox 等播放器用的中文直播源清单，每天自动聚合、探测、发布。

**订阅地址**

```
https://cdn.jsdelivr.net/gh/josephwhitney425-dot/iptv@main/deploy/cn-core.m3u
```

备用（jsDelivr 抽风时用）：

```
https://raw.githubusercontent.com/josephwhitney425-dot/iptv/main/deploy/cn-core.m3u
```

## 这份清单有什么

约 380 条线路，覆盖 7 个分组：

| 分组 | 条数 |
|------|------|
| 地方频道 | ~200 |
| 电影频道 | ~69 |
| 央视频道 | ~50 |
| 卫视频道 | ~36 |
| 儿童频道 | ~14 |
| 纪录频道 | ~8 |
| 音乐频道 | ~4 |

**每一条都实测过能出流**才写进这份文件。这不是把上游清单直接搬运 —— 搬运的结果通常是 50% 左右的死链。

## 怎么做到的

```
deploy/seed/*.m3u     手工整理的基线清单（人工挑选过的精品）
        ↓
iptv-org/iptv         活跃上游，每天更新，补本地没有的品类
        ↓
aggregate.py          合并去重 + 频道名归一 + 分组归一
        ↓
refresh_sources.py    逐条探测，只留真正能出流的
        ↓
deploy/cn-core.m3u    发布
```

两个关键处理：

**频道名归一** —— `CCTV1` / `CCTV-1` / `CCTV-1 (720p)` / `央视一套` 认成同一个台，多条线路合并成一个条目，播放器里不会出现四行重复的央视一套。

**探测过滤** —— 每条线路实际拉一次流，拿到 TS 包 / m3u8 头 / 视频 Content-Type 才算活。实测可用率约 97%。

## 自动更新

`.github/workflows/refresh.yml` 每天跑两次（北京时间 06:00 和 18:00），重新聚合探测后把新清单 commit 回 `deploy/`。

想手动触发：仓库页面 → Actions → 刷新订阅源 → Run workflow。

产物不合格时会拒绝发布（频道数 < 80 直接失败），宁可留旧的也不推空文件上去。

## 本地跑

```bash
python refresh_sources.py                # 聚合 + 探测 + 发布
python refresh_sources.py --no-remote    # 不联网取上游，只用 seed
python aggregate.py --stats              # 只看统计，不写文件
```

无第三方依赖，Python 3.8+ 即可。

## 说明

本仓库只收录公开可访问的直播流地址，不托管任何视频内容。清单数据来自 iptv-org 等公开项目和本地人工整理。若版权方认为某条链接不妥，提 issue 即可移除。