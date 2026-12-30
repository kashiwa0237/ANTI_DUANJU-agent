# ANTI_DUANJU-agent 🎬

> **用 30 秒看穿整部短剧/漫剧的最新全季剧情与全网差评，从源头「剧透戒断」沉迷刷剧。**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-1C3C3C)](https://github.com/langchain-ai/langgraph)
[![DeepSeek](https://img.shields.io/badge/LLM-DeepSeek-4D6BFE)](https://www.deepseek.com/)
[![Feishu Bot](https://img.shields.io/badge/Frontend-Feishu%20WebSocket-00D6B9)](https://open.feishu.cn/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)

---

## 💡 解决什么痛点？

刷红果短剧、AI 漫剧或网文改编剧时，最让人欲罢不能、浪费数小时的往往不是画面本身，而是**「蔡格尼克效应（悬念钩子）」**——每一集结尾卡在反转点，让人非得一口气刷完后续才能停下来。

**ANTI_DUANJU-agent** 通过**「极速剧透 + 套路拆解 + 注水预警 + 全网毒舌差评劝退」**四维组合拳，把动辄几小时甚至十几小时的多季短剧/漫剧，压缩成飞书手机/电脑双端一张 **30 秒可读完的三板块精简卡片**，让你瞬间消除好奇心、看清套路、果断下头：

- **只发作品名或 B 站链接**：支持直接发剧名（如 `天不应`、`全球死考`），也支持发 B 站网页链接 / 手机 `b23.tv` 分享短链。
- **自动追到最新一季**：三路融合检索 B 站（精剪解说 + 直接搜综合 + 最新发布排序），自动识别自带官方 AI 字幕的多分 P 全季合集，优先覆盖最新更新季与结局，拒绝过时老安利视频。
- **极低成本零硬件门槛**：优先 0 元直读 B 站官方 CC/AI 字幕；无字幕短解说自动拉取最低码率 `.m4a` 纯音轨交云端免费 ASR（`SenseVoiceSmall`）转写，无需本地 GPU 与 FFmpeg，单次全流程成本仅 **¥0.02～¥0.04 元**。
- **多轮记忆追问与快捷指令**：支持直接追问人物结局、发「一句话结局」秒切档位，内置 `/历史`、`/日志`、`/帮助` 等 0-Token 快捷指令。
- **零公网端口 7×24 运行**：基于飞书官方 WebSocket 长连接，无需域名与公网入站端口，2 核 2G 轻量云服务器即可稳定常驻。

---

## 🏗️ Multi-Agent 编排架构与流程图

本项目基于 **LangGraph** 构建 12 节点混合多智能体状态图，结合**入口 0-Token 快慢分流**、**SQLite 双层缓存捷径**、**多季 Map-Reduce 因果缝合**以及**三路并行 Fan-out / Fan-in**，兼顾低延迟、抗幻觉与极低 Token 成本：

```mermaid
flowchart TD
    User["📱 飞书手机 / 电脑端发送消息"] --> Bot["feishu_bot.py<br/>WebSocket 长连接 + 幂等去重"]
    Bot --> Cmd{"0-Token 快捷指令?<br/>/历史 /日志 /帮助"}
    Cmd -- "是" --> QuickReply["⚡ 0-Token 直接回复看板/历史"]
    Cmd -- "否" --> Intent["① 意图识别节点 node_intent<br/>纯剧名/B站链接 0-Token 直判"]

    Intent -- "new_query" --> Select["② 选片排序 Agent<br/>三路搜片 + 字幕探针 + 最新季优先"]
    Intent -- "follow_up" --> Followup["⑨ 记忆追问 Agent<br/>读 SQLite session_memory 秒回"]
    Intent -- "switch_mode" --> Narrate["⑧ 汇聚排版节点 node_narrate<br/>写缓存/会话记忆 + 三板块渲染"]
    Intent -- "chat" --> NotFound["⑩ 引导 / 拒答节点"]

    Select -- "未找到靠谱视频" --> NotFound
    Select -- "选中 1~3 条 BV" --> Cache{"③ 梗概缓存命中?"}
    Cache -- "命中 ⚡" --> Narrate
    Cache -- "未命中" --> Fetch["④ 多源素材采集节点<br/>多分P官方字幕 / 免费云端 ASR + 热评"]

    Fetch --> Compile["⑤ 事件流总编 Agent<br/>单篇精读 或 多季 Map-Reduce 因果缝合"]
    Compile --> Dispatch["⑥ 并发中转节点 node_dispatch"]

    Dispatch --> Tropes["⑦a 套路拆解 Agent<br/>标准词表标签 + 跨剧历史计数"]
    Dispatch --> Reviews["⑦b 毒舌差评劝退 Agent<br/>B站热评 + 吐槽视频 + 博查全网差评"]
    Dispatch --> Filler["⑦c 注水指数计算<br/>0-Token 确定性公式"]

    Tropes --> Narrate
    Reviews --> Narrate
    Filler --> Narrate

    Narrate --> Card["🎴 飞书 Card Schema 2.0 卡片推送<br/>三板块报告 + 耗时/Token/费用标签"]
    Followup --> Card
    NotFound --> Card
```

### 核心输出三板块结构

1. **一、📌 剧情速览与主线脉络**：一句话剧透最新结局 + 4～5 个去重核心阶段（主角干了什么 → 获得了什么 → 经历了什么 → 结果，无视频时间戳干扰）+ 核心人物去向（一行一角色）。
2. **二、🎭 套路拆解与水分预警**：标准化套路词表标签 + SQLite 个人历史同套路复发统计 + 一针见血点评 + 0-Token 注水指数诊断。
3. **三、💣 真实口碑与毒舌劝退**：汇总 B 站高赞热评、吐槽向视频及博查跨平台（豆瓣/知乎/贴吧等）真实评价，附带来源标注与毒舌劝退结语。

---

## 📁 项目目录结构

```text
ANTI_DUANJU-agent/
├── feishu_bot.py                 # 飞书 WebSocket 长连接入口、Card 2.0 卡片渲染与后台常驻事件循环
├── langgraph.json                # LangGraph 标准状态图配置
├── requirements.txt              # 精简生产依赖清单
├── .env.example                  # 环境变量配置模板（全留空，安全入库）
├── .gitignore                    # 排除 .env、本地缓存、日志、虚拟环境等敏感与运行时文件
├── LICENSE                       # MIT 开源协议
└── src/
    └── spoiler_agent/
        ├── __init__.py           # 包导出入口
        ├── configuration.py      # 配置加载、免国内代理直连、B站 curl_cffi 初始化与 DeepSeek 原生 JSON 封装
        ├── state.py              # LangGraph 并发安全 State 归约器与全部 Agent 的 Pydantic Schema
        ├── tools.py              # SQLite 四表持久化、三路搜片、多分P字幕抓取、均匀采样、云端 ASR 与博查检索
        ├── nodes.py              # 12 个多智能体节点实现与 0-Token 确定性三板块排版器
        ├── graph.py              # StateGraph 条件路由、Fan-out/Fan-in 编排与并发隔离计费入口
        └── logger.py             # JSONL AgentOps 运行日志记录与 `/日志` 统计看板
```

---

## 📊 实测性能与成本参考

| 场景类型 | 代表任务 | 端到端耗时 | Token 消耗 | 闲时估算成本 |
| :--- | :--- | :---: | :---: | :---: |
| 精剪多季解说（首次） | 3 条视频串联（约 67 分钟） | ~26s | ~27,800 | **¥0.037** |
| 超长全季正片（首次） | 1-3 季 3P 合集（约 13 小时官方字幕） | ~93s | ~24,400 | **¥0.030** |
| 二次命中缓存 | 同作品再次查询 | ~4s | ~2,200 | **¥0.003** |
| 多轮剧情追问 / 换档 | 追问人物死法 / 切「一句话结局」 | 1～3s | 500～2,100 | **¥0.001～0.002** |
| 快捷指令 | `/历史`、`/日志`、`/帮助` | <0.2s | **0** | **¥0** |

---

## 🚀 快速部署指南

### 1. 准备环境变量

克隆仓库后，复制 `.env.example` 为 `.env` 并填入你自己的凭证：

```bash
cp .env.example .env
chmod 600 .env
```

必填凭证说明（均提供免费或极低价个人额度）：
- `DEEPSEEK_API_KEY`：DeepSeek API 密钥（核心推理与结构化输出）
- `BILI_SESSDATA` / `BILI_JCT` / `BILI_BUVID3`：B 站网页端登录 Cookie（用于拉取官方字幕与热评）
- `SILICONFLOW_API_KEY`：硅基流动 API 密钥（调用免费 `FunAudioLLM/SenseVoiceSmall` 做无字幕音轨兜底转写）
- `FEISHU_APP_ID` / `FEISHU_APP_SECRET`：飞书自建应用凭证（需在飞书开放平台开启「机器人」能力、订阅 `im.message.receive_v1` 并选择「使用长连接接收事件」）
- `BOCHA_API_KEY`（可选）：博查联网搜索密钥（用于补充豆瓣/知乎/贴吧等站外真实差评）

### 2. 本地运行测试

```bash
python3 -m venv .venv
# Linux / macOS
.venv/bin/pip install -r requirements.txt
.venv/bin/python -X utf8 -u feishu_bot.py

# Windows PowerShell
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -X utf8 -u feishu_bot.py
```

### 3. 轻量云服务器（Ubuntu）7×24 守护上线

安装依赖并完成 `.env` 配置（`chmod 600 .env`）后，注册 `systemd` 守护服务即可实现断线自动重连、崩溃自动拉起与开机自启：

```bash
sudo tee /etc/systemd/system/anti-duanju-bot.service > /dev/null <<EOF
[Unit]
Description=ANTI_DUANJU Multi-Agent Feishu Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$(whoami)
WorkingDirectory=$HOME/ANTI_DUANJU-agent
ExecStart=$HOME/ANTI_DUANJU-agent/.venv/bin/python -X utf8 -u $HOME/ANTI_DUANJU-agent/feishu_bot.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONUTF8=1

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now anti-duanju-bot
sudo systemctl status anti-duanju-bot --no-pager
```

> ⚠️ **单端唯一在线原则**：同一飞书机器人 App ID 在云端上线后，请务必关闭本地测试进程，避免长连接双端抢收消息。

---

## 🔒 隐私与免责声明

- 本仓库代码严格遵循**代码与密钥物理分离**原则，不包含任何 API Key、Cookie、数据库缓存或个人路径信息。
- 本项目仅供个人学习 AI Multi-Agent 编排技术与日常防沉迷辅助使用，请合理控制请求频率并遵守各平台服务条款。

## 📄 License

本项目基于 [MIT License](./LICENSE) 开源。
