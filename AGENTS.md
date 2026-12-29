# AGENTS.md — 电商售后工单 Agent 工程约定

## 1. 项目目标
构建带策略门、人工审批、幂等与审计的最小可信工单 Agent。
产品目标与非目标见 docs/PROJECT.md。

## 2. 技术栈
Python 3.11 · FastAPI · LangGraph · AsyncSqliteSaver · aiosqlite · Pydantic v2 · pytest

## 3. 分层
- app/api：路由、鉴权、参数校验；不写业务逻辑。
- app/graph：LangGraph 编排；不直接写 SQL。
- app/domain：策略门、状态机、纯函数；不碰 DB/网络。
- app/db：参数化 SQL、只读/读写连接。
- app/tools：工具执行；必须先过 policy_gate。
- app/llm：LLM 抽象；测试注入 ScriptedPlanner。

## 4. 硬约束
1. 模型只提议，不执行；执行权在 policy_gate。
2. 金额字段一律 *_cents INTEGER，禁止 float。
3. request_id = f"{thread_id}:{tool_call_id}"，服务端生成。
4. orders.db 只读；写操作只写 ops.db。
5. approval_node 第一行 interrupt；审批后必须 recheck_policy。
6. 业务状态变更与 audit_logs 同事务。
7. 写操作不用 ToolNode；每轮最多一个 pending tool。
8. 测试不调真实 LLM；用 ScriptedPlanner。
9. 禁止 pytest.skip / xfail 掩盖未实现逻辑。
10. 禁止伪造测试输出、指标、命令结果。

## 5. 测试
- tests/ 镜像 app/。
- 每个 bug 先写复现测试。
- 集成测试用 tmp_path，不共享 DB。
- 外部依赖必须注入 fake。
- 验收必须跑 ruff check . 和 pytest -q。

## 6. 提交
- 每步一个 commit：<type>(<scope>): <description>
- 禁止 --no-verify、提交 .env、print、无 issue 的 TODO。

## 7. AI 协作流程
每轮任务必须：
1. 先读 AGENTS.md、docs/PROJECT.md、docs/CONTRACT.md 和相关测试。
2. 先列出本轮要改的文件，不额外扩散。
3. 先写/更新测试，运行并贴出失败输出。
4. 再写实现，运行到全绿。
5. 最后运行 ruff check . 和 pytest -q，贴真实输出。

禁止：
- 删除或放宽关键断言来让测试通过；
- 测试写错时，先说明具体原因再改测试；
- 联网、调用真实 LLM；
- 新增依赖不说明理由；
- 改无关文件；
- 伪造命令输出或测试结果。

## 8. 交付格式
## 变更文件
## 新增/修改测试
## 验收命令与真实输出
## 未解决问题
