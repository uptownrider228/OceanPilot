# Agent Architecture Overhaul：相同语料、同模型配对评测

本评测只上传仓库中自造的 CSV/XLSX 记录，20 个工作区、58 轮（开发 28，盲测 30）。开发集和盲测独立，模型和体系冻结后再揭示盲测逐条得分。CSV 覆盖单/双粒度、空字段与缺列、混合计量单位、合同下多装柜计划；XLSX 包含两个商品页、一个运输页，以及不导入的说明页。每个场景独立生成工作区，同场景复用 Agent 以测试连续追问；针对数据源替换，模拟 HTTP 端版本失效后的新会话。不会检测、打开或上传开发者或访客表格。

## 复现

在同一配置下运行旧版（仓库原始提交）和同一套新产品真实组件。将脚本路径替换为实际的候选 checkout，`BASELINE` / `CANDIDATE` 是两份本地项目绝对路径。`PYTHON` 使用已有安装依赖的虚拟环境。分别读取两个 checkout 自己的后端环境配置；不会把凭据写入评测报告。须明确允许真实 Qwen 计费请求，先做无模型 I/O 的 `--prepare-only`，`--live` 才会执行。

```bash
"$PYTHON" "$CANDIDATE/evaluation/evaluate_overhaul.py" --project "$BASELINE" --version 430f976 --prepare-only --output /tmp/unused.json
"$PYTHON" "$CANDIDATE/evaluation/evaluate_overhaul.py" --project "$BASELINE" --version 430f976 --live --jobs 4 --output /tmp/oceanpilot-baseline.json
"$PYTHON" "$CANDIDATE/evaluation/evaluate_overhaul.py" --project "$CANDIDATE" --version overhaul --live --jobs 4 --output /tmp/oceanpilot-overhaul.json
"$PYTHON" "$CANDIDATE/evaluation/compare_overhaul.py" /tmp/oceanpilot-baseline.json /tmp/oceanpilot-overhaul.json --output /tmp/oceanpilot-paired.md
```

逐条调试可用 `--case D01 H02`（仍会执行相应对话的前置轮，但只报告选定轮次）；`--suite dev` / `--suite holdout` 可只运行一个集。两次完整比较必须用相同评测脚本、模型及语料。项目如果使用别的配置模型，评测直接退出。两次预检探针属于确认配置的原生工具往返，不计入用例请求数及 Token。批次若遇 403 则停止启动更多轮次并记录错误，已并发发出的请求可结束。

## 如何读分数

- **任务成功**同时要求中间证据、最终回答、合适展示、长度、网络边界及正常执行；业务验证包含参数和确定性结果检查。
- **工具选择**允许逐例定义等价工具；只查本地记录的用例不会发出 Safecube 请求；直接闲聊与知识问答不应调用业务工具。
- **业务事实错误**统计缺少预期事实、确定性数据不符或有无依据的已知标识符/日期。不是通用自然语言蕴含检测；中文否定、英文同义词或表格排版可能产生误判。结构化明细用例允许证据表格承担明细，不要求文字重复表格。
- **相关性和简洁性**为人工预设语义锚点、明显串题文本、输出组件及最大字符数的可审计代理。宽容答案变体但不能证明所有题都自然流畅；JSON 保留每轮文字和缺失检查，便于独立审阅。
- **失败恢复**只在标注场景中注入一次合成本地读超时；实际 Qwen 仍决定如何补救。工具失败率排除该受控注入。该 runner 阻断原始 Safecube 方法；如果模型误选运输工具，记录软件层请求计数，不声称网络实际出站。真实 Safecube 和浏览器验收另行记录。
- 测试在 Python 业务入口执行，并调用同一 HTTP 结构化投影；不等同浏览器端到端测试。不将单次配对估计为总体准确率；客户端没有替换模型响应，也不把 Mock 计为真实上游请求。
