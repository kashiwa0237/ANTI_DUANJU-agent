"""LangGraph 共享状态定义（带并发归约器）与全部 Agent 的 Pydantic 输出模型（完整中文 Field 约束）。"""
from __future__ import annotations

from typing import Annotated, Literal, TypedDict
from pydantic import BaseModel, Field, model_validator


def _merge_logs(old: list[str] | None, new: list[str] | None) -> list[str]:
    """并发安全日志归约器：并行节点写入时自动拼接，不会互相覆盖。"""
    old, new = list(old or []), list(new or [])
    return new[1:] if (new and new[0] == '__RESET__') else old + new


class SpoilerState(TypedDict, total=False):
    """LangGraph 全局共享状态字典。"""
    user_id: str
    thread_id: str
    user_message: str
    intent: str                                               # new_query / follow_up / switch_mode / chat
    work_name: str
    progress_hint: str
    spoiler_level: str                                        # one_line / key_twists / full
    tone: str                                                 # normal / roast
    selected_bvids: list[str]
    extra_bvids: list[str]
    cache_key: str
    cache_hit: bool
    select_found: bool
    select_reason: str
    source_metas: list[dict]
    digest: dict
    tropes_info: dict
    review_info: dict
    filler_info: dict
    final_reply: str
    trace_logs: Annotated[list[str], _merge_logs]


# ---------- 全部 Agent 的结构化输出模型（每个字段带明确中文约束，防输出缩水/格式跑偏） ----------
class IntentResult(BaseModel):
    intent: Literal['new_query', 'follow_up', 'switch_mode', 'chat'] = Field(
        description='意图分类：查新剧/新链接=new_query；追问上剧细节=follow_up；切换档位或语气=switch_mode；闲聊=chat'
    )
    work_name: str = Field(default='', description='提取到的作品名或 BV 号，没有则留空')
    progress_hint: str = Field(default='', description='用户提到的当前观看进度，如「第2季第5集」，没有则留空')
    spoiler_level: Literal['', 'one_line', 'key_twists', 'full'] = Field(
        default='', description='用户指定的新剧透档位：一句话结局=one_line，关键反转=key_twists，完整=full'
    )
    tone: Literal['', 'normal', 'roast'] = Field(default='', description='语气要求：吐槽/毒舌=roast，正常=normal')


class VideoSelectionResult(BaseModel):
    found: bool = Field(description='是否找到靠谱的剧情解说或带字幕全季正片')
    mode: Literal['series', 'overview', 'none'] = Field(
        description='series=多季/多篇章互补串联；overview=单条视频覆盖全剧或最新季；none=无靠谱视频'
    )
    selected_bvids: list[str] = Field(
        description='按剧情先后顺序排列的 1~4 个 BV 号（必须原样取自候选/合集），found=True 时严禁为空'
    )
    reason: str = Field(description='简短说明选片理由、覆盖到了哪一季/哪一卷，以及为何淘汰旧安利视频')

    @model_validator(mode='after')
    def _non_empty(self):
        if self.found and not self.selected_bvids:
            raise ValueError('found=True 时 selected_bvids 不能为空')
        return self


class PlotStage(BaseModel):
    stage_title: str = Field(
        description='简洁的阶段标题，如「第一季·苦海县破局」「第三季·夜尽天明终战」。严禁出现 [00:00-02:00] 等任何视频时间戳！'
    )
    protagonist_action: str = Field(description='主角干了什么事（1~2句干脆大白话，30~60字，末尾不加多余标点）')
    gained: str = Field(description='获得了什么能力、盟友、道具或关键真相（15~45字，末尾不加句号）')
    events_and_twists: str = Field(description='随后经历了什么冲突或核心反转（30~70字）')
    stage_outcome: str = Field(description='本阶段的明确结果或结局状态（20~50字）')


class EpisodeArc(BaseModel):
    bvid: str = Field(description='本篇对应的 BV 号')
    arc_name: str = Field(description='本篇对应的季数/篇章名（如「第一季」「第三季·夜尽天明」）')
    recap_before: str = Field(description='本篇开头承接的前情提要（用于多季因果排序）')
    key_events: str = Field(description='本篇 300 字以内的核心事件流（主角干了什么→获得什么→经历什么→结果）')
    ending_state: str = Field(description='本篇结尾时主角与主要人物的去向及所处阶段')
    logic_holes: list[str] = Field(default_factory=list, description='本篇最明显的 1~3 条剧情漏洞或槽点')


class FinalPlotDigest(BaseModel):
    work_name: str = Field(description='作品标准名称（不含书名号）')
    related_names: str = Field(default='', description='原著别名或副标题（如「夜尽天明」），没有则留空')
    completion_status: str = Field(description='覆盖进度说明，明确写出覆盖到第几季/第几卷以及是否完结')
    one_line_ending: str = Field(description='一句话剧透截至目前最新进度的核心走向与结局（40~75字）')
    characters: list[str] = Field(
        description='核心人物去向列表（3~5条），每条必须严格写成「角色名：身份与截至最新季的结局/去向（20~45字）」，严禁只写名字！'
    )
    stages: list[PlotStage] = Field(
        description='按剧情时间先后整理的 4~5 个核心大阶段（必须覆盖至最新一季，严禁重复，阶段标题严禁含时间戳）'
    )
    key_twists: list[str] = Field(description='全剧最核心的 3~4 条真相与反转')
    logic_holes: list[str] = Field(description='全剧最硬伤的 3~4 条逻辑漏洞或强行设定（每条≤40字）')
    series_note: str = Field(default='', description='若串联了多条视频或多分P，用一句话说明串联顺序')


class TropeAnalysisResult(BaseModel):
    tropes: list[str] = Field(description='从标准词表中原字匹配挑选出的 2~4 个套路标签')
    deconstruction: str = Field(description='一句犀利拆穿这部剧流水线套路本质的点评（30~60字）')


class RoastReviewResult(BaseModel):
    overall_rating: str = Field(description='一句话概括全网对这部剧的真实口碑（15~35字，犀利直接）')
    bad_reviews: list[str] = Field(
        description='精选 3~4 条最扎心的真实差评或硬伤拆穿（每条40~75字），开头必须标明真实来源如「[B站热评] ...」「[毒舌拆穿] ...」'
    )
    quit_verdict: str = Field(description='一句毒舌幽默的最终劝退结语（20~45字）')
