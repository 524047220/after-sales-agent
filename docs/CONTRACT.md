# 运行时契约

## 状态机
ticket: open → pending_approval → approved/rejected → executed/needs_human
refund: pending → approved → executed
        pending → rejected
        approved → failed → retry/handoff

## 数据边界
orders.db 只读；ops.db 可写。
orders.db 用 mode=ro 打开。
ticket 运行态以 checkpoints.db 中的 LangGraph checkpoint 为唯一事实源；
ops.db.tickets 是预留投影表，当前不双写，避免运行态与业务表状态分叉。

## 幂等
request_id = thread_id:tool_call_id，服务端生成。
同一订单最多一个活跃退款：
pending / approved / executed。
重复请求返回已有结果，不新建。
地址修改请求同样按 request_id 唯一，重放返回已有申请单。

## 地址修改
update_address 仅允许 paid_unshipped 订单，且只做只读归属校验。
写操作只新增 address_change_requests（status=pending）并写 audit_logs，
两者同一事务；orders.db 不因地址修改被更新。
API 返回 status=executed 表示申请已成功记录，
address_request_status=pending 表示订单库地址尚未变更。

## 审批
approval_tasks 由 policy_gate 节点写入。
approval_node 第一行 interrupt，不写业务数据。
审批恢复后必须 recheck_policy。

## 审计
策略判定、工具调用、审批决定、状态变更都写 audit_logs。
业务写与审计同一事务。
