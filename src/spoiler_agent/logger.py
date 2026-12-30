"""AgentOps 运行日志与飞书 `/日志` 统计看板（对齐 book-finder-agent）。"""
from __future__ import annotations

import json
from datetime import datetime
from spoiler_agent.configuration import LOGS_DIR

RUN_LOG_FILE = LOGS_DIR / 'agent_runs.jsonl'


def record_agent_run(user_text: str, res: dict, status: str = 'success', error_msg: str = '') -> dict:
    """将每次查询的端到端耗时、Token 与费用追加写入 logs/agent_runs.jsonl。"""
    entry = {
        'time': datetime.now().isoformat(timespec='seconds'),
        'status': status,
        'intent': res.get('intent', 'unknown'),
        'target': (res.get('work_name') or user_text)[:30],
        'duration_sec': res.get('elapsed', 0.0),
        'total_tokens': res.get('total_tokens', 0),
        'cost_rmb': res.get('cost_rmb', 0.0),
        'error': error_msg[:120],
    }
    with open(RUN_LOG_FILE, 'a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')
    return entry


def format_log_summary_text(recent_n: int = 5) -> str:
    """为手机飞书 `/日志` 指令生成 0-Token 成本与耗时统计摘要。"""
    if not RUN_LOG_FILE.exists():
        return '📊 暂无运行日志，先查一部剧试试吧！'
    rows = [json.loads(line) for line in RUN_LOG_FILE.read_text(encoding='utf-8').splitlines() if line.strip()]
    if not rows:
        return '📊 暂无运行日志。'
    ok_rows = [r for r in rows if r.get('status') == 'success']
    avg_sec = sum(r.get('duration_sec', 0) for r in ok_rows) / max(len(ok_rows), 1)
    tot_tok = sum(r.get('total_tokens', 0) for r in rows)
    tot_rmb = sum(r.get('cost_rmb', 0) for r in rows)

    lines = [
        f'📊 AgentOps 运行看板（共 {len(rows)} 次 ｜ 成功 {len(ok_rows)} 次）',
        f'⏱️ 平均耗时：{avg_sec:.1f}s ｜ 🔢 累计：{tot_tok:,} Token ｜ 💰 累计约 ¥{tot_rmb:.4f}',
        f'\n最近 {min(recent_n, len(rows))} 条记录：',
    ]
    for r in rows[-recent_n:][::-1]:
        icon = '✅' if r.get('status') == 'success' else '❌'
        lines.append(f"{icon} [{r['time'][5:16]}] {r['target']} ｜ {r['duration_sec']:.1f}s ｜ ¥{r['cost_rmb']:.4f}")
    return '\n'.join(lines)
