# OceanPilot 自主执行：结果优先的配对评测

用于比较当前分支与可回退基线。55 个问题分在 17 个独立访客；开发集 26 题，保留集 29 题。两个语料哈希在开发运行前冻结。每个场景使用临时访客工作区，连续问题保留对话上下文，替换源以后模拟后端版本失效。测试表格由代码产生，不读取任何个人文件，禁止真实 Feishu 和 Safecube 出站。实际使用已配置的千问 OpenAI-compatible SDK；模型原始展示内容、原生工具参数、实际结果和最终输出可在 JSON 审阅。

测试包括：中英文直接问答、同会话从局部切换到全局、合同与发票粒度区别、SKU 前导零、单位分组数量、跨表核验（补充／冲突／不明确）、新访客／缺列／空值／无结果、多标签 XLSX、保留当前版本数据、工具异常恢复，以及从工作区证据推导柜号再调用外部物流工具。运输工具的上游为项目现有的公开样本存档（只替换 Safecube 传输方法），解析、数据校验、地图和时间轴结构化投影仍运行真实产品代码。Qwen 的查询及恢复决定是真实 API，**供应商响应不是当次实时请求**。

## 计分

- **任务结果**：实际回答与所问事实匹配；核验相关供应证据；没有错误范围或额外的业务事实；指定地图/时间轴时，有可用坐标/节点才算成功。未指定组件和中间工具数量不得阻止正确答案。运输工作流必须先从当前上传数据获得柜号，再触发允许的公开样本回放。
- **工具/呈现质量**：另计意外工具错误、纯问答多余工具、无关组件、输出长度及泄漏原始输入行信息。
- **限制**：事实检查器采用冻结的概念锚点、标识符和结构化数值，不判定任意自然语言蕴含。结果作为单次有审计记录的回归比较；误判、来源自动映射限制和偶然性应人工复核。外部真实连通性和浏览器交互不是该 runner 替代的检查。

## 复现

```bash
"$PYTHON" "$CANDIDATE/evaluation/evaluate_autonomy.py" --project "$BASELINE" --label 3015e99 --prepare-only --output /tmp/oceanpilot-unused.json
"$PYTHON" "$CANDIDATE/evaluation/evaluate_autonomy.py" --project "$BASELINE" --label 3015e99 --live --jobs 5 --output /tmp/oceanpilot-baseline.json
"$PYTHON" "$CANDIDATE/evaluation/evaluate_autonomy.py" --project "$CANDIDATE" --label autonomy --live --jobs 5 --output /tmp/oceanpilot-autonomy.json
"$PYTHON" "$CANDIDATE/evaluation/compare_autonomy.py" /tmp/oceanpilot-baseline.json /tmp/oceanpilot-autonomy.json --output /tmp/oceanpilot-compare.md
```

仅采用配置的 qwen3.8-flash DashScope HTTPS 端点；须明确选择 --live 方可联网。HTTP 403 会停止启动更多用例；已发出的并发请求可以结束。Token 和次数仅计用例，单独记录初始的 Native Tool Calling 探针使用量。

### 可审计的类型校正

原始 JSON 永远保留。若报告需要统一统计不同表示方式，请对两份原始 JSON 都运行
adjudicate_autonomy.py，再比较两份校正 JSON。这等同于把 Python Decimal 序列化字符串
作为数值比较，并读取正式 AIS 字段 latitude/longitude（不是仅验证参考航线经纬度）。
脚本记录每个受影响的评测轮次、调前/调后值及校正哈希；不会变更题目、后台结果、文案或本次真实 API 遥测。
