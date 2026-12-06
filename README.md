<div align="center">

# naked-k-analysis · 价格行为终端

**把价格行为证据、交易计划、决策雷达与事件投递收进一个零依赖的本地终端。**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-2ea043?style=flat-square)](docs/ARCHITECTURE.md)
[![Tests](https://img.shields.io/badge/tests-358%20passing-1f883d?style=flat-square)](#验证与复验)
[![License](https://img.shields.io/badge/license-personal%20%26%20group%20exchange-6f42c1?style=flat-square)](LICENSE)

</div>

---

![价格行为终端 · 工作台实机](docs/screenshots/dashboard-terminal.png)

> 一个进程、一个 SQLite、一套原生 JS 工作台。左侧自选池、中部多周期图表与绘图、右侧研判/结构/计划/数据。数据不离开本机，LLM 与 QQ 都是可选外接。

---

## 目录

- [这是什么](#这是什么)
- [核心设计原则](#核心设计原则)
- [架构总览](#架构总览)
- [数据流：一根 K 线走完全程](#数据流一根-k-线走完全程)
- [工作台能力](#工作台能力)
- [交易计划状态机](#交易计划状态机)
- [决策雷达与事件机制](#决策雷达与事件机制)
- [LLM：能力边界与安全](#llm能力边界与安全)
- [策略工作台与研究门禁](#策略工作台与研究门禁)
- [QQ 投递与可靠性](#qq-投递与可靠性)
- [快速开始](#快速开始)
- [HTTP API](#http-api)
- [项目结构](#项目结构)
- [验证与复验](#验证与复验)
- [许可与署名](#许可与署名)

---

## 这是什么

`naked-k-analysis` 是一个面向**个人研究与团体交流**的价格行为终端。它把过去散落在脚本里的环节——行情获取、特征计算、结构研判、交易计划、事件雷达、模型解读、QQ 投递、结果评分——收敛到**同一套代码、同一个 SQLite** 中：

- **确定性优先**：能由规则计算的（方向、结构、关键位、计划价位、事件、置信度）绝不交给 LLM；模型只做叙述与受限建议。
- **状态即真相**：计划、事件、消息、结果都落库，可回放、可审计、可评分。
- **失败可降级**：模型不可用时走规则模板；行情源故障有备源；投递失败进 outbox 重试。
- **零第三方依赖**：Python 标准库 + SQLite；前端为原生 JavaScript 与本地图表库。

本版本为「终端升级 4」：新增深色/浅色/跟随设备三套外观、多周期同步与指标窗格、价格行为标注、历史补载与逐根回放、1M/5M/15M/4H 决策雷达、模型复核预算、QQ 事件队列、实际成交核对、策略工作台与含成本分段回测、LLM 规则草稿。

> 内部版本标识仍为 `2.4.0`（`revision=terminal-4`），因为本次为功能升级而非协议变更。研究门禁与样本外纪律不变。

---

## 核心设计原则

v2 cron 时代的复盘暴露过六个结构性问题：**单频 4h 响应慢、无状态导致重复推送、LLM 单点故障、无反馈校准、无健康监控、数据源单点**。当前架构围绕这六点重建：

| 原则 | 落地方式 |
|---|---|
| 确定性优先 | `nakedk/` 的纯函数计算方向/结构/置信度；LLM 只加叙述层 |
| 频率分层 | 检测高频（1m/5m）、分析中频（15m/4h）、推送低频且克制 |
| 状态即真相 | `beagle/` 用 SQLite 管理计划生命周期、事件、outbox、outcome |
| 失败可降级 | 模型超时→模板；主源故障→备源；投递失败→指数退避 |
| 推送克制 | 严重级别 + 去重 + 冷却 + 静默时段 + 全局限流 |
| 证据可验证 | 每条结论带数字与来源；回测/评分脚本可复现 |

---

## 架构总览

```mermaid
flowchart TB
  subgraph SRC["数据源层"]
    BIN["Binance 现货<br/>1m/5m/15m/1h/4h/1d"]
    ALT["Gate / KuCoin 备源"]
    YH["Yahoo Finance<br/>商品/海外指数"]
    SINA["新浪<br/>国内期货"]
  end

  subgraph CORE["确定性分析内核 · nakedk/ (54 模块)"]
    FETCH["fetch / http<br/>抓取 · 校验 · 备源"]
    FEAT["features / volume / derivs<br/>EMA · ADX · RSI · ATR · vol_z"]
    STRUCT["structure / always_in / legs<br/>趋势 · 状态 · 摆动 · 关键位"]
    PA["price_action / patterns_ext / signalbar<br/>价格行为证据"]
    MTF["multi / pattern_mtf / mtf<br/>多周期合成"]
    SCORE["score / signals / calibrate<br/>方向 · 置信 · 校准"]
  end

  subgraph APP["生命周期与投递 · beagle/ (17 模块)"]
    STORE[("SQLite<br/>plans · events · outbox<br/>outcomes · decisions")]
    ENGINE["engine / detect / compose<br/>计划生成 · 事件检测"]
    RADAR["decision / decision_worker<br/>多周期雷达 · 模型复核"]
    PUSH["push / review / score<br/>QQ 投递 · 评分 · 复盘"]
  end

  subgraph UI["工作台 · dashboard/"]
    SRV["server.py<br/>纯 stdlib HTTP"]
    JS["原生 JS 工作台<br/>图表 · 绘图 · 回放 · 研究"]
    LLMUI["LLM / 外观 / 策略面板"]
  end

  subgraph EXT["可选外接"]
    LLM["OpenAI 兼容 LLM<br/>DeepSeek / OpenAI / 本地"]
    QQ["OpenClaw qqbot<br/>或 SSH 网关"]
  end

  SRC --> FETCH --> FEAT --> STRUCT --> PA --> MTF --> SCORE
  CORE --> ENGINE --> STORE
  RADAR --> STORE
  JS <--> SRV
  SRV <--> SCORE
  SRV <--> STORE
  SRV --> LLMUI
  LLMUI --> LLM
  STORE --> PUSH --> QQ
  PUSH -.降级.-> STORE
```

**三层边界**：`nakedk/` 是无状态的确定性内核（同一输入必得同一输出）；`beagle/` 负责有状态生命周期与副作用；`dashboard/` 只是把前两者暴露给浏览器和可选外接服务。CLI 与网页共享同一套内核代码，不存在「网页一套算法、脚本另一套」的漂移。

---

## 数据流：一根 K 线走完全程

```mermaid
sequenceDiagram
  participant M as 行情源
  participant F as nakedk.fetch
  participant A as 确定性内核
  participant D as beagle.detect
  participant S as SQLite
  participant W as 决策工作台
  participant Q as QQ 队列

  M->>F: 收盘数据（1m/5m/15m/4h）
  F->>F: 校验/去重/备源切换
  F->>A: OHLCV 序列
  A->>A: 特征 → 结构 → 证据 → 多周期合成
  A-->>W: 方向/置信/关键位（研判面板）
  A->>D: 事件条件判定
  D->>S: 事件入队（幂等键 + 冷却）
  S->>W: 雷达列表/复核状态
  opt 启用模型复核
    W->>W: 预算检查 → LLM 叙述/草稿
    W->>S: 复核结果（不改规则结论）
  end
  S->>Q: 按严重级别/静默/限流投递
  Q-->>S: 投递回执（失败退避重试）
  S->>S: +4h/+24h 回填 outcome → 校准
```

关键约束：**1m/5m 只做检测不做长文**，4h 才做完整分析；模型队列有优先级、滚动预算、退避与过期；原始事件先入队、复核随后补充，避免等模型时丢失时效。

---

## 工作台能力

<details>
<summary><b>图表与标注</b>（点击展开）</summary>

- 周期按数据源能力显示：Binance 提供 1M/5M/15M/1h/4h/1d；主图支持蜡烛/空心/收盘线，线性/对数/百分比刻度。
- 副图支持 RSI、MACD、ATR% 与对照周期联动；十字线显示所指 K 线 OHLCV。
- 事件图层把收盘结构突破、方向反转确认、区间突破、假突破收回画在对应 K 线；摆点等右侧三根收盘才确认——图上位置按信号 K 线开盘时间，信号可知时间是该根收盘（避免未来函数）。
- 绘图支持摆动、支撑阻力、通道、供需区、FVG、订单块和计划价位，磁吸/撤销/按标的与周期保存。

</details>

<details>
<summary><b>研判、结构与计划</b></summary>

「研判」给出联合方向和各周期依据；「结构」跟随当前图表周期，展示趋势、量能、形态与关键位，点击关键位可标注到图上。默认分析 **4H + 15M**：周期方向冲突时合成为中性，只有一个周期有方向时显示「部分周期同向」。口径定义见 [指标口径](docs/TERMINAL-METRICS.md)。

</details>

<details>
<summary><b>外观、历史与回放</b></summary>

- 设置 → 外观：深色 / 浅色 / 跟随设备，立即作用于主图、副图、研判与研究面板，按浏览器保存。
- 历史页每次最多补载 450 根 Binance 已收盘 K 线（只增价格/成交量/计算型指标，不改自动计划）。
- BTC/ETH 逐根回放覆盖 2026-10-05 至 2026-11-02 UTC，1M–4H，每周期预留 60 根预热；策略逐笔可跳到信号时点。
- 主图/对照/指标按设备本地时区；回放定位与成交登记明确用 UTC。

</details>

![设置界面](docs/screenshots/settings-terminal.png)

| 视图 | 截图 |
|---|---|
| 手机端 | [mobile-terminal.png](docs/screenshots/mobile-terminal.png) |
| 参数设置 | [price-action-settings.png](docs/screenshots/price-action-settings.png) |
| 知识库 | [knowledge.png](docs/screenshots/knowledge.png) |

---

## 交易计划状态机

计划与事件、待发消息在**同一 SQLite 事务**中写入，避免状态与投递不一致。

```mermaid
stateDiagram-v2
  [*] --> armed: 满足入场条件
  armed --> triggered: 价格触及入场
  triggered --> confirmed: 再分析确认
  confirmed --> managing: 进入持有管理
  managing --> closed: 目标/止损/到期
  armed --> invalidated: 结构失效
  triggered --> invalidated
  confirmed --> invalidated
  managing --> invalidated
  closed --> [*]
  invalidated --> [*]
  managing --> expired: 超时
  expired --> [*]
```

所有生命周期事件（`armed / triggered / confirmed / tp1 / tp2 / stopped / invalidated / expired / state_change`）都进入推送白名单；紧急状态（止损/失效/触发/切换）显式标记 `urgent`，绕过静默时段。

---

## 决策雷达与事件机制

雷达默认关闭，可在「设置 → 决策雷达」启用监测与模型。它在网页服务内以后台线程运行，也可用 `python3 -m beagle.decision_worker` 独立运行（共用 `BEAGLE_DB` 与 `NK_SETTINGS`；独立运行时用 `NK_DASH_AUTOMATION=0` 启动网页避免双后台）。

| 周期 | 触发证据（确定性） |
|---|---|
| **1M** | 绝对收盘变动 ≥ 30 bp，且 ≥ 前 60 根归一化振幅中位数的 4 倍；需量比确认或达阈值 1.5 倍 |
| **5M** | 完整连续五根收盘分钟线；按前 12 根区间与波动缓冲识别突破与越界收回 |
| **15M** | 状态按位移/路径效率/振幅判定，连续两根同向才确认切换 |
| **4H** | 读取最近完成的 4H 背景，缺失时标注降级 |

每标的一根分钟收盘最多记录一个合并事件；相同方向/类别各有冷却。方向冲突时模型只能输出「观察」或「暂避」。行情缺口、陈旧、源端修订、限频分别有状态标识。普通事件默认每小时最多 4 个进 QQ 队列，突发波动走优先路径。若网关已收件但进程在记录成功前异常退出，重试可能重复——可用消息事件 ID 消重。

**成交复核**接受实际开平仓成交对（均价、数量、费用、UTC 时间，编号唯一），分别展示实际登记、规则模拟、模型复核时点模拟三套结果；模型对比只用等待确认且两个观察时点均可核验的事件。详见 [决策与策略工作台](docs/DECISION-WORKSTATION.md)。

---

## LLM：能力边界与安全

> 项目只使用 OpenAI 兼容的 `/chat/completions`，不引入 SDK。密钥只从环境变量或本机文件读取，**永不写进仓库**。

```mermaid
flowchart LR
  A[规则内核<br/>方向/价位/事件] -->|事实上下文| B{LLM 可选层}
  B -->|叙述| C[图表解读]
  B -->|草稿| D[策略 JSON 草稿]
  C --> E[事实校验]
  D --> F[字段/运算符/范围校验]
  E --> G[展示层]
  F --> G
  G -.不回写.-> A
```

**允许模型做**：自然语言解读、策略草稿、受限参数建议。
**不允许模型做**：直接决定方向、生成计划价位、跳过样本外门禁。

- 配置优先级：环境变量 > `NK_LLM_CONFIG` 文件 > `config/llm.local.json` > 内置默认。
- 面板可直接粘贴 Key，写入本机 `state/llm.key`（chmod 600），不回显、不写日志，保存后下一次请求立即生效。
- 支持 DeepSeek / OpenAI / DashScope / Moonshot 与本地 Ollama（`require_key=false`）。
- 新版本特性：`chart_commentary`（图表解读）与 `guarded_param_tuning`（受约束参数建议）；独立引擎可显式开启建议自动应用，默认关闭。
- 自检：`python3 scripts/llm_check.py --ping`（真实请求，消耗极少 token，不打印 key）。

详见 [LLM 配置](docs/LLM.md)。

---

## 策略工作台与研究门禁

「研究验证 → 策略工作台」提供结构突破、假突破收回、均线动量三种模板，可手写 JSON 或让 LLM 生成草稿。服务端校验字段、运算符和范围；同方向条件为 AND。先看前 14 天，再核对后 14 天——**用后半段调参时该段视为开发样本**。每标的同时模拟一笔，收盘形成信号后下一分钟开盘，计入止损跳空、同根先止损与往返成本。策略与草稿**只进入研究通道**，不接入自动计划门禁。

![价格行为研究](docs/screenshots/price-action-research.png)

**样本外纪律（不粉饰结果）**：滚动选择在 12 bp 下累计 −0.22%（原规则 −3.65%），20 bp 下 −1.31%；快照后独立复核中候选虽短区间占优但与长期历史分化，**未通过晋级条件**，因此保留为影子观察，不晋升为门禁。v2.3.0 的时空体系同样因 test 段被多次使用、不构成干净样本外验证而停留在描述层，门禁仍以 v22 champion 为准。详见 [价格行为研究](docs/PRICE-ACTION-RESEARCH.md)、[时空分析](docs/SPACETIME.md)、[回测档案](docs/BACKTEST.md)。

---

## QQ 投递与可靠性

在「设置 → 引擎与 QQ」选择群目标、投递事件与静默窗口，默认关闭投递。可用本机 OpenClaw qqbot 或 SSH 网关；配置见 [OpenClaw 网关](docs/SERVER-OPENCLAW.md)。

| 故障 | 降级路径 |
|---|---|
| LLM 402 / 超时 / 限流 | 用确定性模板生成，标注「降级模式」 |
| 主行情源失败 | 切备源；仍失败 → 运维事件 |
| 推送失败 | 指数退避重试 → outbox，次日汇总 |
| 进程崩溃 | systemd `Restart=always`；heartbeat 心跳表 |
| 重复推送 | 事件幂等键 + 唯一约束 + 消息 ID 消重 |

推送治理：严重级别路由（P0 群+私聊 / P1 群 / P2 仅汇总）、去重冷却（P0 60m / P1 120m / P2 360m）、静默 23:00–08:00 只推 P0、全局 ≤6 条/小时且 ≤20 条/天、5 分钟内同标的多个 P1 合并。

---

## 快速开始

```sh
# Python 3.10+，无需 pip 安装依赖
python3 dashboard/server.py
# 打开 http://127.0.0.1:8080/
```

Windows 用 `py -3 dashboard/server.py`。首次启动创建本机数据库与运行状态。

**远程部署**（本机以外访问）：设置 `NK_DASH_HOST=0.0.0.0` 与 `NK_DASH_TOKEN`，由 HTTPS 反向代理对外；把 SQLite、`state/`、密钥挂载到持久目录。浏览器可用 `/?token=…` 登录，API 支持 `Authorization: Bearer …`。systemd 模板见 `deploy/nakedk-dashboard.service`，一键部署 `bash bootstrap.sh`（`--dry-run` 可预览），路径权威清单见 [deploy/INVENTORY.md](deploy/INVENTORY.md)，维护与回滚见 [MAINTENANCE.md](MAINTENANCE.md)。

| 环境变量 | 用途 |
|---|---|
| `PORT` · `NK_DASH_HOST` · `NK_DASH_TOKEN` · `NK_DASH_CORS_ORIGINS` | 网络与授权 |
| `BEAGLE_DB` · `NK_SETTINGS` · `NK_SYMBOL_PROFILES` | SQLite、系统设置、标的参数 |
| `NK_DASH_AUTOMATION` · `NK_RESEARCH_GATE` · `NK_SPACETIME` | 后台循环、可选门禁、时空描述 |
| `NK_LLM_BASE` · `NK_LLM_MODEL` · `NK_LLM_KEY_FILE` · `NK_LLM_CONFIG` | 数据与可选模型 |
| `BEAGLE_QQ_TARGET` · `BEAGLE_PUSH_SSH` | QQ 目标与网关 |

---

## HTTP API

| 路由 | 用途 |
|---|---|
| `GET /api/ping` · `/api/health` · `/api/metrics` | 存活探针（无鉴权）、引擎与队列状态、Prometheus 指标 |
| `GET /api/universe` · `/api/overview` · `/api/symbol` | 标的池、批量概览、完整分析 |
| `GET /api/chart?symbol=BTCUSDT&interval=1h` | 单周期图表，使用同一特征/几何算法，不创建计划 |
| `GET /api/chart/history` · `/api/chart/replay` | 历史补载、逐根回放 |
| `GET /api/decision` · `/api/decision/review` · `POST /api/decision/fills` | 决策事件、复核汇总、实际成交登记 |
| `GET /api/research` · `/api/research/walk-forward` · `/api/research/strategy` | 趋势审计、滚动报告、策略回测 |
| `GET /api/price-action` | 研究配置、影子观察与分组统计 |
| `POST /api/analyze` · `/api/plan/action` | 重新分析、计划动作 |
| `GET /api/plans` · `/api/events` · `/api/knowledge` | 计划、事件、知识库 |
| `GET/POST /api/settings` · `/api/symbol-params` | 系统设置、标的参数与回滚 |
| `GET /api/llm/status` · `POST /api/llm/key` · `/api/llm/annotate` · `/api/llm/strategy-draft` | 模型配置、解读、策略草稿 |
| `GET/POST /api/drawings` · `GET /api/stream` | 绘图持久化与 SSE |

仅 `/api/ping` 与静态资源可匿名访问；其余在配置 token 后需鉴权。SSE 断开后页面以 25 秒轮询补充。

---

## 项目结构

```text
naked-k-analysis/
├── dashboard/        # 纯 stdlib HTTP 入口 + 原生 JS 工作台 + 本地图表库
│   ├── server.py     # 路由/鉴权/SSE/静态资源
│   └── app/          # main / chart / drawing / decision / strategy / appearance ...
├── nakedk/           # 54 个确定性分析模块（无状态、共享给 CLI 与网页）
│   ├── fetch.py http.py features.py structure.py ...
│   ├── price_action.py pattern_mtf.py mtf.py signals.py score.py
│   └── strategy_lab.py llm.py spacetime.py research_gate.py
├── beagle/           # 17 个生命周期模块（有状态）
│   ├── engine.py detect.py compose.py store.py
│   ├── decision.py decision_worker.py push.py review.py score.py
├── knowledge/        # 21 篇价格行为知识文档（研判提示词来源）
├── prompts/          # 代理路由模板
├── research/         # 冻结快照、验证脚本、报告（含哈希清单）
├── deploy/           # systemd 单元、部署清单、回滚脚本
├── scripts/          # 自检与维护脚本（llm_check / knowledge_coverage ...）
└── tests/            # 61 个测试文件，358 个用例
```

---

## 验证与复验

```sh
python3 -m unittest discover -s tests     # 358 用例
python3 scripts/knowledge_coverage.py     # 知识库覆盖审计
python3 research/audit_direction.py       # 方向审计
python3 research/verify_result.py         # 结果复验
python3 research/verify_result.py --legacy-path --output /tmp/nka-legacy.json
python3 scripts/llm_check.py --ping       # LLM 连通（消耗极少 token）
make test                                  # 等价入口
```

冻结源文件与 SHA-256 清单在 `research/data/`。全部脚本不依赖第三方库，可在离线环境复验。当前 `python3 -m unittest discover -s tests` 为 **358 通过 / 0 失败**。

---

## 许可与署名

个人非商业使用及团体交流许可，详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE.md)。源码水印登记见 [WATERMARK.md](WATERMARK.md)——水印是可追溯标记，不是防复制技术；移除标记违反许可。

[变更记录](CHANGELOG.md) · [架构推导（历史文档）](docs/ARCHITECTURE.md) · [维护说明](MAINTENANCE.md) · [第三方许可](NOTICE.md)
