r"""飞书机器人 WebSocket 长连接生产入口（清爽版卡片：纯作品名标题 + 无冗余副标题）。

支持交互能力：
  1. 发送作品名（如 天不应 / 全球死考）→ 最新全季全景选片 + 多分P官方字幕/免费云端转写 + 三板块卡片；
  2. 发送任意 B 站链接 / 手机 b23.tv 短链 → 30 秒脱水出三板块梗概 + 真实差评劝退；
  3. 连续追问细节 / 发「一句话结局」换档 → 读取 SQLite session_memory 秒级响应；
  4. 0-Token 快捷指令：`/历史`、`/日志`、`/帮助`。
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import threading
import traceback
from pathlib import Path

# 1. 把 src/ 加入模块搜索路径，确保可直接导入 spoiler_agent 包
PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT / 'src'))

# 2. 先导入 configuration（自动清理代理并设置 NO_PROXY='*'），再导入 lark_oapi 确保秒连飞书
from spoiler_agent.configuration import CONFIG
from spoiler_agent.graph import run_spoiler_query
from spoiler_agent.logger import format_log_summary_text, record_agent_run
from spoiler_agent.tools import format_history_text

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    P2ImMessageReceiveV1,
)

# 3. 校验必填凭证并初始化飞书客户端
_REQUIRED = ('DEEPSEEK_API_KEY', 'BILI_SESSDATA', 'BILI_JCT', 'BILI_BUVID3',
             'SILICONFLOW_API_KEY', 'FEISHU_APP_ID', 'FEISHU_APP_SECRET')
_MISSING = [k for k in _REQUIRED if not CONFIG.get(k)]
if _MISSING:
    raise ValueError(f'尚未在 .env 中配置必填凭证：{_MISSING}')

lark_client = (
    lark.Client.builder()
    .app_id(CONFIG['FEISHU_APP_ID'])
    .app_secret(CONFIG['FEISHU_APP_SECRET'])
    .build()
)

PROCESSED_MSG_IDS: set[str] = set()                           # 内存级 message_id 幂等去重，防飞书重推
AGENT_LOOP: asyncio.AbstractEventLoop | None = None           # 专职常驻后台事件循环，防 Event loop is closed


# ================================================================
# 第 1 段：飞书消息发送与 Card Schema 2.0 清爽卡片构造
# ================================================================
def send_text_to_chat(chat_id: str, text: str) -> None:
    """向指定飞书会话发送纯文本消息。"""
    req = (
        CreateMessageRequest.builder()
        .receive_id_type('chat_id')
        .request_body(
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type('text')
            .content(json.dumps({'text': text}, ensure_ascii=False))
            .build()
        )
        .build()
    )
    resp = lark_client.im.v1.message.create(req)
    if not resp.success():
        print(f'[WARN] 飞书文本发送失败: code={resp.code}, msg={resp.msg}', flush=True)


def send_card_to_chat(chat_id: str, card_dict: dict, fallback_text: str = '') -> None:
    """向飞书推送 Card Schema 2.0 交互卡片；失败自动降级纯文本兜底。"""
    req = (
        CreateMessageRequest.builder()
        .receive_id_type('chat_id')
        .request_body(
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type('interactive')
            .content(json.dumps(card_dict, ensure_ascii=False))
            .build()
        )
        .build()
    )
    resp = lark_client.im.v1.message.create(req)
    if not resp.success():
        print(f'[WARN] 飞书卡片推送失败: code={resp.code}, msg={resp.msg}，已降级文本', flush=True)
        if fallback_text:
            send_text_to_chat(chat_id, fallback_text[:3500])


def build_spoiler_card_v2(res: dict, query_text: str) -> dict:
    """构造移动端友好卡片：直接用纯作品名做标题，彻底去除「戒断速通报告」与「缓存秒回」副标题。"""
    reply = res.get('reply', '').strip()
    trace = res.get('trace', '')

    if '⑨记忆追问' in trace:
        color, title = 'turquoise', f'💬 剧情追问：{query_text[:22]}'
    elif '⑩引导' in trace:
        color, title = 'grey', '🎬 剧情速览助手'
    else:
        # 直接提取作品名作为标题（例如：天不应），不加任何多余后缀或副标题
        m = re.search(r'《([^》]+)》', reply)
        title = m.group(1).strip() if m else query_text.strip()[:24]
        color = 'blue'

    # 按 --- 拆分区块并插入飞书原生分割线；将 Markdown 标题转为加粗防止飞书卡片排版错乱
    elements = []
    body_md = re.sub(r'^##\s+🎬[^\n]*\n*', '', reply)  # 标题栏已有作品名，去掉正文首行重复标题
    for idx, sec in enumerate(re.split(r'\n\s*---+\s*\n', body_md)):
        if idx > 0:
            elements.append({'tag': 'hr'})
        cleaned = re.sub(r'^#{1,4}\s+(.+)$', r'**\1**', sec.strip(), flags=re.M)
        cleaned = re.sub(r'^>\s*', '', cleaned, flags=re.M)
        if cleaned:
            elements.append({'tag': 'markdown', 'content': cleaned})

    # 卡片底部：仅保留简洁的三项运行指标（耗时、Token、人民币）与快捷提示
    elements.append({'tag': 'hr'})
    elements.append({
        'tag': 'markdown',
        'content': (
            f"<text_tag color='neutral'>耗时 {res['elapsed']:.1f}s</text_tag> "
            f"<text_tag color='blue'>{res['total_tokens']:,} Token</text_tag> "
            f"<text_tag color='green'>约 ¥{res['cost_rmb']:.4f}</text_tag>\n"
            f"💡 直接回复追问细节 ｜ 发「一句话结局」换档 ｜ `/历史` `/日志`"
        ),
    })

    # header 不再包含 subtitle 字段，保持极致干净
    return {
        'schema': '2.0',
        'config': {'wide_screen_mode': True},
        'header': {
            'template': color,
            'title': {'tag': 'plain_text', 'content': title},
        },
        'body': {'elements': elements},
    }


# ================================================================
# 第 2 段：后台异步执行 + 飞书回调入口（严守 3 秒返回红线）
# ================================================================
def _run_agent_in_background(chat_id: str, open_id: str, user_text: str) -> None:
    """在后台线程投递协程到常驻 AGENT_LOOP，规避飞书 3 秒回调超时与线程冲突。"""
    res: dict = {}
    try:
        send_text_to_chat(chat_id, f'🔍 收到「{user_text[:24]}」，正在检索最新剧集并脱水整理，请稍等 15～35 秒…')

        fut = asyncio.run_coroutine_threadsafe(
            run_spoiler_query(user_text, user_id=open_id, thread_id=f'feishu_{chat_id}'),
            AGENT_LOOP,
        )
        res = fut.result(timeout=240)

        send_card_to_chat(chat_id, build_spoiler_card_v2(res, user_text), fallback_text=res['reply'])
        log_entry = record_agent_run(user_text, res, status='success')
        print(
            f"[INFO] 完成[{log_entry['intent']}] {log_entry['target']} | "
            f"{res['trace']} | {log_entry['duration_sec']}s | ¥{log_entry['cost_rmb']}",
            flush=True,
        )
    except Exception as exc:
        record_agent_run(user_text, res, status='error', error_msg=str(exc))
        print(f'[ERR] 处理「{user_text}」异常: {repr(exc)}', flush=True)
        traceback.print_exc()
        send_text_to_chat(chat_id, f'❌ 处理过程遇到异常，请稍后重试：{type(exc).__name__}: {exc}')


def on_feishu_message(data: P2ImMessageReceiveV1) -> None:
    """飞书接收消息回调入口：幂等去重 → 0-Token 快捷指令拦截 → 后台线程解耦。"""
    msg = data.event.message
    msg_id, chat_id, msg_type = msg.message_id, msg.chat_id, msg.message_type
    open_id = data.event.sender.sender_id.open_id

    if msg_id in PROCESSED_MSG_IDS:
        return
    PROCESSED_MSG_IDS.add(msg_id)
    if len(PROCESSED_MSG_IDS) > 2000:
        PROCESSED_MSG_IDS.clear()

    if msg_type != 'text':
        send_text_to_chat(chat_id, '目前只支持发送文字（作品名、B 站链接或追问）哦～')
        return

    raw_text = str(json.loads(msg.content).get('text', '')).strip()
    clean_text = re.sub(r'@_user_\d+\s*', '', raw_text).strip()
    if not clean_text:
        return

    print(f'[IN] {open_id[:8]} | {clean_text}', flush=True)

    # 0-Token 快捷指令前置拦截
    if clean_text in ('/日志', '/统计', '日志', '工作日志'):
        send_text_to_chat(chat_id, format_log_summary_text(recent_n=5))
        return
    if clean_text in ('/历史', '历史', '戒断记录', '记录'):
        send_text_to_chat(chat_id, format_history_text(open_id))
        return
    if clean_text.lower() in ('/帮助', '帮助', '/help', 'help'):
        send_text_to_chat(
            chat_id,
            '🎬 剧情速览与劝退助手 · 用法：\n'
            '1. 发「作品名」（如：天不应 / 全球死考）→ 自动抓取最新全季剧情 + 毒舌差评劝退\n'
            '2. 发「B 站链接 / 手机分享短链」→ 30 秒压成三板块梗概\n'
            '3. 查完可直接追问细节，或发「一句话结局」换档\n'
            '4. 0-Token 快捷指令：/历史、/日志、/帮助',
        )
        return

    threading.Thread(
        target=_run_agent_in_background,
        args=(chat_id, open_id, clean_text),
        daemon=True,
    ).start()


# ================================================================
# 第 3 段：启动专职后台异步循环 + 飞书长连接主服务
# ================================================================
def _start_agent_loop() -> None:
    """启动唯一常驻后台事件循环，确保 bilibili_api / curl_cffi 永不报 Event loop is closed。"""
    global AGENT_LOOP
    ready = threading.Event()

    def _runner() -> None:
        global AGENT_LOOP
        AGENT_LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(AGENT_LOOP)
        ready.set()
        AGENT_LOOP.run_forever()

    threading.Thread(target=_runner, daemon=True).start()
    ready.wait(timeout=10)


def main() -> None:
    _start_agent_loop()
    event_handler = (
        lark.EventDispatcherHandler.builder('', '')
        .register_p2_im_message_receive_v1(on_feishu_message)
        .build()
    )
    ws_client = lark.ws.Client(
        app_id=CONFIG['FEISHU_APP_ID'],
        app_secret=CONFIG['FEISHU_APP_SECRET'],
        event_handler=event_handler,
        log_level=lark.LogLevel.INFO,
    )
    print('[INFO] 飞书机器人 WebSocket 长连接已启动（模块化生产版），等待接收消息...', flush=True)
    ws_client.start()


if __name__ == '__main__':
    main()
