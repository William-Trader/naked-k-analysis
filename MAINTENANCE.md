# naked-k-analysis 原版维护交付

基线为 [William-Trader/naked-k-analysis](https://github.com/William-Trader/naked-k-analysis/tree/6a06f42fc6b67a0c005e6ac24d33c7c15edf9e02) 的 v2.4.0。包中使用原来的 `dashboard/index.html`、Lightweight Charts、`nakedk` 分析层、`beagle` 状态机、SQLite 与 OpenClaw QQ 网关。原个人非商业许可、版权和源码水印适用于本包。

## 启动

解压，在项目根目录运行 `python3 dashboard/server.py`，打开本机 `http://127.0.0.1:8080/`。Windows 可以用 `py -3 dashboard/server.py`。需要 Python 3.10+。如端口被占用，用 `PORT` 更换端口。迁移旧实例时先停止旧写入进程，然后保留原 `BEAGLE_DB`、`state/`、`drawings.json` 和凭据文件，按原方式启动。SQLite 会自动建立新增的市场状态游标表。QQ 的配置见 [OpenClaw 部署文档](docs/SERVER-OPENCLAW.md)。

## 原地修订

1. 计划版本、计划事件和 QQ 入队合并成一个 SQLite 事务。
2. 增加版本校验，迟到的确认和旧价格检查无法覆盖已更新或已作废的计划。
3. 并发创建按标的去重，并在同一事务内执行现有 `max_open_plans` 设置。
4. 行情不可用时，待触发和已触发计划仍会按 TTL 到期；分析刷新的价位变更保留原 TTL。
5. 市场状态变更和 QQ 入队原子提交。跨进程有统一的状态基线，迟到的分析、重复切换和确认异常事件不会替换基线。
6. QQ 计划队列按租约领取，网关超时或进程终止后可恢复。紧急状态优先，静默或当前无目标时不消耗投递次数。SSH 网关验证已知主机公钥。
7. 修正 30m 未收盘 K 线和分析截止时钟。数据缺失、乱序或加密行情过旧时暂停新计划和确认，实时报价过期不驱动状态机。
8. 短期保留最后一次成功分析并标记降级，缓存按配置和标的参数及时失效。计划区使用当前持久化状态。
9. 原图表标签防重叠，优先显示计划和关键价位。保留图层、图表和绘图工具，改善手机端的可操作性。
10. 切换标的和周期时隔离绘图的加载、延迟保存和撤销记录。清空某周期可覆盖旧版按标的保存的绘图。
11. 原单标的分析、批量概览、设置、LLM、QQ、SSE 和监控路由保留。Prometheus 统计覆盖真实 HTTP 响应并限制动态标签。SSE 增加连接上限和重连退避。
12. 普通 API 请求使用 Bearer token，保留原查询参数授权方式。浏览器从地址栏移除令牌。跨站写入、请求体和标的参数接受边界校验。
13. 修正原回测小时路径、跳空止损、初始净值回撤与路径覆盖率，原有归档仍可复现。

## 回测复核

既有 `nakedk/backtest.py` 的研究信号仍按 4H 收盘建模，盘中止盈止损只扫描该收盘以后、退出收盘以前的已知 1H 区间。同根双触按先止损，止损跳空使用开盘价。回测仍为按信号计算，研究路径缺口可通过覆盖率检查。

[修正口径的报告](research/results/verification_causal.json) 使用原冻结数据和原选定门禁做复核。12 bp 参考情景的平均每笔净收益为基线 **+0.0211%**、门禁 **+0.1634%**。这是同一历史样本上的方法修订，未增加新的独立留出数据。上游的 v2.2.0 归档结果和报告留在原路径。

```sh
python3 -m unittest discover -s tests
python3 scripts/knowledge_coverage.py
python3 research/verify_result.py
python3 research/verify_result.py --legacy-path --output /tmp/nka-legacy.json
```

QQ 并发验收使用模拟发件。已发后回执丢失时，QQ 网关若未提供幂等投递，恢复时仍可能重复。真实群送达取决于已配置的 OpenClaw 网关。

## 原终端界面和趋势审计更新

工作台沿用原 `dashboard/index.html`、绘图工具、QQ 与主分析 API，增加独立周期的只读图表接口、PNG 导出、分区设置和趋势验证。原设置文件与按标的参数可迁移。图表、方向标签、质量分、净收益和覆盖率定义见 [指标口径](docs/TERMINAL-METRICS.md)。后续历史实验的原始文件、候选选择、成本压力及快照外复核均随包提供。


## 价格行为研究与影子观察

升级保留实时计划、QQ 和原 API。新表 `pa_shadow` 由原 SQLite 初始化逻辑增量创建。调研配置、逐笔撮合、滚动选择和跨标的复核参见 [价格行为研究](docs/PRICE-ACTION-RESEARCH.md)。
