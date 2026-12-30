"""LangGraph 多智能体状态图组装（入口快慢分流 + 缓存捷径 + 三路并发 Fan-out/Fan-in）。"""
from __future__ import annotations

import time
from langgraph.graph import END, START, StateGraph

from spoiler_agent.configuration import USAGE_VAR
from spoiler_agent.nodes import (
    node_check_cache, node_compile_plot, node_dispatch, node_fetch_bili,
    node_filler, node_followup, node_intent, node_narrate, node_not_found,
    node_reviews, node_select_video, node_tropes,
)
from spoiler_agent.state import SpoilerState


def route_after_intent(state: SpoilerState) -> str:
    intent, has_digest = state.get('intent', 'chat'), bool(state.get('digest'))
    if intent == 'new_query':
        return 'select_video'
    if intent == 'follow_up' and has_digest:
        return 'followup'
    if intent == 'switch_mode' and has_digest:
        return 'narrate'
    return 'not_found'


def build_spoiler_graph():
    """编译多智能体状态图（无需 AsyncSqliteSaver，零线程报错风险）。"""
    g = StateGraph(SpoilerState)
    for name, fn in [
        ('intent', node_intent), ('select_video', node_select_video), ('check_cache', node_check_cache),
        ('fetch_bili', node_fetch_bili), ('compile_plot', node_compile_plot), ('dispatch', node_dispatch),
        ('tropes', node_tropes), ('reviews', node_reviews), ('filler', node_filler),
        ('narrate', node_narrate), ('followup', node_followup), ('not_found', node_not_found),
    ]:
        g.add_node(name, fn)

    g.add_edge(START, 'intent')
    g.add_conditional_edges('intent', route_after_intent, {
        'select_video': 'select_video', 'followup': 'followup', 'narrate': 'narrate', 'not_found': 'not_found',
    })
    g.add_conditional_edges('select_video', lambda s: 'check_cache' if s.get('select_found') else 'not_found', {
        'check_cache': 'check_cache', 'not_found': 'not_found',
    })
    g.add_conditional_edges('check_cache', lambda s: 'narrate' if s.get('cache_hit') else 'fetch_bili', {
        'narrate': 'narrate', 'fetch_bili': 'fetch_bili',
    })
    g.add_edge('fetch_bili', 'compile_plot')
    g.add_edge('compile_plot', 'dispatch')
    for worker in ('tropes', 'reviews', 'filler'):
        g.add_edge('dispatch', worker)
        g.add_edge(worker, 'narrate')
    for end_node in ('narrate', 'followup', 'not_found'):
        g.add_edge(end_node, END)

    return g.compile()


spoiler_graph = build_spoiler_graph()


async def run_spoiler_query(user_message: str, user_id: str = 'feishu', thread_id: str = 'default') -> dict:
    """统一异步执行入口：并发隔离计费 + 返回回复、轨迹、耗时、Token 与人民币费用。"""
    usage_list: list[dict] = []
    tok = USAGE_VAR.set(usage_list)
    t0 = time.perf_counter()
    try:
        out = await spoiler_graph.ainvoke({
            'user_id': user_id,
            'thread_id': thread_id,
            'user_message': user_message,
            'trace_logs': ['__RESET__'],
        })
        return {
            'reply': out.get('final_reply', ''),
            'intent': out.get('intent', ''),
            'work_name': out.get('work_name', ''),
            'trace': ' → '.join(out.get('trace_logs') or []),
            'elapsed': round(time.perf_counter() - t0, 2),
            'total_tokens': sum(u['input_tokens'] + u['output_tokens'] for u in usage_list),
            'cost_rmb': round(sum(u['cost_rmb_offpeak'] for u in usage_list), 5),
        }
    finally:
        USAGE_VAR.reset(tok)
