"""0-Token 工具层：SQLite 缓存/记忆/历史 + B 站最新全季三路搜片 + 多分P官方字幕抓取 + 博查全网差评。"""
from __future__ import annotations

import asyncio
import json
import math
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta

import httpx
from bilibili_api import comment, search, video
from bilibili_api.comment import CommentResourceType, OrderType

from spoiler_agent.configuration import CONFIG, DATA_DIR, TMP_AUDIO_DIR, bili_cred

DB_PATH = DATA_DIR / 'bili_agent.db'
BILI_HEADERS = {
    'Referer': 'https://www.bilibili.com',
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
}


# ================================================================
# 第 1 段：SQLite 持久化层（原始素材缓存 / 梗概缓存 / 套路历史 / 多轮会话记忆）
# ================================================================
def _connect() -> sqlite3.Connection:
    return sqlite3.connect(DB_PATH, timeout=10)


def init_db() -> None:
    """初始化 4 张业务表：video_cache、summary_cache、watch_history、session_memory。"""
    with closing(_connect()) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS video_cache (
            bvid TEXT PRIMARY KEY, source_type TEXT NOT NULL, meta_json TEXT NOT NULL,
            transcript TEXT NOT NULL, comments_json TEXT NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS summary_cache (
            bvid TEXT PRIMARY KEY, work_name TEXT NOT NULL, data_json TEXT NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS watch_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, work_name TEXT NOT NULL,
            bvid TEXT NOT NULL, tropes_json TEXT NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS session_memory (
            thread_id TEXT PRIMARY KEY, state_json TEXT NOT NULL, updated_at TEXT NOT NULL)""")


def normalize_work_name(name: str) -> str:
    return re.sub(r'\s+', '', re.sub(r'[《》<>「」『』"“”\'‘’]', '', name or '')).strip()


def session_get(thread_id: str) -> dict:
    with closing(_connect()) as conn:
        row = conn.execute('SELECT state_json FROM session_memory WHERE thread_id = ?', (thread_id,)).fetchone()
    return json.loads(row[0]) if row else {}


def session_set(thread_id: str, data: dict) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute('INSERT OR REPLACE INTO session_memory VALUES (?, ?, ?)',
                     (thread_id, json.dumps(data, ensure_ascii=False), datetime.now().isoformat(timespec='seconds')))


def video_cache_get(bvid: str) -> dict | None:
    with closing(_connect()) as conn:
        row = conn.execute('SELECT source_type, meta_json, transcript, comments_json, created_at FROM video_cache WHERE bvid = ?', (bvid,)).fetchone()
    if not row or datetime.now() - datetime.fromisoformat(row[4]) > timedelta(days=CONFIG['CACHE_TTL_DAYS']):
        return None
    return {'bvid': bvid, 'source_type': row[0], 'meta': json.loads(row[1]), 'transcript': row[2], 'comments': json.loads(row[3])}


def video_cache_set(bvid: str, source_type: str, meta: dict, transcript: str, comments: list[dict]) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute('INSERT OR REPLACE INTO video_cache VALUES (?, ?, ?, ?, ?, ?)',
                     (bvid, source_type, json.dumps(meta, ensure_ascii=False), transcript,
                      json.dumps(comments, ensure_ascii=False), datetime.now().isoformat(timespec='seconds')))


def summary_cache_get(key: str) -> dict | None:
    with closing(_connect()) as conn:
        row = conn.execute('SELECT data_json, created_at FROM summary_cache WHERE bvid = ?', (key,)).fetchone()
    if not row or datetime.now() - datetime.fromisoformat(row[1]) > timedelta(days=CONFIG['CACHE_TTL_DAYS']):
        return None
    return json.loads(row[0])


def summary_cache_set(key: str, work_name: str, data: dict) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute('INSERT OR REPLACE INTO summary_cache VALUES (?, ?, ?, ?)',
                     (key, normalize_work_name(work_name), json.dumps(data, ensure_ascii=False),
                      datetime.now().isoformat(timespec='seconds')))


def history_add(user_id: str, work_name: str, bvid: str, tropes: list[str]) -> None:
    wn = normalize_work_name(work_name)
    with closing(_connect()) as conn, conn:
        conn.execute('DELETE FROM watch_history WHERE user_id = ? AND work_name = ?', (user_id, wn))
        conn.execute('INSERT INTO watch_history (user_id, work_name, bvid, tropes_json, created_at) VALUES (?, ?, ?, ?, ?)',
                     (user_id, wn, bvid, json.dumps(tropes, ensure_ascii=False), datetime.now().isoformat(timespec='seconds')))


def history_trope_stats(user_id: str, tropes: list[str], exclude_work: str = '') -> dict[str, list[str]]:
    ex_wn = normalize_work_name(exclude_work)
    with closing(_connect()) as conn:
        rows = conn.execute('SELECT work_name, tropes_json FROM watch_history WHERE user_id = ?', (user_id,)).fetchall()
    stats = {t: [] for t in tropes}
    for wn, tj in rows:
        if ex_wn and wn == ex_wn:
            continue
        for t in set(json.loads(tj)) & set(tropes):
            if wn not in stats[t]:
                stats[t].append(wn)
    return stats


def format_history_text(user_id: str) -> str:
    with closing(_connect()) as conn:
        rows = conn.execute('SELECT work_name, tropes_json, created_at FROM watch_history WHERE user_id = ? ORDER BY id DESC LIMIT 15', (user_id,)).fetchall()
    if not rows:
        return '📭 你还没有记录哦，直接发一部正在上头的作品名试试！'
    cnt = Counter()
    lines = [f'📊 你的查询记录（共 {len(rows)} 部）：']
    for i, (wn, tj, ts) in enumerate(rows, 1):
        tl = json.loads(tj)
        cnt.update(tl)
        lines.append(f"{i}. 《{wn}》｜ {' / '.join(tl[:3])} ｜ {ts[:10]}")
    lines.append('\n🎯 你最容易上头的高频套路：' + '、'.join(f'{k}({v}次)' for k, v in cnt.most_common(3)))
    return '\n'.join(lines)


# ================================================================
# 第 2 段：B 站采集（三路最新搜片 / 分P与字幕探针 / 多分P字幕拉取 / 均匀全段采样）
# ================================================================
def parse_duration_sec(dur) -> int:
    if isinstance(dur, (int, float)):
        return int(dur)
    parts = [int(x) for x in re.findall(r'\d+', str(dur or ''))]
    if len(parts) == 2: return parts[0] * 60 + parts[1]
    if len(parts) == 3: return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return parts[0] if parts else 0


def fmt_mmss(sec: float) -> str:
    s = max(0, int(sec))
    return f'{s // 60:02d}:{s % 60:02d}'


def _fmt_pubdate(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts)).strftime('%Y-%m-%d') if ts else ''
    except Exception:
        return ''


async def extract_bvid(text: str) -> str | None:
    """支持直接 BV 号、网页链接与手机端 b23.tv 短链。"""
    m = re.search(r'BV[0-9A-Za-z]{10}', text)
    if m:
        return m.group(0)
    short = re.search(r'https?://b23\.tv/[0-9A-Za-z]+', text)
    if short:
        try:
            async with httpx.AsyncClient(headers=BILI_HEADERS, follow_redirects=True, timeout=10) as client:
                r = await client.get(short.group(0))
                m2 = re.search(r'BV[0-9A-Za-z]{10}', str(r.url))
                if m2:
                    return m2.group(0)
        except Exception:
            pass
    return None


async def bili_search_videos(
    keyword: str, page: int = 1, order_type=search.OrderVideo.TOTALRANK
) -> list[dict]:
    """按指定排序方式（综合 TOTALRANK / 最新发布 PUBDATE）搜索 B 站视频。"""
    res = await search.search_by_type(
        keyword=keyword, search_type=search.SearchObjectType.VIDEO,
        order_type=order_type, page=page,
    )
    items = []
    for it in (res.get('result') or []):
        bvid = it.get('bvid', '')
        if not bvid:
            continue
        pub_ts = int(it.get('pubdate') or 0)
        items.append({
            'bvid': bvid,
            'title': re.sub(r'<[^>]+>', '', it.get('title', '')).strip(),
            'author': it.get('author', ''),
            'duration_sec': parse_duration_sec(it.get('duration')),
            'duration_str': it.get('duration', ''),
            'play': int(it.get('play') or 0),
            'pubdate': pub_ts,
            'pubdate_str': _fmt_pubdate(pub_ts),
            'url': f'https://www.bilibili.com/video/{bvid}',
        })
    return items


async def bili_get_video_meta(bvid: str) -> dict:
    """获取视频完整元数据（包含多 P 列表 pages，支持 1-3 季多 P 全集抓取）。"""
    v = video.Video(bvid=bvid, credential=bili_cred)
    info = await v.get_info()
    try:
        tags = [t.get('tag_name', '') for t in (await v.get_tags() or []) if t.get('tag_name')]
    except Exception:
        tags = []
    pages = [
        {
            'page': int(p.get('page', idx + 1)),
            'cid': p['cid'],
            'part': (p.get('part') or f'第{idx + 1}部分').strip(),
            'duration': int(p.get('duration') or 0),
        }
        for idx, p in enumerate(info.get('pages') or [])
        if p.get('cid')
    ]
    return {
        'bvid': bvid, 'aid': info['aid'], 'cid': info['cid'],
        'title': info.get('title', '').strip(), 'desc': (info.get('desc') or '').strip(),
        'author': (info.get('owner') or {}).get('name', ''),
        'duration_sec': int(info.get('duration') or 0),
        'play': int((info.get('stat') or {}).get('view') or 0),
        'pubdate_str': _fmt_pubdate(info.get('pubdate')),
        'pages': pages,
        'tags': tags[:10], 'url': f'https://www.bilibili.com/video/{bvid}',
    }


async def bili_get_season_info(bvid: str) -> dict:
    """轻量探测视频发布时间、官方合集顺序、分 P 数，以及【是否自带 B 站官方字幕】！"""
    try:
        v = video.Video(bvid=bvid, credential=bili_cred)
        info = await v.get_info()
        pub_str = _fmt_pubdate(info.get('pubdate'))
        pages = info.get('pages') or []
        season_eps = []
        season = info.get('ugc_season') or {}
        for sec in (season.get('sections') or []):
            for ep in (sec.get('episodes') or []):
                if ep.get('bvid'):
                    season_eps.append({'bvid': ep['bvid'], 'title': ep.get('title', '')})
        # 仅查字幕列表接口（不下载正文），0.2 秒即可判断超长全季视频能否免费直读！
        has_sub = False
        try:
            sub_meta = await v.get_subtitle(cid=info['cid'])
            has_sub = bool((sub_meta or {}).get('subtitles'))
        except Exception:
            has_sub = False
        return {
            'pubdate_str': pub_str,
            'page_count': len(pages) or 1,
            'page_titles': [str(p.get('part', ''))[:20] for p in pages[:4]],
            'has_subtitle': has_sub,
            'season_title': season.get('title', ''),
            'season_episodes': season_eps,
        }
    except Exception:
        return {'pubdate_str': '', 'page_count': 1, 'page_titles': [], 'has_subtitle': False, 'season_title': '', 'season_episodes': []}


async def bili_get_hot_comments(aid: int, top_n: int = 20) -> list[dict]:
    try:
        res = await comment.get_comments_lazy(
            oid=aid, type_=CommentResourceType.VIDEO, offset='', order=OrderType.LIKE, credential=bili_cred,
        )
        out = []
        for r in ((res or {}).get('replies') or [])[:top_n]:
            msg = ((r.get('content') or {}).get('message') or '').strip()
            if len(msg) >= 6:
                out.append({'user': (r.get('member') or {}).get('uname', ''), 'like': int(r.get('like') or 0), 'text': msg[:300]})
        return out
    except Exception:
        return []


async def bili_get_subtitle(bvid: str, cid: int) -> list[dict]:
    """拉取单个 cid 的 B 站 CC/AI 字幕，超时放宽至 35 秒并支持自动重试 1 次（兼容超大合集字幕）。"""
    v = video.Video(bvid=bvid, credential=bili_cred)
    subs = ((await v.get_subtitle(cid=cid)) or {}).get('subtitles') or []
    if not subs:
        return []
    chosen = next((s for s in subs if 'zh' in (s.get('lan') or '').lower()), subs[0])
    sub_url = chosen.get('subtitle_url', '')
    if not sub_url:
        return []
    if sub_url.startswith('//'):
        sub_url = 'https:' + sub_url
    async with httpx.AsyncClient(headers=BILI_HEADERS, timeout=35) as client:
        for att in range(2):
            try:
                r = await client.get(sub_url)
                r.raise_for_status()
                body = (r.json() or {}).get('body') or []
                return [{'from': float(x.get('from', 0)), 'content': (x.get('content') or '').strip()}
                        for x in body if (x.get('content') or '').strip()]
            except Exception:
                if att == 0:
                    await asyncio.sleep(1.0)
                    continue
                return []
    return []


async def bili_audio_to_text(bvid: str, cid: int, duration_sec: int) -> str:
    """无字幕兜底：下最低码率 .m4a 纯音轨 → 硅基流动免费 SenseVoiceSmall 转写 → 立刻删除临时文件。"""
    if duration_sec > CONFIG['MAX_VIDEO_MINUTES'] * 60:
        raise ValueError(f"视频无字幕且时长超限（{duration_sec // 60} 分钟 > {CONFIG['MAX_VIDEO_MINUTES']} 分钟）")
    v = video.Video(bvid=bvid, credential=bili_cred)
    audios = (((await v.get_download_url(cid=cid)) or {}).get('dash') or {}).get('audio') or []
    if not audios:
        raise RuntimeError('未获取到 DASH 纯音轨流')
    audios.sort(key=lambda a: int(a.get('bandwidth') or 9999999))
    chosen = audios[0]
    urls = [u for u in ([chosen.get('baseUrl') or chosen.get('base_url')] + (chosen.get('backupUrl') or chosen.get('backup_url') or [])) if u]
    audio_path = TMP_AUDIO_DIR / f'{bvid}_{int(time.time())}.m4a'
    try:
        downloaded = False
        async with httpx.AsyncClient(headers=BILI_HEADERS, timeout=60, follow_redirects=True) as client:
            for u in urls:
                try:
                    async with client.stream('GET', u) as resp:
                        resp.raise_for_status()
                        size = 0
                        with open(audio_path, 'wb') as f:
                            async for chunk in resp.aiter_bytes(chunk_size=65536):
                                size += len(chunk)
                                if size > 48 * 1024 * 1024:
                                    raise ValueError('音频体积超 48 MB 上限')
                                f.write(chunk)
                    downloaded = True
                    break
                except ValueError:
                    raise
                except Exception:
                    continue
        if not downloaded:
            raise RuntimeError('纯音轨下载失败')
        async with httpx.AsyncClient(timeout=180) as client:
            with open(audio_path, 'rb') as f:
                r = await client.post(
                    'https://api.siliconflow.cn/v1/audio/transcriptions',
                    headers={'Authorization': f"Bearer {CONFIG['SILICONFLOW_API_KEY']}"},
                    files={'file': (f'{bvid}.m4a', f, 'audio/mp4')},
                    data={'model': CONFIG['ASR_MODEL']},
                )
            r.raise_for_status()
            return (r.json().get('text') or '').strip()
    finally:
        audio_path.unlink(missing_ok=True)


def merge_subtitle_by_minute(subtitles: list[dict], step_sec: int = 60) -> str:
    """按分钟归并为干净自然段（不再输出 [00:00] 时间戳，彻底杜绝模型把时间轴抄进剧情标题）。"""
    buckets: dict[int, list[str]] = {}
    for seg in subtitles:
        buckets.setdefault(int(seg['from'] // step_sec), []).append(seg['content'])
    return '\n'.join('，'.join(buckets[i]) for i in sorted(buckets))


_FILLER_RE = [
    r'[^，。！？\n]{0,12}(一键三连|点赞投币|点赞关注|关注不迷路|长按点赞|转发收藏)[^，。！？\n]{0,12}',
    r'[^，。！？\n]{0,10}(本期视频就到这里|下期视频再见|我们下期见|感谢大家的观看)[^，。！？\n]{0,10}',
]


def clean_transcript(text: str) -> str:
    for p in _FILLER_RE:
        text = re.sub(p, '', text or '')
    return re.sub(r'\n{3,}', '\n\n', re.sub(r'[ \t]+', ' ', text)).strip()


def _sample_long_text(text: str, budget: int) -> str:
    """超长全季台词均匀分层采样：保留开头 20% + 中间均匀 6 段 45% + 结尾最新剧情 35%，不丢任何一季。"""
    if len(text) <= budget:
        return text
    head_len = int(budget * 0.20)
    tail_len = int(budget * 0.35)
    mid_budget = max(1000, budget - head_len - tail_len - 200)
    mid_text = text[head_len: len(text) - tail_len]
    n_slices = 6
    slice_len = max(300, mid_budget // n_slices)
    step = max(1, (len(mid_text) - slice_len) // n_slices)
    mids = [mid_text[i * step: i * step + slice_len] for i in range(n_slices)]
    return (
        text[:head_len]
        + '\n\n...(以下为中段关键推进均匀节选)...\n'
        + '\n...\n'.join(mids)
        + '\n\n...(以下为最新进展与结尾全文)...\n'
        + text[-tail_len:]
    )


def build_video_context(meta: dict, transcript: str, comments: list[dict], max_chars: int = 26000) -> str:
    header = (
        f"【视频信息】\n- 标题：{meta.get('title', '')}\n"
        f"- UP主：{meta.get('author', '')} ｜ 时长：{fmt_mmss(meta.get('duration_sec', 0))} ｜ 发布：{meta.get('pubdate_str') or '未知'}\n"
        f"- 标签：{', '.join(meta.get('tags') or []) or '无'}\n- 简介：{(meta.get('desc') or '无')[:500]}\n"
    )
    cmts = '\n'.join(f"- (赞{c['like']}) {c['text']}" for c in (comments or [])[:15]) or '无'
    budget = max(5000, max_chars - len(header) - len(cmts) - 150)
    body = _sample_long_text(clean_transcript(transcript), budget)
    return f"{header}\n【高赞热评】\n{cmts}\n\n【剧情台词全文】\n{body}"


async def fetch_bili_bundle(bvid: str) -> dict:
    """拉取单条视频素材：支持多 P 合集（如 1-3 季）自动抓取所有关键分 P 字幕，确保最新一季完整覆盖。"""
    cached = video_cache_get(bvid)
    if cached:
        return {**cached, 'from_cache': True}
    meta = await bili_get_video_meta(bvid)
    comments = await bili_get_hot_comments(meta['aid'], top_n=20)
    pages = meta.get('pages') or [{'page': 1, 'cid': meta['cid'], 'part': meta['title'], 'duration': meta['duration_sec']}]

    # 决定要拉取哪些分 P：≤4 个分 P（如 1-3 季）全部拉取；>4 个分 P 取第 1 P + 中间 P + 最后 2 个最新 P
    if len(pages) <= 4:
        target_pages = pages
    else:
        mid_idx = len(pages) // 2
        target_pages = [pages[0], pages[mid_idx], pages[-2], pages[-1]]

    sub_lists = await asyncio.gather(*(bili_get_subtitle(bvid, p['cid']) for p in target_pages))
    parts_text = []
    for p, subs in zip(target_pages, sub_lists):
        if subs:
            t = clean_transcript(merge_subtitle_by_minute(subs, 60))
            if t:
                prefix = f"【分P {p['page']}：{p['part']}】\n" if len(target_pages) > 1 else ''
                # 每个分 P 内部先做轻度采样（上限 14000 字），防止多 P 合并后某单 P 独占全部预算
                parts_text.append(prefix + _sample_long_text(t, 14000))

    if parts_text:
        src, transcript = 'subtitle', '\n\n'.join(parts_text)
    else:
        src, transcript = 'asr', clean_transcript(await bili_audio_to_text(bvid, meta['cid'], meta['duration_sec']))
    if len(transcript) < 50:
        raise RuntimeError('未能提取到有效台词')
    video_cache_set(bvid, src, meta, transcript, comments)
    return {'bvid': bvid, 'source_type': src, 'meta': meta, 'transcript': transcript, 'comments': comments, 'from_cache': False}


# ---------- 三路融合搜片：同时覆盖「精剪全集解说」与「最新更新多季漫剧」 ----------
_POS_W = ('一口气', '完整版', '全集', '串透', '看懂', '解说', '大结局', '合集', '深度解析', '剧情',
          '第2季', '第3季', '第二季', '第三季', '1-3季', '1-2季', '全季')
_NEG_W = ('预告', '混剪', 'AMV', 'MAD', '鬼畜', '纯享', 'BGM', 'OST', 'Reaction', '花絮', '彩蛋',
          '最值得', '书荒', '推书', '盘点', '安利', '必看', '推荐', '测评', '入坑',
          '无需充电', '荃集', '在评论区', '有声', '听书', '翻唱', 'Live', 'MV')


async def search_and_rank_bili(work_name: str, top_k: int = 10) -> list[dict]:
    """三路合并检索：
    1) `{name} 一口气 解说`（综合排序）→ 抓高质量精剪解说；
    2) `{name}` 直接搜（综合排序）→ 抓标题不含“解说”的漫剧 1-3 季全集/最新季；
    3) `{name}` 直接搜（最新发布排序 PUBDATE）→ 保证刚更新的最新季/最新卷稳进候选池！
    """
    name = re.sub(r'[《》<>「」『』"“”\'‘’]', '', work_name).strip()
    norm_name = normalize_work_name(name)
    now_ts = time.time()

    queries = [
        (f'{name} 一口气 解说', search.OrderVideo.TOTALRANK),
        (name, search.OrderVideo.TOTALRANK),
        (name, search.OrderVideo.PUBDATE),
    ]
    merged, seen = [], set()
    for i, (q, order_t) in enumerate(queries):
        if i > 0:
            await asyncio.sleep(0.7)
        try:
            hits = await bili_search_videos(q, page=1, order_type=order_t)
        except Exception:
            continue
        for h in hits:
            if h['bvid'] in seen:
                continue
            seen.add(h['bvid'])
            title_norm = normalize_work_name(h['title'])
            # 1. 作品名硬锚点：必须命中作品名，防止无关热门视频混入
            if norm_name and norm_name not in title_norm:
                continue
            sc = 30.0
            # 2. 正向剧集/解说/最新季加分
            sc += min(sum(1 for w in _POS_W if w in h['title']) * 7, 28)
            # 3. 负向词强降权（过滤「2025最值得一看」类老安利视频、营销号引流、听书、MV）
            if any(w.lower() in h['title'].lower() for w in _NEG_W):
                sc -= 35
            # 4. 时长打分：5~60分钟精剪解说满分；60~900分钟全季合集保留高分（由后续字幕探针判定能否直读）；>1000分钟听书扣分
            mins = h['duration_sec'] / 60.0
            if 5 <= mins <= 60:
                sc += 24
            elif 60 < mins <= 900:
                sc += 18
            elif mins < 3:
                sc -= 35
            else:
                sc -= 30
            # 5. 发布时间新近度加分（确保 2026 最新更新季压过 2025 老视频）
            if h['pubdate'] > 0:
                age_days = max(0.0, (now_ts - h['pubdate']) / 86400.0)
                if age_days <= 45:
                    sc += 14
                elif age_days <= 180:
                    sc += 8
                elif age_days <= 365:
                    sc += 3
            # 6. 播放量对数加分（上限控制在 10 分，避免高播放旧视频碾压最新季）
            if h['play'] > 0:
                sc += min(math.log10(h['play'] + 1) * 1.8, 10)
            h['score'] = round(sc, 1)
            merged.append(h)

    merged.sort(key=lambda x: (x['score'], x['pubdate'], x['play']), reverse=True)
    return merged[:top_k]


# ================================================================
# 第 3 段：站外跨平台差评捕手（博查 + B 站吐槽向视频）
# ================================================================
_SPAM_PR = ('热度', '点赞', '收藏', '页面显示', '题材趋势', '总导演', '主创回应', '如何诞生', '专访')


def _platform_tag(url: str, site: str) -> str:
    u = (url or '').lower()
    for dom, label in (('douban.com', '豆瓣'), ('zhihu.com', '知乎'), ('tieba.baidu.com', '贴吧'),
                       ('nga', 'NGA'), ('yousuu', '优书网'), ('xiaohongshu', '小红书'), ('bilibili', 'B站')):
        if dom in u:
            return label
    return site[:8] if site else '公网评价'


async def bocha_review_search(query: str, must_names: list[str], count: int = 6) -> list[dict]:
    key = CONFIG['BOCHA_API_KEY']
    if not key:
        return []
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            for att in range(2):
                r = await client.post(
                    'https://api.bochaai.com/v1/web-search',
                    headers={'Authorization': f'Bearer {key}'},
                    json={'query': query, 'summary': True, 'count': count, 'freshness': 'noLimit'},
                )
                if r.status_code == 429 and att == 0:
                    await asyncio.sleep(1.2)
                    continue
                r.raise_for_status()
                break
        pages = ((r.json().get('data', r.json())).get('webPages') or {}).get('value') or []
    except Exception:
        return []
    out = []
    for p in pages:
        url, title = p.get('url', ''), (p.get('name') or '').strip()
        text, site = (p.get('summary') or p.get('snippet') or '').strip(), (p.get('siteName') or '').strip()
        content = title + ' ' + text
        if not text or 'juduanduan.com' in url or (must_names and not any(n in content for n in must_names)):
            continue
        if sum(1 for w in _SPAM_PR if w in content) >= 2:
            continue
        out.append({'platform': _platform_tag(url, site), 'title': title[:40], 'text': re.sub(r'\s+', ' ', text)[:350], 'url': url})
    return out


async def bili_roast_comments(work_name: str, exclude_bvs: set[str]) -> list[dict]:
    try:
        hits = await bili_search_videos(f'{work_name} 吐槽 避雷', page=1)
        t = next((h for h in hits if h['bvid'] not in exclude_bvs and work_name in h['title']), None)
        if not t:
            return []
        meta = await bili_get_video_meta(t['bvid'])
        cmts = await bili_get_hot_comments(meta['aid'], top_n=12)
        return [{'user': t['author'], 'like': max(t['play'] // 500, 10), 'text': f"【吐槽视频标题】{t['title']}"}] + cmts
    except Exception:
        return []


init_db()
