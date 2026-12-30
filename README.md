# ANTI_DUANJU-agent 🎬

> **专治「再看一集就睡，结果刷到凌晨两点」——给飞书发个剧名，30 秒把全季结局剧透干净，顺便用全网差评帮你一秒下头。**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Multi--Agent-1C3C3C)](https://github.com/langchain-ai/langgraph)
[![DeepSeek](https://img.shields.io/badge/LLM-DeepSeek-4D6BFE)](https://www.deepseek.com/)
[![Feishu Bot](https://img.shields.io/badge/Feishu-WebSocket-00D6B9)](https://open.feishu.cn/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)

---

## 🚬 为什么要做这个东西？

你肯定经历过这种折磨：
晚上 11 点刷红果短剧或 B 站 AI 漫剧，本来想着看个两分钟就睡，结果越看越上头——**其实心里明知道剧情挺水的，但每一集都卡在反转点上，不把后面看完浑身难受，硬生生熬到半夜两点。**

既然戒不掉好奇心，不如**用魔法打败魔法**：
打开飞书，把剧名甩给这个机器人。它会自己去 B 站翻出最新一季的解说或全集字幕，**30 秒给你端上一份「极速剧透 + 套路拆穿 + 毒舌差评」三件套**：

- **把结局直接甩脸上**：主角从开局到最新一季干了什么、拿到什么外挂、谁领了盒饭、最后怎么收场，4~5 段大白话讲透，好奇心当场清零。
- **专治「换皮爽剧」**：自动给剧情贴套路标签，顺便翻翻你的历史账本——*“兄弟，这套「队友祭天 + 幕后养神」的套路你这个月已经上过 3 次当了。”*
- **真实差评泼冷水**：把 B 站高赞吐槽、豆瓣/知乎/贴吧的真实避雷贴全扒过来，帮你清醒下头。
- **还能接着唠**：看完觉得哪个配角死得蹊跷，直接追问就行；嫌长就回一句「一句话结局」，1 秒缩成一句话。

---

## 🕹️ 平时怎么用？

在手机或电脑飞书里直接跟机器人发消息就行：

- 发剧名：`天不应`、`全球死考` → 自动搜到最新一季（支持精剪解说，也支持直接啃 1-3 季全集官方字幕）
- 发链接：把 B 站网页链接或手机分享的 `b23.tv` 短链直接丢进去 → 30 秒榨干核心剧情
- 接着追问：`xxx 最后怎么死的？` / `一句话结局` → 记住上下文秒回
- 几个零花钱快捷命令：`/历史`（看自己戒了多少部剧）、`/日志`（看耗时和花了多少钱）、`/帮助`

---

## 🧠 发一句剧名后，背后发生了什么？

整个机器人基于 **LangGraph** 搭了 12 个节点，能不花钱（0 Token）解决的事绝不劳烦大模型，该并发干的活全放一块同时跑：

```mermaid
flowchart TD
    User["📱 飞书发剧名 / B站链接"] --> Bot["feishu_bot.py<br/>WebSocket 长连接 + 去重"]
    Bot --> Cmd{"快捷指令?<br/>/历史 /日志 /帮助"}
    Cmd -- "是" --> Quick["⚡ 0 Token 直接回"]
    Cmd -- "否" --> Intent["① 意图分流 node_intent<br/>纯剧名/链接直接放行，不瞎猜"]

    Intent -- "查新剧" --> Select["② 选片老司机 Agent<br/>三路搜片 + 字幕探针，专挑最新一季"]
    Intent -- "追问细节" --> Followup["⑨ 记忆追问 Agent<br/>翻 SQLite 记忆 1~3 秒速答"]
    Intent -- "换档位" --> Narrate["⑧ 汇总排版 node_narrate"]
    Intent -- "闲聊" --> NotFound["⑩ 友好引导"]

    Select -- "没找到靠谱片" --> NotFound
    Select -- "锁定 1~3 个 BV" --> Cache{"③ 之前查过吗?"}
    Cache -- "命中缓存 ⚡" --> Narrate
    Cache -- "没查过" --> Fetch["④ 素材采集节点<br/>优先白嫖官方字幕 / 无字幕才走免费云端转写"]

    Fetch --> Compile["⑤ 剧情总编 Agent<br/>多季 Map-Reduce 缝合，去水去时间戳"]
    Compile --> Dispatch["⑥ 并发中转站"]

    Dispatch --> Tropes["⑦a 套路拆解 Agent<br/>贴标签 + 翻你的历史账本"]
    Dispatch --> Reviews["⑦b 毒舌差评 Agent<br/>B站热评 + 吐槽视频 + 站外差评"]
    Dispatch --> Filler["⑦c 注水指数<br/>纯代码公式算分，不花 Token"]

    Tropes --> Narrate
    Reviews --> Narrate
    Filler --> Narrate

    Narrate --> Card["🎴 推送飞书卡片<br/>三板块正文 + 耗时/Token/费用"]
    Followup --> Card
    NotFound --> Card
```

### 几个比较省心的设计巧思
1. **不买显卡、不装 FFmpeg**：优先 0 元直读 B 站自带的 CC/AI 字幕；遇到没字幕的短解说，只下最低码率的 `.m4a` 纯音轨扔给硅基流动免费 `SenseVoiceSmall` 转写，转完立刻删临时文件，2 核 2G 轻量云都能轻松跑。
2. **不被老视频糊弄**：三路搜片（精剪解说 + 直接搜综合 + 最新发布排序）+ 0.2 秒官方字幕探针。哪怕某部剧没人做短解说，只要 B 站上有自带字幕的最新 1-3 季全集，也能直接抓多 P 字幕均匀采样读到最新一季，把「2025最值得一看」这种老安利视频统统踢掉。
3. **不丢记忆也不崩线程**：没用跨线程容易抽风的 `AsyncSqliteSaver`，直接用轻量 SQLite 四张表存缓存、套路历史和会话记忆，服务器重启都记得你刚聊的是哪部剧。

---

## 💰 跑起来贵不贵？慢不慢？

全靠实测说话（DeepSeek 闲时估算）：

| 你发了啥 | 大概要等多久 | 消耗 Token | 花了多少钱 |
| :--- | :---: | :---: | :---: |
| 查一部多季精剪解说（首次） | ~26 秒 | ~27,800 | **¥0.037** |
| 查一部 13 小时 1-3 季全集正片（首次） | ~93 秒 | ~24,400 | **¥0.030** |
| 查过的剧再查一次（命中缓存） | ~4 秒 | ~2,200 | **¥0.003** |
| 追问人物结局 / 切「一句话结局」 | 1～3 秒 | 500～2,100 | **¥0.001～0.002** |
| `/历史` `/日志` `/帮助` | 秒回 | **0** | **¥0** |

一句话总结：**花 3 分钱，省下熬夜刷剧的两三个小时，血赚。**

---

## 📁 仓库里都放了啥？

```text
ANTI_DUANJU-agent/
├── feishu_bot.py                 # 飞书 WebSocket 入口 + Card 2.0 卡片 + 后台常驻事件循环
├── langgraph.json                # LangGraph 标准配置
├── requirements.txt              # 依赖清单
├── .env.example                  # 环境变量空模板（照着填自己的就行）
├── .gitignore                    # 防止把密钥、缓存、日志误传上去
├── LICENSE                       # MIT 协议
└── src/
    └── spoiler_agent/
        ├── configuration.py      # 读配置、屏蔽本地代理干扰、B站防风控、DeepSeek 强 JSON 封装
        ├── state.py              # LangGraph 共享状态 + 带完整中文约束的 Pydantic 模型
        ├── tools.py              # SQLite 四表、三路搜片、多分P字幕抓取、均匀采样、云端 ASR、博查差评
        ├── nodes.py              # 12 个节点具体干活的地方 + 三板块排版器
        ├── graph.py              # 把 12 个节点串成状态图 + 并发隔离记账
        └── logger.py             # 记账本，给 /日志 看板供数
```

---

## 🚀 怎么自己搭一个？

### 1. 填好你自己的 `.env`

```bash
git clone https://github.com/kashiwa0237/ANTI_DUANJU-agent.git
cd ANTI_DUANJU-agent
cp .env.example .env
chmod 600 .env
```

打开 `.env` 填上这几项（个人额度都免费或极便宜）：
- `DEEPSEEK_API_KEY`：DeepSeek 的 Key
- `BILI_SESSDATA` / `BILI_JCT` / `BILI_BUVID3`：浏览器登录 B 站后从 Cookie 复制（只用来读字幕和热评）
- `SILICONFLOW_API_KEY`：硅基流动 Key（用来白嫖免费 `SenseVoiceSmall` 语音转写兜底）
- `FEISHU_APP_ID` / `FEISHU_APP_SECRET`：飞书自建应用凭证（记得开启机器人、订阅 `im.message.receive_v1` 并选「长连接接收事件」，不用买域名也不用开公网端口）
- `BOCHA_API_KEY`（可选）：博查联网搜索 Key，填了能顺便挖豆瓣/知乎/贴吧差评

### 2. 本地跑起来试试

```bash
python3 -m venv .venv
# Linux / macOS
.venv/bin/pip install -r requirements.txt
.venv/bin/python -X utf8 -u feishu_bot.py

# Windows PowerShell
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -X utf8 -u feishu_bot.py
```

### 3. 丢到轻量云服务器 7×24 挂着（Ubuntu）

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

> ⚠️ **别两边同时开**：云端跑起来之后，记得把你本地电脑上的测试进程关掉，不然同一个飞书机器人两边同时在线会互相抢消息。

---

## 📄 License

[MIT License](./LICENSE) — 随便拿去改，欢迎用来戒掉一切让你熬夜的上头短剧。
