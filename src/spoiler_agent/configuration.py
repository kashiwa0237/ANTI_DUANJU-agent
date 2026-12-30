"""全局配置中心、免国内代理设置、B 站防风控客户端与 DeepSeek 结构化调用封装。"""
from __future__ import annotations

import contextvars
import json
import os
import re
from datetime import datetime
from pathlib import Path

# 国内接口全部直连，启动时屏蔽本地代理环境变量干扰（解决 Windows 梯子连不上飞书）
for _k in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
    os.environ.pop(_k, None)
os.environ['NO_PROXY'] = '*'

from bilibili_api import Credential, request_settings, select_client
from dotenv import load_dotenv
from langchain_deepseek import ChatDeepSeek
from pydantic import BaseModel

# ---------- 1. 项目目录常量 ----------
PROJECT_ROOT  = Path(__file__).resolve().parents[2]
DATA_DIR      = PROJECT_ROOT / 'data'
LOGS_DIR      = PROJECT_ROOT / 'logs'
TMP_AUDIO_DIR = PROJECT_ROOT / 'tmp_audio'
for _d in (DATA_DIR, LOGS_DIR, TMP_AUDIO_DIR):
    _d.mkdir(parents=True, exist_ok=True)

ENV_FILE = PROJECT_ROOT / '.env'
if ENV_FILE.exists():
    load_dotenv(ENV_FILE, override=True, encoding='utf-8')


# ---------- 2. 全局配置读取与校验 ----------
CONFIG = {
    'DEEPSEEK_API_KEY':      os.getenv('DEEPSEEK_API_KEY', '').strip(),
    'DEEPSEEK_MODEL':        os.getenv('DEEPSEEK_MODEL', 'deepseek-chat').strip(),
    'LLM_TIMEOUT':           int(os.getenv('LLM_TIMEOUT', '30')),
    'LLM_MAX_RETRIES':       int(os.getenv('LLM_MAX_RETRIES', '1')),
    'BILI_SESSDATA':         os.getenv('BILI_SESSDATA', '').strip(),
    'BILI_JCT':              os.getenv('BILI_JCT', '').strip(),
    'BILI_BUVID3':           os.getenv('BILI_BUVID3', '').strip(),
    'MAX_VIDEO_MINUTES':     int(os.getenv('MAX_VIDEO_MINUTES', '55')),
    'SILICONFLOW_API_KEY':   os.getenv('SILICONFLOW_API_KEY', '').strip(),
    'ASR_MODEL':             'FunAudioLLM/SenseVoiceSmall',
    'BOCHA_API_KEY':         os.getenv('BOCHA_API_KEY', '').strip(),
    'FEISHU_APP_ID':         os.getenv('FEISHU_APP_ID', '').strip(),
    'FEISHU_APP_SECRET':     os.getenv('FEISHU_APP_SECRET', '').strip(),
    'DEFAULT_SPOILER_LEVEL': os.getenv('DEFAULT_SPOILER_LEVEL', 'full').strip().lower(),
    'DEFAULT_TONE':          os.getenv('DEFAULT_TONE', 'normal').strip().lower(),
    'CACHE_TTL_DAYS':        int(os.getenv('CACHE_TTL_DAYS', '30')),
}
if CONFIG['DEEPSEEK_API_KEY']:
    os.environ['DEEPSEEK_API_KEY'] = CONFIG['DEEPSEEK_API_KEY']

SPOILER_LEVELS = {'one_line': '一句话结局', 'key_twists': '关键反转', 'full': '完整事件流'}
TONES          = {'normal': '正常讲述', 'roast': '吐槽模式'}

# ---------- 3. 初始化 B 站防风控网络层与登录态 ----------
try:
    select_client('curl_cffi')
    request_settings.set('impersonate', 'chrome131')
except Exception:
    select_client('httpx')

bili_cred = Credential(
    sessdata=CONFIG['BILI_SESSDATA'],
    bili_jct=CONFIG['BILI_JCT'],
    buvid3=CONFIG['BILI_BUVID3'],
)

# ---------- 4. 并发隔离 Token 计费 + DeepSeek 原生 JSON 结构化封装 ----------
TOKEN_LOG_FILE = LOGS_DIR / 'token_usage.jsonl'
USAGE_VAR: contextvars.ContextVar[list[dict] | None] = contextvars.ContextVar('usage_list', default=None)


def record_usage(agent_name: str, raw_msg) -> None:
    """记录单次 LLM 调用的真实 Token 消耗与闲时人民币估算（支持并发隔离）。"""
    meta = getattr(raw_msg, 'usage_metadata', None) or {}
    in_tok, out_tok = int(meta.get('input_tokens', 0)), int(meta.get('output_tokens', 0))
    cost = round(in_tok / 1_000_000 * 1.0 + out_tok / 1_000_000 * 4.0, 5)
    entry = {
        'time': datetime.now().isoformat(timespec='seconds'),
        'agent': agent_name,
        'input_tokens': in_tok,
        'output_tokens': out_tok,
        'cost_rmb_offpeak': cost,
    }
    lst = USAGE_VAR.get()
    if lst is not None:
        lst.append(entry)
    with open(TOKEN_LOG_FILE, 'a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')


def get_llm(temperature: float = 0.1, max_tokens: int = 2500) -> ChatDeepSeek:
    """统一创建带超时与重试熔断的 DeepSeek 实例。"""
    return ChatDeepSeek(
        model=CONFIG['DEEPSEEK_MODEL'],
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=CONFIG['LLM_TIMEOUT'],
        max_retries=CONFIG['LLM_MAX_RETRIES'],
    )


async def call_structured(
    agent_name: str,
    schema: type[BaseModel],
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.1,
    max_tokens: int = 2500,
) -> BaseModel:
    """使用 DeepSeek 原生 json_object 模式输出强校验结构，校验失败自动自修 1 次。"""
    schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
    full_sys = f"{system_prompt}\n\n【强制 JSON 输出格式】只输出合法 JSON 对象，严格符合 Schema：\n{schema_json}"
    llm = get_llm(temperature, 4096 if max_tokens >= 2000 else max_tokens).bind(response_format={'type': 'json_object'})
    messages = [('system', full_sys), ('human', user_prompt)]
    last_err = ''
    for attempt in range(2):
        resp = await llm.ainvoke(messages)
        record_usage(agent_name if attempt == 0 else f'{agent_name}(自修)', resp)
        text = (resp.content or '').strip()
        if text.startswith('```'):
            text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text, flags=re.S).strip()
        try:
            return schema.model_validate_json(text)
        except Exception as e:
            last_err = f'{type(e).__name__}: {e}'
            messages = [
                ('system', full_sys), ('human', user_prompt), ('assistant', text),
                ('human', f'刚才输出的 JSON 校验未通过（{e}），请严格按 Schema 修复并只输出合法 JSON。'),
            ]
    raise ValueError(f'[{agent_name}] 结构化解析失败：{last_err}')
