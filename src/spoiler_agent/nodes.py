"""全部 LangGraph 多智能体节点实现（最新全季选片 + 严禁时间戳 + 完整无缩水提示词 + 纯剧名直判）。"""
from __future__ import annotations

import asyncio
import json
import re

from spoiler_agent.configuration import CONFIG, SPOILER_LEVELS, call_structured, get_llm, record_usage
from spoiler_agent.state import (
    EpisodeArc, FinalPlotDigest, IntentResult, RoastReviewResult,
    SpoilerState, TropeAnalysisResult, VideoSelectionResult,
)
from spoiler_agent.tools import (
    bili_get_season_info, bili_roast_comments, bocha_review_search,
    build_video_context, extract_bvid, fetch_bili_bundle, history_add,
    history_trope_stats, normalize_work_name, search_and_rank_bili,
    session_get, session_set, summary_cache_get, summary_cache_set,
)

# ---------- 完整精简事件流铁律（新增第 6 条：严禁任何时间戳） ----------
EDITOR_RULES = (
    '【精简事件流铁律（必须 100% 遵守）】\n'
    '1. 极度精简：严禁热度/点赞/收藏/空泛背景；每个字段控制在 1~2 句干脆的大白话（30~60 字），拒绝流水账式的琐碎细节。\n'
    '2. 强制去重合并并覆盖至最新季：全剧只保留 4~5 个核心大阶段（stages 长度严格 4~5），必须覆盖到资料里的最新一季/最新卷结局；'
    '若多条视频覆盖同一副本或同一季，必须融合成同一阶段，绝不允许重复！\n'
    '3. 人名统一：用简介和热评中的正确写法统一同音错别字，全篇统一名称；characters 每条必须写清「角色名：核心身份与截至最新季的去向/结局」，严禁只写名字！\n'
    '4. 绝不编造：只能基于提供的台词和热评总结；未完结则如实说明目前进展到哪一季/哪一卷，绝不自编结局。\n'
    '5. 漏洞提炼：logic_holes 只留最硬伤的 3~4 条，每条不超过 40 字。\n'
    '6. 严禁时间戳：stage_title 直接写剧情阶段名（如「第一季·苦海县破局」「第三季·夜尽天明终战」），严禁出现 [00:00-02:00] 等任何时间轴数字！'
)

TROPE_TAXONOMY = [
    '无限流副本闯关', '系统/积分外挂', '高智商/杀伐果断主角', '隐藏身份/扮猪吃虎',
    '退婚/羞辱逆袭打脸', '重生/轮回重开', '幕后高维阴谋/反杀神明', '强行反转/一直挖坑',
    '队友祭天/强行虐主', '全员降智反派', '末日/诡异规则怪谈', '豪门契约/先婚后爱',
    '替身/真假千金', '战神/龙王归来', '修仙/宗门升级流', '宫斗/宅斗复仇',
    '悬疑推理/剧本杀套路', '虎头蛇尾/后期速通烂尾',
]

# 纯剧名直判正则：防止把纯作品名误判为追问上一部剧
_QUESTION_RE = re.compile(r'[？?]|吗|呢|什么|怎么|为何|为什么|哪里|哪个|是谁|谁|多少|几|有没有|死了|下场|后来|最后|解释|讲讲|说说')
_MODE_RE     = re.compile(r'一句话|简化|简短|详细|完整|吐槽|毒舌|反转|换档|正常模式')
_CHAT_RE     = re.compile(r'^(你好|您好|hi|hello|在吗|谢谢|好的|ok|收到|哈哈|牛|厉害)[！!。.~～]*$', re.I)

# 兜底清除阶段标题中任何残留的视频时间戳（如 [00:00-02:00]、00:00~02:00 等）
_TS_RE = re.compile(r'^\s*[\[【(（]?\d{1,2}:\d{2}(?:\s*[-~—至]\s*\d{1,2}:\d{2})?[\]】)）]?\s*[:：\-—]?\s*')

# 运行期临时台词传递区（跑完立刻 pop 释放内存）
_RUNTIME_BUNDLES: dict[str, list[dict]] = {}


def _clean_sentence(text: str) -> str:
    """去除末尾重复句号，防止拼接后出现「。。」。"""
    return re.sub(r'[。\.]+$', '', (text or '').strip())


def render_three_section_md(
    digest: FinalPlotDigest, tropes_info: dict, filler_info: dict,
    review_info: dict, metas: list[dict], level: str = 'full',
) -> str:
    """0-Token 确定性三板块排版（无时间戳 + 无重复句号 + 核心人物一行一人 + 毒舌劝退融合进板块三）。"""
    alias = f"（关联名：{digest.related_names}）" if digest.related_names else ''
    tags = ' '.join(f'`{t}`' for t in tropes_info['tropes'])
    rep = '；'.join(tropes_info['repeat_msgs']) if tropes_info['repeat_msgs'] else '首次记录此类套路'
    links = ' ｜ '.join(f"[{b['meta']['title'][:18]}]({b['meta']['url']})" for b in metas)

    lines = [
        f"## 🎬 《{digest.work_name}》{alias}", f"*{digest.completion_status}*", '',
        '### 一、📌 剧情速览与主线脉络', f"> **一句话结局**：{digest.one_line_ending}", '',
    ]
    if level == 'full':
        for i, st in enumerate(digest.stages[:5], 1):
            clean_title = _TS_RE.sub('', st.stage_title or '').strip() or st.stage_title
            act = _clean_sentence(st.protagonist_action)
            gained = _clean_sentence(st.gained)
            ev = _clean_sentence(st.events_and_twists)
            out = _clean_sentence(st.stage_outcome)
            lines.append(
                f"**{i}. {clean_title}**  \n"
                f"{act}。获得：{gained}。随后{ev}。 → **结果**：{out}。"
            )
            lines.append('')
    elif level == 'key_twists':
        lines.extend(f'- **反转**：{t}' for t in digest.key_twists[:4])
        lines.append('')
    if level in ('key_twists', 'full') and digest.characters:
        lines.append('**👥 核心人物去向**')
        lines.extend(f'- {c}' for c in digest.characters[:5])
        lines.append('')
    lines += [
        '---', '### 二、🎭 套路拆解与水分预警',
        f"- **套路标签**：{tags}（{rep}）",
        f"- **一针见血**：{tropes_info['deconstruction']}",
        f"- **注水诊断**：{filler_info['summary_line']}", '',
        '---', f"### 三、💣 真实口碑与毒舌劝退（采样 B站 {review_info['bili_count']} 条 + 站外 {review_info['external_count']} 条）",
        f"- **总体评价**：**{review_info['overall_rating']}**",
    ]
    lines.extend(f'- 👎 {r}' for r in review_info['bad_reviews'][:4])
    lines.append(f"\n> 🛑 **毒舌劝退**：{review_info['quit_verdict']}")
    lines.append(f"\n*参考来源：{links}*")
    return '\n'.join(lines)


async def node_intent(state: SpoilerState) -> dict:
    """节点 ①：先用 0-Token 硬规则锁定纯剧名（防误判追问），再做意图识别与入口快慢分流。"""
    msg = state['user_message'].strip()
    prev = session_get(state.get('thread_id', 'default'))
    has_act = bool(prev.get('digest'))
    bv = await extract_bvid(msg)

    prev_chars = ' '.join((prev.get('digest') or {}).get('characters') or [])
    mentions_prev_char = bool(has_act and len(msg) <= 6 and msg in prev_chars)

    is_bare_title = (
        (not bv)
        and (2 <= len(msg) <= 18)
        and (not _QUESTION_RE.search(msg))
        and (not _MODE_RE.search(msg))
        and (not _CHAT_RE.match(msg))
        and (not mentions_prev_char)
    )
    if bv or is_bare_title:
        return {
            'intent': 'new_query',
            'work_name': bv or msg,
            'selected_bvids': [bv] if bv else [],
            'extra_bvids': [],
            'progress_hint': '',
            'spoiler_level': CONFIG['DEFAULT_SPOILER_LEVEL'],
            'tone': CONFIG['DEFAULT_TONE'],
            'trace_logs': [f'①意图→new_query(直判{"直链" if bv else "剧名"})'],
        }

    sys_prompt = (
        '你是短剧/影视剧透助手的意图路由器。请从用户的话中提取意图、作品名、当前观看进度、目标剧透档位和语气。\n'
        '规则：\n'
        '1. 消息包含 B 站链接、BV 号或明确的新作品名（或不含疑问的短名词） → new_query。\n'
        '2. 只说「换吐槽模式」「说简单点」「直接说结局」「一句话结局」「看完整版」且已有作品 → switch_mode。\n'
        '3. 明确提出问题、追问上一部作品的人物或剧情细节且已有作品 → follow_up。\n'
        '4. 其余情况 → chat。'
    )
    prev_title = prev.get('work_name', '')
    user_prompt = f'当前是否已有正在讨论的作品：{"是（" + prev_title + "）" if has_act else "否"}\n用户消息：{msg}'
    it: IntentResult = await call_structured('意图识别Agent', IntentResult, sys_prompt, user_prompt, temperature=0, max_tokens=250)

    intent = it.intent
    out: dict = {
        'intent': intent,
        'progress_hint': it.progress_hint,
        'spoiler_level': it.spoiler_level or prev.get('spoiler_level') or CONFIG['DEFAULT_SPOILER_LEVEL'],
        'tone': it.tone or prev.get('tone') or CONFIG['DEFAULT_TONE'],
        'trace_logs': [f'①意图→{intent}'],
    }
    if intent == 'new_query':
        out['work_name'] = it.work_name or msg
        out['selected_bvids'] = []
        out['extra_bvids'] = []
        out['spoiler_level'] = it.spoiler_level or CONFIG['DEFAULT_SPOILER_LEVEL']
        out['tone'] = it.tone or CONFIG['DEFAULT_TONE']
    elif has_act:
        for k in ('work_name', 'cache_key', 'selected_bvids', 'source_metas', 'digest', 'tropes_info', 'review_info', 'filler_info'):
            if k in prev:
                out[k] = prev[k]
        out['cache_hit'] = True
    return out


async def node_select_video(state: SpoilerState) -> dict:
    """节点 ②：B 站最新全季全景选片（探针标注官方字幕可用性 + 优先覆盖最新季 + 剔除过时安利视频）。"""
    if state.get('selected_bvids'):
        bvs = state['selected_bvids']
        return {'select_found': True, 'select_reason': '直链', 'cache_key': '|'.join(sorted(bvs)), 'trace_logs': [f'②直链→{bvs[0]}']}
    wn = state['work_name']
    cands = await search_and_rank_bili(wn, top_k=10)
    if not cands:
        return {'select_found': False, 'select_reason': 'B 站无搜索结果', 'selected_bvids': [], 'trace_logs': ['②无结果']}

    # 对前 8 条候选并行做轻量探针：拿到发布日期、分 P 数、合集顺序、是否自带官方字幕
    infos = await asyncio.gather(*(bili_get_season_info(c['bvid']) for c in cands[:8]))
    valid_bvs, clines, snotes = set(), [], []
    for i, c in enumerate(cands, 1):
        info = infos[i - 1] if i <= len(infos) else {}
        pub = info.get('pubdate_str') or c.get('pubdate_str') or '未知'
        has_sub = info.get('has_subtitle', False)
        p_cnt = info.get('page_count', 1)
        mins = c['duration_sec'] // 60

        # 超长且无字幕的视频无法走免费音轨转写，明确标为不可选；自带字幕的长全季合集可秒读！
        if mins > CONFIG['MAX_VIDEO_MINUTES'] and not has_sub:
            sub_tag = '❌超长无字幕·不可选'
        elif has_sub:
            sub_tag = f'✅自带官方字幕·可直读(共{p_cnt}P)'
            valid_bvs.add(c['bvid'])
        else:
            sub_tag = '✅可转写短解说'
            valid_bvs.add(c['bvid'])

        clines.append(
            f"[{i}] BV号:{c['bvid']} ｜ 标题:{c['title']} ｜ UP主:{c['author']} "
            f"｜ 时长:{mins}分钟 ｜ 播放:{c['play']} ｜ 发布:{pub} ｜ 状态:{sub_tag}"
        )
        if info.get('season_episodes'):
            eps = info['season_episodes'][:8]
            valid_bvs.update(e['bvid'] for e in eps)
            snotes.append(f"合集《{info['season_title']}》官方顺序：" + ' → '.join(f"{e['title']}({e['bvid']})" for e in eps))

    if not valid_bvs:
        valid_bvs = {c['bvid'] for c in cands}

    sys_prompt = (
        '你是 B 站影视/漫剧/短剧「最新全季选片与排序专家」。你的核心目标是把这部作品截至目前**最新一季/最新卷的完整剧情**全部覆盖：\n'
        '1. 【最新进度优先（最高原则！）】\n'
        '   - 必须仔细核对候选视频的标题季数（如 1-3季、第2季、第3季、夜尽天明、大结局）与**发布日期**！\n'
        '   - 严禁偷懒只选过时的老推荐/老安利视频（如「2025最值得一看」「书荒推荐」「第一季老解说」）而漏掉 2026 年最新发布的新季！\n'
        '2. 【精剪解说 & 带字幕全季合集灵活搭配】\n'
        '   - 严禁选择标注了「❌超长无字幕·不可选」的视频。\n'
        '   - 标注了「✅自带官方字幕·可直读」的多季全集（如【1-3季】含 3P）或最新单季（如【第3季】）可以直接 0 元秒读！\n'
        '   - 若存在一部涵盖【1-3季】且自带字幕的 3P 全集（或「精剪前季 + 自带字幕最新第3季」），请果断选上它以覆盖最新结局！\n'
        '   - 同一季/同一内容不重复选多条（例如已有【1-3季】全集时，无需再重复选同一季的雷同搬运；若拆分为第1季、第2季、第3季独立视频，则选 mode="series" 串联 2~3 条）。\n'
        '3. 【严防错配与营销号】排除无关作品、纯混剪/预告/听书，以及「无需充电」「在评论区」「荃集」等引流假全集。\n'
        '4. 【排序与硬约束】selected_bvids 按剧情从早到晚排列（最多 3 条），每个 BV 号必须原样取自下方标注为 ✅ 的候选或合集，严禁为空！'
    )
    user_prompt = (
        f'目标作品：{wn}\n\n候选视频列表（已按新近度与相关度排序）：\n' + '\n'.join(clines) + '\n\n'
        + ('发现的 UP 主官方合集顺序：\n' + '\n'.join(snotes) if snotes else '无合集信息')
    )
    sel: VideoSelectionResult = await call_structured('选片排序Agent', VideoSelectionResult, sys_prompt, user_prompt, temperature=0, max_tokens=500)

    bvs = list(dict.fromkeys(bv for bv in sel.selected_bvids if bv in valid_bvs))[:3]
    if not sel.found or not bvs:
        return {'select_found': False, 'select_reason': sel.reason, 'selected_bvids': [], 'trace_logs': ['②未找到靠谱解说']}
    return {
        'select_found': True, 'select_reason': sel.reason, 'selected_bvids': bvs,
        'extra_bvids': [c['bvid'] for c in cands if c['bvid'] not in bvs],
        'cache_key': '|'.join(sorted(bvs)), 'trace_logs': [f'②选片({sel.mode})→{len(bvs)}条'],
    }


async def node_check_cache(state: SpoilerState) -> dict:
    """节点 ③：梗概缓存检查（命中直接跳到讲述节点秒回）。"""
    cached = summary_cache_get(state['cache_key'])
    if cached:
        return {**cached, 'cache_hit': True, 'trace_logs': ['③缓存命中⚡']}
    return {'cache_hit': False, 'trace_logs': ['③未命中']}


async def node_fetch_bili(state: SpoilerState) -> dict:
    """节点 ④：并行拉取多条 B 站视频字幕（含多 P 全季字幕）/云端音轨与热评。"""
    bundles = list(await asyncio.gather(*(fetch_bili_bundle(bv) for bv in state['selected_bvids'])))
    _RUNTIME_BUNDLES[state['cache_key']] = bundles
    metas = [{'bvid': b['bvid'], 'meta': {'title': b['meta']['title'], 'url': b['meta']['url'], 'duration_sec': b['meta']['duration_sec']}} for b in bundles]
    return {'source_metas': metas, 'trace_logs': [f'④采集({len(bundles)}条)']}


async def node_compile_plot(state: SpoilerState) -> dict:
    """节点 ⑤：事件流总编（支持单条多 P 全季与多条视频 Map-Reduce 缝合，覆盖至最新一季）。"""
    bundles = _RUNTIME_BUNDLES[state['cache_key']]
    wn = state['work_name']
    if len(bundles) == 1:
        b = bundles[0]
        sys_prompt = (
            '你是影视/漫剧/短剧「精简脱水总编」。请把下方资料（可能包含多季分 P 台词）浓缩成 4~5 个核心大阶段的主线事件流，'
            '务必覆盖从开局到最新一季的完整走向与当前结局，让人 1 分钟彻底看懂。\n' + EDITOR_RULES
        )
        digest: FinalPlotDigest = await call_structured(
            '事件流总编Agent', FinalPlotDigest, sys_prompt,
            f"目标作品：{wn or b['meta']['title']}\n\n{build_video_context(b['meta'], b['transcript'], b['comments'], 26000)}",
            temperature=0.1, max_tokens=2200,
        )
    else:
        sinfos = await asyncio.gather(*(bili_get_season_info(b['bvid']) for b in bundles))
        arcs = await asyncio.gather(*(
            call_structured(
                f"单篇速读({b['bvid']})", EpisodeArc,
                '你是单篇剧情速读员。请把这条视频压成 300 字以内的精简事件流，'
                '并抽出「开头前情提要」和「结尾状态」供总编按季串联。\n' + EDITOR_RULES,
                f"本篇 BV 号：{b['bvid']} ｜ 发布时间：{s['pubdate_str'] or '未知'}\n\n"
                f"{build_video_context(b['meta'], b['transcript'], b['comments'], 22000)}",
                temperature=0.1, max_tokens=1200,
            ) for b, s in zip(bundles, sinfos)
        ))
        blocks = []
        for b, s, a in zip(bundles, sinfos, arcs):
            cmt_sample = '；'.join(c['text'][:70] for c in (b.get('comments') or [])[:5])
            blocks.append(
                f"=== 篇章：{a.arc_name}（BV:{a.bvid} ｜ 发布:{s['pubdate_str'] or '未知'}）===\n"
                f"- 开头前情：{a.recap_before}\n"
                f"- 事件流：{a.key_events}\n"
                f"- 结尾状态：{a.ending_state}\n"
                f"- 槽点：{'; '.join(a.logic_holes) or '无'}\n"
                f"- 热评：{cmt_sample or '无'}"
            )
        sys_prompt = (
            '你是多季/多篇章「总编缝合官」。请把多篇摘要融合成一条精简、连贯、覆盖至最新一季的全剧主线：\n'
            '1. 按季数、发布时间与「前篇结尾 ↔ 后篇前情」的因果关系排定先后顺序，在 series_note 用一句话说明串联了哪几篇。\n'
            '2. 必须去重合并：总串讲与单季重叠的剧情只能合并写 1 次，最终 stages 严格压缩为 4~5 个精炼阶段！\n'
            '3. 严格遵守：\n' + EDITOR_RULES
        )
        digest = await call_structured(
            '多篇缝合总编Agent', FinalPlotDigest, sys_prompt,
            f'目标作品：{wn}\n共串联 {len(bundles)} 个视频：\n\n' + '\n\n'.join(blocks),
            temperature=0.1, max_tokens=2200,
        )
    return {'digest': digest.model_dump(), 'work_name': digest.work_name, 'trace_logs': [f'⑤总编({len(digest.stages)}段)']}


async def node_dispatch(state: SpoilerState) -> dict:
    """节点 ⑥：空转中转节点，稳定触发三路并行 Fan-out。"""
    return {}


async def node_tropes(state: SpoilerState) -> dict:
    """节点 ⑦a（并行 A）：套路拆解 + SQLite 跨剧同套路计数。"""
    d = FinalPlotDigest.model_validate(state['digest'])
    sys_prompt = (
        '你是短剧/网文套路拆解师。请严格从以下标准词表中挑选 2~4 个最贴切的套路标签（必须原字匹配词表），'
        '并用一句犀利的话撕开这部剧的流水线套路本质。\n'
        f'标准词表：{", ".join(TROPE_TAXONOMY)}'
    )
    user_prompt = (
        f"作品：{d.work_name}\n一句话结局：{d.one_line_ending}\n"
        f"主线阶段：{' → '.join(s.stage_title for s in d.stages)}\n"
        f"核心反转：{'; '.join(d.key_twists)}"
    )
    res: TropeAnalysisResult = await call_structured('套路拆解Agent', TropeAnalysisResult, sys_prompt, user_prompt, temperature=0.2, max_tokens=300)
    valid = [t for t in res.tropes if t in TROPE_TAXONOMY] or res.tropes[:3]
    uid = state.get('user_id', 'feishu')
    prior = history_trope_stats(uid, valid, exclude_work=d.work_name)
    history_add(uid, d.work_name, state['selected_bvids'][0], valid)
    rep = [f'「{t}」已查过 {len(ws) + 1} 部（此前：{", ".join(ws[:3])}）' for t, ws in prior.items() if ws]
    return {'tropes_info': {'tropes': valid, 'deconstruction': res.deconstruction, 'repeat_msgs': rep}, 'trace_logs': ['⑦a套路']}


async def node_reviews(state: SpoilerState) -> dict:
    """节点 ⑦b（并行 B）：全网毒舌差评劝退。"""
    d = FinalPlotDigest.model_validate(state['digest'])
    bundles = _RUNTIME_BUNDLES[state['cache_key']]
    wc = normalize_work_name(d.work_name)
    aliases = re.findall(r'《([^》]{2,15})》', d.related_names or '')
    must = list(dict.fromkeys([wc] + [normalize_work_name(a) for a in aliases if a]))

    b_roast, e1, e2 = await asyncio.gather(
        bili_roast_comments(wc, {b['bvid'] for b in bundles}),
        bocha_review_search(f'{wc} 豆瓣 知乎 差评 吐槽 烂尾', must),
        bocha_review_search(f'{wc} 毒点 避雷 弃坑 爆雷', must),
    )
    bcmts, seen_t = [], set()
    for c in [x for b in bundles for x in (b.get('comments') or [])] + b_roast:
        if c['text'] not in seen_t:
            seen_t.add(c['text']); bcmts.append(c)
    bcmts.sort(key=lambda x: x['like'], reverse=True)

    erevs, seen_u = [], set()
    for r in e1 + e2:
        if r['url'] not in seen_u:
            seen_u.add(r['url']); erevs.append(r)

    bb = '\n'.join(f"- [B站热评·👍{c['like']}] {c['text']}" for c in bcmts[:20]) or '（无）'
    eb = '\n'.join(f"- [{r['platform']}] {r['title']}：{r['text']}" for r in erevs[:10]) or '（站外暂无）'

    sys_prompt = (
        '你是「毒舌差评劝退官」，使命是用清醒、犀利、带点幽默吐槽的口吻，结合真实观众差评和剧情硬伤帮用户彻底下头、戒掉刷剧。\n'
        '规则：\n'
        '1. bad_reviews 精选最扎心的 4 条（每条 40~75 字，言辞犀利但有理有据），开头必须用方括号标明真实来源：\n'
        '   如「[B站热评] ...」「[知乎] ...」「[豆瓣] ...」「[毒舌拆穿] ...」。\n'
        '2. 严禁编造：只能基于下方真实评价与剧情逻辑漏洞提炼，绝不伪造不存在的平台来源。\n'
        '3. overall_rating 和 quit_verdict 要像毒舌影评人一样一句话直戳要害。'
    )
    user_prompt = (
        f'作品：{d.work_name}（关联名：{d.related_names or "无"}）\n'
        f'剧情逻辑漏洞：{"; ".join(d.logic_holes) or "无"}\n\n'
        f'【B 站高赞热评（{len(bcmts)} 条，前 20 条）】\n{bb}\n\n'
        f'【全网跨平台评价（{len(erevs)} 条）】\n{eb}'
    )
    res: RoastReviewResult = await call_structured('毒舌差评劝退Agent', RoastReviewResult, sys_prompt, user_prompt, temperature=0.4, max_tokens=650)
    return {
        'review_info': {
            'overall_rating': res.overall_rating, 'bad_reviews': res.bad_reviews, 'quit_verdict': res.quit_verdict,
            'comment_sample_count': len(bcmts) + len(erevs), 'bili_count': len(bcmts), 'external_count': len(erevs),
        },
        'trace_logs': [f'⑦b差评(B{len(bcmts)}+外{len(erevs)})'],
    }


async def node_filler(state: SpoilerState) -> dict:
    """节点 ⑦c（并行 C）：注水指数计算（0 Token 纯代码）。"""
    d = FinalPlotDigest.model_validate(state['digest'])
    mins = max(sum(b['meta'].get('duration_sec', 0) for b in state['source_metas']) / 60.0, 1.0)
    sc = max(len(d.stages), 1)
    score = min(98, max(15, min(90, int(95 - (sc / (mins / 10.0)) * 20))) + min(len(d.logic_holes) * 3, 15))
    lvl = (
        '🔴 重度注水预警（大量重复冲突/强行拖节奏）' if score >= 75
        else ('🟡 中度注水（有效主线只占小半，看梗概足矣）' if score >= 50 else '🟢 节奏偏紧凑（已帮你 30 秒榨干核心）')
    )
    return {
        'filler_info': {
            'score': score, 'level': lvl, 'video_minutes': round(mins, 1), 'stage_count': sc,
            'summary_line': f'注水指数 **{score}/100**（原视频 {round(mins, 1)} 分钟浓缩为 {sc} 个核心阶段）— {lvl}',
        },
        'trace_logs': [f'⑦c注水({score})'],
    }


async def node_narrate(state: SpoilerState) -> dict:
    """节点 ⑧（汇聚 Fan-in）：写缓存 + 写会话记忆 + 三板块排版。"""
    ck = state.get('cache_key', '')
    bundle_payload = {
        'work_name': state.get('work_name', ''),
        'cache_key': ck,
        'selected_bvids': state.get('selected_bvids', []),
        'source_metas': state['source_metas'],
        'digest': state['digest'],
        'tropes_info': state['tropes_info'],
        'review_info': state['review_info'],
        'filler_info': state['filler_info'],
        'spoiler_level': state.get('spoiler_level') or 'full',
        'tone': state.get('tone') or 'normal',
    }
    if not state.get('cache_hit') and ck and state.get('digest'):
        summary_cache_set(ck, state.get('work_name', ''), bundle_payload)
    session_set(state.get('thread_id', 'default'), bundle_payload)
    _RUNTIME_BUNDLES.pop(ck, None)

    d = FinalPlotDigest.model_validate(state['digest'])
    lvl, tone, prog = bundle_payload['spoiler_level'], bundle_payload['tone'], state.get('progress_hint', '')
    if tone == 'normal' and not prog:
        reply = render_three_section_md(d, state['tropes_info'], state['filler_info'], state['review_info'], state['source_metas'], lvl)
    else:
        llm = get_llm(0.4, 1500)
        level_cn = SPOILER_LEVELS.get(lvl, '完整事件流')
        prog_rule = (
            f'用户当前看到「{prog}」，先用一句话确认进度，跳过前面，重点把该进度之后的后续发展与结局讲透。'
            if prog else ''
        )
        sys_prompt = (
            f'你是「剧情脱水讲述官」。请严格按以下【三个板块】输出精简 Markdown（档位：{level_cn}，总字数 700~950 字）：\n'
            '### 一、📌 剧情速览与主线脉络（一句话结局 + 3~4 条后续推进，严禁出现视频时间戳 + 核心人物去向，**每个角色占单独一行**）\n'
            '### 二、🎭 套路拆解与水分预警（2~3 句）\n'
            '### 三、💣 真实口碑与毒舌劝退（总体评价 + 3~4 条带来源的毒舌差评 + 一句劝退结论）\n'
            f'{prog_rule}\n严禁编造素材里没有的剧情。'
        )
        payload = {
            'digest': state['digest'],
            'tropes': state['tropes_info'],
            'filler': state['filler_info']['summary_line'],
            'bad_reviews': state['review_info'],
        }
        resp = await llm.ainvoke([('system', sys_prompt), ('human', json.dumps(payload, ensure_ascii=False))])
        record_usage(f'讲述Agent({tone})', resp)
        reply = resp.content
    return {'final_reply': reply, 'trace_logs': ['⑧输出报告']}


async def node_followup(state: SpoilerState) -> dict:
    """节点 ⑨（轻链路）：直接基于 SQLite 会话记忆回答追问（≤180 字，不编造）。"""
    llm = get_llm(0.2, 400)
    sys_prompt = (
        '请严格基于下方资料，用 3~5 句干脆的大白话直接回答用户追问（≤180 字）。'
        '资料里没提到的直接回答「现有解说资料里未提及」，绝不编造。'
    )
    ctx = json.dumps({'digest': state['digest'], 'reviews': state['review_info']}, ensure_ascii=False)
    resp = await llm.ainvoke([('system', sys_prompt), ('human', f'资料：{ctx}\n\n用户追问：{state["user_message"]}')])
    record_usage('追问Agent', resp)
    return {'final_reply': resp.content, 'trace_logs': ['⑨记忆追问']}


async def node_not_found(state: SpoilerState) -> dict:
    """节点 ⑩（兜底/拒答）：未找到靠谱视频或闲聊时友好引导。"""
    if state.get('intent') == 'new_query':
        reply = (
            f"### ❌ 未能在 B 站找到《{state.get('work_name', '')}》的靠谱剧情视频\n"
            f"- **原因**：{state.get('select_reason', '暂无相关完整剧情解说或带字幕剧集')}\n"
            f"- **建议**：如果是红果改名剧，请试试发它的**番茄原著真名**，或者直接把你在 B 站看到的视频链接发给我。"
        )
    else:
        reply = (
            '👋 你好！直接发我**作品名**（如 `天不应`、`全球死考`）或 **B 站视频链接**，'
            '我会自动抓取最新全季剧情并结合全网差评为你整理三板块速览。\n'
            '查完后可直接追问细节，或发 `一句话结局` 换档；支持 `/历史`、`/日志`、`/帮助`。'
        )
    return {'final_reply': reply, 'trace_logs': ['⑩引导/拒答']}
