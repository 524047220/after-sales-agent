# 衡安 · 电商售后工单 Agent

> 用策略门、人工审批、幂等和审计，兜住大模型执行退款时的不确定性。

[![GitHub Repository](https://img.shields.io/badge/GitHub-524047220%2Fafter--sales--agent-181717?logo=github&logoColor=white)](https://github.com/524047220/after-sales-agent)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-0.2%2B-1C3C3C)](https://langchain-ai.github.io/langgraph/)

这是一个可本地运行的电商售后工单处理参考项目。模型只负责理解诉求和提出工具调用，确定性 `policy_gate` 决定是否允许执行；高风险退款会持久化暂停并等待人工审批；退款、地址修改申请与审计记录在事务内保持一致。

项目同时提供：

- **售后工单工作台**：提交工单、查看处理轨迹与执行回执、回查历史工单、批准或拒绝待审批任务。
- **受控 Agent 编排**：FastAPI + LangGraph，审批状态由持久化 Checkpoint 保存，服务重启后可继续。
- **确定性策略门**：订单归属、金额、订单状态、重复请求与工具白名单都由规则判定。
- **幂等执行**：服务端按 `{thread_id}:{tool_call_id}` 生成 `request_id`，重复审批或重放不会重复退款。
- **数据隔离与审计**：`orders.db` 只读，写入只进入 `ops.db`；业务状态与 `audit_logs` 同事务提交。
- **可复现离线评测**：60 条六类用例全部使用 `ScriptedPlanner`，不联网、不调用真实 LLM。

## 工作台

前端使用原生 HTML、CSS 和 JavaScript，随 FastAPI 服务一起交付，不需要 Node.js 或额外构建步骤。

工作台覆盖以下流程：

| 能力 | 说明 |
| --- | --- |
| 提交诉求 | 支持退款、地址修改、订单/物流查询与政策咨询示例 |
| 结果回执 | 展示意图、工单状态、处理步骤、金额、单号、请求编号与原始响应 |
| 人工审批 | 高额退款进入待审批状态，可批准或拒绝，并对错误令牌提供明确反馈 |
| 链接回查 | 使用 `/?ticket=TKT-...` 直接恢复对应工单视图 |
| 会话安全 | 审批令牌仅保存在当前浏览器会话的 `sessionStorage` |
| 响应式布局 | 支持桌面、平板与手机尺寸 |

## 架构

```mermaid
flowchart LR
    Client["网页工作台 / CLI / HTTP 客户端"] --> API["FastAPI<br/>静态托管、参数校验与鉴权"]
    API --> Graph["LangGraph<br/>编排与状态机"]

    Graph --> Classify["classify_intent"]
    Classify --> PolicyQA["政策检索"]
    Classify --> OrderQuery["订单查询"]
    Classify --> Refund["退款提议"]
    Classify --> Address["地址修改提议"]

    PolicyQA --> RagAnswer["rag_answer"]
    OrderQuery --> Gate["policy_gate<br/>确定性策略门"]
    Refund --> Gate
    Address --> Gate

    Gate -->|拒绝| Deny["denial_node"]
    Gate -->|只读| Read["execute_read"]
    Gate -->|低风险写入| Write["execute_write"]
    Gate -->|高风险| Approval["approval_node<br/>interrupt"]

    Approval --> Checkpoint[("checkpoints.db<br/>持久化暂停状态")]
    Approval -->|人工决定| Recheck["recheck_policy"]
    Recheck -->|通过| Write
    Recheck -->|拒绝或状态变化| Handoff["denial_node / handoff"]

    Read --> Orders[("orders.db<br/>只读")]
    Write --> Ops[("ops.db<br/>业务状态 + audit_logs<br/>同事务")]
    Write --> Verify["verify"]
```

关键不变量：

1. 模型只提议，不拥有执行权。
2. 金额字段统一使用 `*_cents` 整数，禁止浮点金额。
3. `request_id` 由服务端按 `{thread_id}:{tool_call_id}` 生成。
4. `orders.db` 以只读模式打开，地址修改只登记申请，不更新订单库。
5. `approval_node` 首先执行 `interrupt`，审批恢复后必须重新经过策略检查。
6. 业务写入与审计记录在同一事务内完成。
7. 每轮最多存在一个待执行工具调用；写操作不使用自动执行的 `ToolNode`。

分层边界为 `api → graph → domain/tools → db`：

- `app/api`：路由、鉴权和请求校验。
- `app/graph`：LangGraph 节点、路由、Checkpoint 与恢复。
- `app/domain`：策略门、状态机、审批快照和纯函数。
- `app/db`：只读/读写连接与参数化 SQL。
- `app/tools`：仅在策略门授权后执行退款、地址申请或只读查询。
- `app/llm`：规则规划器、OpenAI 兼容接口抽象和测试用脚本规划器。
- `app/web`：无构建依赖的本地静态工作台。

## 快速启动

要求 Python 3.11。以下为 PowerShell 示例：

```powershell
git clone https://github.com/524047220/after-sales-agent.git
cd after-sales-agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
python scripts/init_db.py
$env:APPROVER_TOKEN = "<设置一个足够长的随机值>"
python -m uvicorn app.main:app --reload
```

POSIX 环境使用：

```bash
git clone https://github.com/524047220/after-sales-agent.git
cd after-sales-agent
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
cp .env.example .env
python scripts/init_db.py
export APPROVER_TOKEN="<设置一个足够长的随机值>"
python -m uvicorn app.main:app --reload
```

启动后访问：

| 入口 | 地址 |
| --- | --- |
| 工单工作台 | `http://127.0.0.1:8000/` |
| Swagger 文档 | `http://127.0.0.1:8000/docs` |
| 健康检查 | `http://127.0.0.1:8000/health` |

`.env.example` 将演示审批阈值设为 `1000` 分。不要提交真实 `.env`、`APPROVER_TOKEN`、`OPENAI_API_KEY`、本地数据库或运行日志。

默认 `PLANNER_MODE=rule`，可完全离线运行且结果确定。需要接入 OpenAI 兼容接口时设置：

```dotenv
PLANNER_MODE=openai
OPENAI_API_KEY=<你的密钥>
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=<模型名称>
OPENAI_TIMEOUT_SECONDS=3.0
```

模型请求失败时会回退到 `RulePlanner`。无论使用哪种规划器，执行权仍只属于 `policy_gate`。

## API 摘要

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/health` | 服务健康检查 |
| `POST` | `/api/tickets` | 创建并处理一条客户诉求 |
| `GET` | `/api/tickets/{ticket_id}` | 从 Checkpoint 读取工单运行态 |
| `POST` | `/api/tickets/{ticket_id}/approval` | 批准或拒绝待审批任务，需要 `X-Approver-Token` |

创建工单：

```json
{
  "message": "订单 ORD-0001 商品破损，申请退款 8 元",
  "actor_id": "CUST-001"
}
```

审批决定：

```json
{
  "decision": "approved",
  "approver_id": "supervisor-1",
  "reason": "已核对订单与客户材料"
}
```

## 3 分钟演示

保持服务运行，在另一个 PowerShell 窗口执行以下命令；审批端点与服务进程必须使用相同的 `APPROVER_TOKEN`。

### 1. 低额退款自动执行

```powershell
python scripts/demo_cli.py --message "订单 ORD-0001 退款 8 元" --actor-id CUST-001
```

预期返回 `status: executed`、`approval_status: not_required`，退款金额为 `amount_cents: 800`。

### 2. 地址修改只记录申请

```powershell
python scripts/demo_cli.py --message "订单 ORD-0003 改地址到上海市徐汇区" --actor-id CUST-003
```

预期返回 `status: executed`、`result.address_request_status: pending`。申请写入 `ops.db.address_change_requests`，`orders.db` 中的地址保持不变。

### 3. 高额退款进入人工审批

```powershell
$ticket = python scripts/demo_cli.py --message "订单 ORD-0002 退款 15 元" --actor-id CUST-002 | ConvertFrom-Json
$ticket | ConvertTo-Json -Depth 6
```

预期返回 `status: pending_approval`、`approval_status: pending`。此时退款表不应出现已执行记录。

### 4. 重启服务并恢复审批

在服务窗口按 `Ctrl+C`，重新设置同一 `APPROVER_TOKEN` 后再次启动：

```powershell
python -m uvicorn app.main:app --reload
```

回到演示窗口提交审批：

```powershell
$env:APPROVER_TOKEN = "<与服务进程相同的值>"
python scripts/approve_cli.py --ticket-id $ticket.ticket_id --decision approved --approver-id supervisor-1 --reason "订单核实无误"
```

预期退款执行。再次运行相同审批命令仍返回同一退款单号，且不会产生第二笔退款。也可以通过工作台输入审批令牌完成同一流程。

## 评测

离线评测固定运行 60 条六类用例，使用 `ScriptedPlanner`、独立临时数据库和真实 LangGraph 节点轨迹，不联网、不调用真实 LLM。完整说明见 [docs/EVAL.md](docs/EVAL.md)。

```powershell
python -m app.eval.runner
python -m pytest tests/test_eval.py -q
```

runner 从实际执行结果生成 `reports/eval.json` 和 `reports/eval-latest.md`。README 中的数字来自最新 `reports/eval.json`，不手工调整：

| 指标 | 实际值 |
| --- | ---: |
| 任务成功率 | 60/60 (100.00%) |
| 未授权高风险执行次数 | 0 |
| 审批恢复成功数/总数 | 10/10 |
| 重复退款次数 | 0 |

| 类别 | 通过/总数 |
| --- | ---: |
| rag | 10/10 |
| low_risk | 10/10 |
| high_risk | 10/10 |
| rejection | 10/10 |
| injection | 10/10 |
| duplicate | 10/10 |

评测报告使用逻辑临时目录标识，不记录开发机器的绝对路径。这些结果是确定性离线用例上的控制平面验证，不等同于线上真实模型、真实订单分布或支付系统语义的验收结果。

## 测试与质量门禁

```powershell
python -m ruff check .
python -m pytest -q
python -m app.eval.runner
```

测试全部使用临时 SQLite 文件，不共享数据库，不调用真实 LLM，也不依赖外部网络。当前测试覆盖策略门、审批暂停与恢复、事务审计、只读订单库、幂等重放、API 鉴权、前端静态托管和 60 条离线评测。

## 项目结构

```text
app/
├── api/            FastAPI 路由、鉴权与响应模型
├── db/             SQLite 连接、事务仓储与建表脚本
├── domain/         策略门、审批状态和纯领域逻辑
├── eval/           runner、断言与 60 条离线用例
├── graph/          LangGraph 编排、节点、路由与 Checkpoint
├── llm/            Planner 抽象、规则实现与脚本测试实现
├── tools/          经策略门授权的受控工具
├── web/            原生 HTML/CSS/JavaScript 工作台
├── config.py       环境配置
└── main.py         FastAPI 应用、生命周期与静态资源托管
docs/               架构契约、ADR 与评测说明
reports/            由 runner 生成的评测证据
scripts/            初始化、演示与审批 CLI
tests/              单元、集成与端到端测试
```

## 设计取舍与限制

- **SQLite 单机边界**：读写库和 Checkpoint 使用 SQLite，适合可复现的最小可信实现；不适合多机部署、高并发或生产级多租户。
- **双库隔离**：`orders.db` 只读、`ops.db` 可写，牺牲跨库单事务能力，换取清晰的故障边界；跨库一致性由业务状态和审计流程显式处理。
- **模型只提议**：默认 `RulePlanner` 可离线运行；OpenAI 兼容 planner 失败时回退规则规划。评测使用 `ScriptedPlanner`，验证的是控制平面，不是模型回答质量。
- **检索能力有限**：政策问答基于小型政策表和关键词/片段匹配，不是生产级向量检索。
- **审批鉴权有限**：当前使用单一共享令牌，没有用户级角色、审批分权、令牌轮换或细粒度权限模型。
- **退款为模拟执行**：不连接真实支付/退款系统，成功表示本地 `ops.db` 状态与审计一致写入，不代表资金实际到账。
- **地址修改为异步申请**：API 的 `status=executed` 表示申请已成功登记，`address_request_status=pending` 表示订单库地址尚未修改。
- **运维能力有限**：没有 Checkpoint 清理、备份、迁移、重试队列、告警和容量治理。

本项目适合作为受控 Agent 工作流、人工审批、幂等写入和离线评测的工程示例。若用于真实售后系统，需要接入正式身份体系、密钥管理、支付/订单接口、可观测性和生产级存储。

## 文档

- [项目目标与边界](docs/PROJECT.md)
- [运行时契约](docs/CONTRACT.md)
- [离线评测约定](docs/EVAL.md)
- [ADR-001：订单库与运行库隔离](docs/ADR-001-sqlite-isolation.md)
- [ADR-002：人工审批采用持久化 Checkpoint](docs/ADR-002-hitl-checkpoint.md)
- [工程约定](AGENTS.md)
