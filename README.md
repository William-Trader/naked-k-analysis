# naked-k-analysis · 价格行为终端

基于 William-Trader v2.4.0 的原项目升级。自选标的、K 线、价格行为证据、交易计划和 QQ 投递共享原分析引擎与 SQLite。Python 3.10+，无需安装第三方 Python 依赖。个人非商业使用及团体交流许可适用，见 [LICENSE](LICENSE)。

![价格行为终端实机截图](docs/screenshots/dashboard-terminal.png)

## 运行

解压后在项目根目录执行：

```sh
python3 dashboard/server.py
```

在浏览器打开 `http://127.0.0.1:8080/`。Windows 可用 `py -3 dashboard/server.py`。首次启动会创建本机数据库与运行状态。设置、部署及迁移见 [MAINTENANCE.md](MAINTENANCE.md) 和 [部署说明](deploy/INVENTORY.md)。

## 工作台

| 功能 | 使用方式 |
|---|---|
| 自选与行情 | 通过标的池启用 Binance 加密、Yahoo Finance 商品与海外指数、以及新浪国内期货。默认 BTC/ETH，支持的周期按数据源显示。 |
| K 线 | 15m / 30m / 1h / 4h / 1d 按数据源切换；图表周期独立于分析引擎。十字线显示所指 K 线的 OHLCV，图层独立控制，可展开并导出 PNG。 |
| 价格行为 | 「研判」显示联合方向和各周期依据，「结构」跟随当前图表周期，展示趋势、量能、形态和关键位。点击关键位可标记到图上。 |
| 标注与绘图 | 原 Lightweight Charts 与 Canvas 上叠加摆动、支撑阻力、通道、供需区、FVG、订单块和计划价位。已有绘图、磁吸、撤销与按标的和周期保存均保留。 |
| 计划 | `armed → triggered → confirmed → managing → closed`，另有作废和过期。到价后重新分析并确认。计划、事件和待发消息使用同一 SQLite 事务。 |
| 设置 | 市场、分析周期、引擎和 QQ、模型连接以及标的参数分区。支持草稿、字段校验、写入反馈、QQ 队列诊断及参数回滚。 |
| 研究验证 | 查看滚动样本外、趋势审计、成本压力、逐笔成交与分组影子记录。 |

默认分析 **4H + 15M**。周期方向冲突时合成结果为中性；只有一个周期有方向时，面板显示「部分周期同向」。周期、质量分和趋势分的定义见 [指标口径](docs/TERMINAL-METRICS.md)。

[查看手机端](docs/screenshots/mobile-terminal.png) · [查看设置界面](docs/screenshots/settings-terminal.png)

## 滚动价格行为研究

回踩、突破、假突破三类结构可在原终端「结构」中复核。研究验证页内置八折样本外净值、选参理由、交易账本、SOL/BNB 迁移验证与快照后复核。12 bp 时滚动选择累计 **−0.22%**，原规则约 **−3.65%**；20 bp 时滚动选择约 **−1.31%**。最后一轮验收未晋级，研究配置可保存为影子观察。算法、参数和复现方法见 [价格行为研究](docs/PRICE-ACTION-RESEARCH.md)。

## 研究结果

两段数据均可在终端「研究验证」中查看。方向命中以相邻 4H 收盘方向计，净收益按下一根 4H K 线所覆盖的首根 1H 开盘到第四根 1H 收盘模拟，采用 **12 bp 往返成本**。

| 窗口 | 规则 | 方向命中 | 覆盖 | 模拟笔数 | 平均每笔净收益 |
|---|---|---:|---:|---:|---:|
| 历史留出段 | 原价格行为信号 | 55.90% | 7.75% | 162 | +0.0336% |
| 历史留出段 | 对称趋势分 65/35 候选 | 47.00% | 46.22% | 966 | −0.1391% |
| 快照后独立复核 | 原价格行为信号 | 50.00% | 10.71% | 30 | −0.0072% |
| 快照后独立复核 | 对称趋势分 65/35 候选 | 57.14% | 57.50% | 161 | +0.3238% |

候选在短区间与长期历史窗口的表现分化，未通过晋级条件，因此没有接入自动计划门禁。原价格行为信号在历史留出段的平均净收益从 12 bp 下的 +0.0336% 降到 20 bp 下的 −0.0464%。上述是固定时段模型，不代表实际执行结果或投资业绩。

趋势审计与逐小时止损回测是两套独立实验，分别见 [趋势审计](research/results/trend_audit_v1.json)、[逐小时回测复核](research/results/verification_causal.json) 和 [上游回测档案](docs/BACKTEST.md)。冻结源文件及 SHA-256 清单放在 `research/data/`。

```sh
python3 -m unittest discover -s tests
python3 scripts/knowledge_coverage.py
python3 research/audit_direction.py
python3 research/verify_result.py
python3 research/verify_result.py --legacy-path --output /tmp/nka-legacy.json
```

## 决策雷达与量化工作台

本版增加分钟事件雷达、事件驱动的模型复核、QQ 优先投递、已确认价格行为标注、图表回放和策略工作台。支持 JSON 规则与 LLM 策略草稿。策略在冻结分钟数据上分段回测，逐笔结果可回到主图。部署、协议、回放及成交核对见 [决策与策略工作台](docs/DECISION-WORKSTATION.md)。

## QQ 与模型

- **QQ**　在「设置 → 引擎与 QQ」选择一个群目标、要投递的事件和静默窗口。默认关闭投递。可使用本机 OpenClaw qqbot 或现有 SSH 网关。静默延后、失败退避和优先级由持久化队列管理。配置说明见 [OpenClaw 网关](docs/SERVER-OPENCLAW.md)。
- **LLM**　在「设置 → 模型连接」填写密钥，或用环境变量接入 OpenAI 兼容服务。模型可以生成解读和参数建议，计划价位由确定性规则计算。参数建议有样本和数值约束。独立引擎可显式开启建议自动应用。见 [LLM](docs/LLM.md)。
- **时空状态**　`NK_SPACETIME=1` 启用多尺度结构、速度、加速度和关键位触碰描述。现有计划门禁继续按原规则执行。见 [时空分析](docs/SPACETIME.md)。

## HTTP API

| 路由 | 用途 |
|---|---|
| `GET /api/ping` · `/api/health` · `/api/metrics` | 存活探针、引擎与 QQ 队列、Prometheus |
| `GET /api/universe` · `/api/overview` · `/api/symbol` | 标的池、批量概览、完整分析 |
| `GET /api/chart?symbol=BTCUSDT&interval=1h` | 单周期图表。使用同一特征和几何算法，不创建或刷新计划 |
| `GET /api/research` | 原趋势审计报告 |
| `GET /api/research/walk-forward` · `/api/research/walk-forward/ledger` | 滚动报告和哈希校验后的交易账本 |
| `GET /api/price-action` | 研究配置、影子观察与分组统计 |
| `POST /api/analyze` · `/api/plan/action` | 重新分析、计划动作 |
| `GET /api/plans` · `/api/events` · `/api/knowledge` | 计划、事件、知识库 |
| `GET/POST /api/settings` · `/api/symbol-params` | 系统设置、各标的参数与回滚 |
| `GET /api/llm/status` · `POST /api/llm/key` · `/api/llm/annotate` · `/api/llm/optimize` | 模型配置、解读与建议 |
| `GET/POST /api/drawings` · `GET /api/stream` | 绘图持久化与 SSE |

默认监听 `127.0.0.1:8080`。远程部署设置 `NK_DASH_HOST` 和 `NK_DASH_TOKEN`，并由 HTTPS 代理对外。浏览器可从 `/?token=…` 登录，API 支持 `Authorization: Bearer …` 和原查询参数。SSE 断开后页面以 25 秒轮询补充。仅 `/api/ping` 可匿名读取存活信息。

| 环境变量 | 用途 |
|---|---|
| `PORT` · `NK_DASH_HOST` · `NK_DASH_TOKEN` · `NK_DASH_CORS_ORIGINS` | 网络与授权 |
| `BEAGLE_DB` · `NK_SETTINGS` · `NK_SYMBOL_PROFILES` | SQLite、系统设置、标的参数 |
| `NK_DASH_AUTOMATION` · `NK_RESEARCH_GATE` · `NK_SPACETIME` | 网页后台循环、原 v2.2 可选门禁、时空描述 |
| `NK_MARKET_BASE` · `NK_LLM_BASE` · `NK_LLM_MODEL` · `NK_LLM_KEY_FILE` | 数据与可选模型 |
| `BEAGLE_QQ_TARGET` · `BEAGLE_PUSH_SSH` | QQ 目标与网关 |

## 项目结构与归档

- `dashboard/` 包含原 HTTP 入口、原生 JavaScript 工作台与本地图表库。
- `nakedk/` 提供数据、价格行为、趋势、几何和回测。CLI 与界面继续共享代码。
- `beagle/` 管理生命周期、SQLite、通知与结果评分。
- `research/` 包含原快照、验证脚本、后续独立时段快照与报告。

[原版变更记录](CHANGELOG.md) · [架构](docs/ARCHITECTURE.md) · [维护改动](MAINTENANCE.md) · [原许可与署名](LICENSE) · [第三方许可](NOTICE.md) · [源码水印](WATERMARK.md)
