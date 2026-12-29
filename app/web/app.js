(() => {
  "use strict";

  const APPROVER_TOKEN_KEY = "after-sales.approver-token";

  const TICKET_STATUS = {
    pending_approval: { label: "等待人工审批", tone: "warning" },
    executed: { label: "已执行", tone: "success" },
    approved: { label: "已批准，待执行", tone: "info" },
    rejected: { label: "已拒绝", tone: "danger" },
    needs_human: { label: "待人工介入", tone: "warning" },
    open: { label: "处理中", tone: "info" },
  };

  const INTENT_LABELS = {
    refund: "退款申请",
    order_lookup: "订单查询",
    logistics: "物流查询",
    policy: "政策咨询",
    address_change: "地址修改",
    unknown: "其他诉求",
  };

  const TOOL_LABELS = {
    request_refund: "退款处理",
    update_address: "地址修改申请",
    lookup_order: "订单查询",
    lookup_policy: "政策检索",
  };

  const ORDER_STATUS_LABELS = {
    paid_unshipped: "已付款，待发货",
    shipped: "已发货",
    delivered: "已签收",
    refunded: "已退款",
  };

  const APPROVAL_LABELS = {
    not_required: "无需审批",
    pending: "等待审批",
    approved: "审批已通过",
    rejected: "审批已拒绝",
  };

  const POLICY_REASON_LABELS = {
    allowed: "策略检查通过",
    approval_required: "金额超过自动处理阈值",
    unknown_tool: "不支持该工具",
    order_not_found: "订单不存在",
    order_not_owned: "订单不属于当前客户",
    invalid_amount: "退款金额无效",
    amount_exceeds_order: "退款金额超过订单实付金额",
    order_refunded: "订单已经退款",
    active_refund_exists: "订单已有进行中的退款",
    invalid_address: "新地址信息无效",
    address_change_not_allowed: "当前订单状态不允许修改地址",
    invalid_threshold: "审批阈值配置无效",
    approval_rejected: "人工审批拒绝",
  };

  const OUTCOME_LABELS = {
    created: "首次处理",
    replayed: "幂等重放（未重复执行）",
    active_conflict: "复用已有活跃请求",
  };

  class ApiError extends Error {
    constructor(message, status) {
      super(message);
      this.name = "ApiError";
      this.status = status;
    }
  }

  const elements = {};
  let currentTicket = null;
  let toastSequence = 0;

  function cacheElements() {
    const ids = [
      "ticket-form",
      "message",
      "message-count",
      "actor-id",
      "message-error",
      "actor-error",
      "ticket-feedback",
      "ticket-submit",
      "ticket-result",
      "refresh-ticket",
      "lookup-form",
      "lookup-ticket-id",
      "lookup-submit",
      "lookup-feedback",
      "ticket-empty",
      "ticket-content",
      "ticket-id",
      "copy-ticket-id",
      "ticket-intent",
      "ticket-status",
      "progress-track",
      "receipt-card",
      "receipt-kicker",
      "receipt-title",
      "receipt-message",
      "result-details",
      "raw-response",
      "approval-section",
      "approval-form",
      "approval-summary",
      "approval-facts",
      "approver-id",
      "approver-token",
      "toggle-token",
      "approval-reason",
      "approval-feedback",
      "approval-submit",
      "service-card",
      "service-status",
      "retry-health",
      "toast-region",
    ];

    for (const id of ids) {
      elements[toCamelCase(id)] = document.getElementById(id);
    }
  }

  function toCamelCase(value) {
    return value.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
  }

  function initialize() {
    cacheElements();
    bindTicketForm();
    bindLookup();
    bindApproval();
    restoreApprovalToken();
    checkHealth();

    const initialTicketId = new URLSearchParams(window.location.search).get("ticket")?.trim();
    if (initialTicketId) {
      elements.lookupTicketId.value = initialTicketId;
      void loadTicket(initialTicketId, { source: "lookup" });
    }
  }

  function bindTicketForm() {
    elements.message.addEventListener("input", () => {
      elements.messageCount.textContent = String(elements.message.value.length);
      clearFieldError(elements.message, elements.messageError);
      updateSelectedExample();
      setFeedback(elements.ticketFeedback, "");
    });

    elements.actorId.addEventListener("input", () => {
      clearFieldError(elements.actorId, elements.actorError);
      updateSelectedExample();
    });

    for (const button of document.querySelectorAll(".example-chip")) {
      button.addEventListener("click", () => {
        elements.message.value = button.dataset.message || "";
        elements.actorId.value = button.dataset.actor || "";
        elements.messageCount.textContent = String(elements.message.value.length);
        clearFieldError(elements.message, elements.messageError);
        clearFieldError(elements.actorId, elements.actorError);
        setFeedback(elements.ticketFeedback, "");
        updateSelectedExample();
        elements.message.focus();
      });
    }

    elements.message.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        elements.ticketForm.requestSubmit();
      }
    });

    elements.ticketForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (elements.ticketSubmit.disabled) {
        return;
      }
      if (!validateTicketForm()) {
        return;
      }

      setFeedback(elements.ticketFeedback, "");
      setButtonLoading(elements.ticketSubmit, true);
      elements.ticketResult.setAttribute("aria-busy", "true");

      try {
        const ticket = await requestJSON("/api/tickets", {
          method: "POST",
          body: JSON.stringify({
            message: elements.message.value.trim(),
            actor_id: elements.actorId.value.trim(),
          }),
        });
        renderTicket(ticket);
        updateTicketQuery(ticket.ticket_id);
        showToast(`工单 ${shortTicketId(ticket.ticket_id)} 已创建，处理结果已同步`);
        if (window.matchMedia("(max-width: 980px)").matches) {
          elements.ticketResult.scrollIntoView({ behavior: "smooth", block: "start" });
        }
      } catch (error) {
        const message = userFacingError(error);
        setFeedback(elements.ticketFeedback, message);
        showToast(message, "danger");
      } finally {
        setButtonLoading(elements.ticketSubmit, false);
        elements.ticketResult.setAttribute("aria-busy", "false");
      }
    });
  }

  function updateSelectedExample() {
    for (const button of document.querySelectorAll(".example-chip")) {
      const selected =
        elements.message.value.trim() === button.dataset.message &&
        elements.actorId.value.trim() === button.dataset.actor;
      button.classList.toggle("is-selected", selected);
      button.setAttribute("aria-pressed", String(selected));
    }
  }

  function validateTicketForm() {
    const message = elements.message.value.trim();
    const actorId = elements.actorId.value.trim();
    let firstInvalid = null;

    if (!message) {
      showFieldError(elements.message, elements.messageError, "请输入客户消息。");
      firstInvalid = elements.message;
    } else if (message.length > 4000) {
      showFieldError(elements.message, elements.messageError, "客户消息不能超过 4000 个字符。");
      firstInvalid = elements.message;
    }

    if (!actorId) {
      showFieldError(elements.actorId, elements.actorError, "请输入操作人编号。");
      firstInvalid ||= elements.actorId;
    } else if (actorId.length > 128) {
      showFieldError(elements.actorId, elements.actorError, "操作人编号不能超过 128 个字符。");
      firstInvalid ||= elements.actorId;
    }

    firstInvalid?.focus();
    return !firstInvalid;
  }

  function bindLookup() {
    elements.lookupForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const ticketId = elements.lookupTicketId.value.trim();
      if (!ticketId) {
        setFeedback(elements.lookupFeedback, "请输入要查询的工单编号。");
        elements.lookupTicketId.focus();
        return;
      }
      void loadTicket(ticketId, { source: "lookup" });
    });

    elements.refreshTicket.addEventListener("click", () => {
      if (currentTicket) {
        void loadTicket(currentTicket.ticket_id, { source: "refresh" });
      }
    });

    elements.copyTicketId.addEventListener("click", async () => {
      if (!currentTicket) {
        return;
      }
      const copied = await copyText(currentTicket.ticket_id);
      showToast(
        copied ? "工单编号已复制" : "复制失败，请手动选择工单编号",
        copied ? "success" : "danger",
      );
    });
  }

  async function loadTicket(ticketId, { source }) {
    ticketId = ticketId.trim();
    setFeedback(elements.lookupFeedback, "");

    if (source === "lookup") {
      setButtonLoading(elements.lookupSubmit, true);
    }
    if (source === "refresh") {
      elements.refreshTicket.classList.add("is-spinning");
      elements.refreshTicket.disabled = true;
    }
    elements.ticketResult.setAttribute("aria-busy", "true");

    try {
      const ticket = await requestJSON(
        `/api/tickets/${encodeURIComponent(ticketId)}`,
      );
      renderTicket(ticket);
      updateTicketQuery(ticket.ticket_id);
      if (source === "refresh") {
        showToast("当前工单状态已刷新");
      } else if (source === "lookup") {
        showToast(`已找到工单 ${shortTicketId(ticket.ticket_id)}`);
      }
    } catch (error) {
      const message =
        error instanceof ApiError && error.status === 404
          ? "没有找到这个工单，请检查编号是否完整。"
          : userFacingError(error);
      setFeedback(elements.lookupFeedback, message);
      if (source === "refresh") {
        showToast(message, "danger");
      }
    } finally {
      if (source === "lookup") {
        setButtonLoading(elements.lookupSubmit, false);
      }
      if (source === "refresh") {
        elements.refreshTicket.classList.remove("is-spinning");
        elements.refreshTicket.disabled = false;
      }
      elements.ticketResult.setAttribute("aria-busy", "false");
    }
  }

  function bindApproval() {
    elements.approverToken.addEventListener("input", () => {
      saveApprovalToken(elements.approverToken.value);
      setFeedback(elements.approvalFeedback, "");
    });

    elements.toggleToken.addEventListener("click", () => {
      const shouldShow = elements.approverToken.type === "password";
      elements.approverToken.type = shouldShow ? "text" : "password";
      elements.toggleToken.setAttribute(
        "aria-label",
        shouldShow ? "隐藏审批令牌" : "显示审批令牌",
      );
    });

    for (const input of elements.approvalForm.querySelectorAll('input[name="decision"]')) {
      input.addEventListener("change", updateApprovalSubmit);
    }

    elements.approvalForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (elements.approvalSubmit.disabled || !currentTicket) {
        return;
      }
      if (!validateApprovalForm()) {
        return;
      }

      const decisionInput = elements.approvalForm.querySelector(
        'input[name="decision"]:checked',
      );
      const decision = decisionInput?.value || "approved";
      const token = elements.approverToken.value;
      const ticketId = currentTicket.ticket_id;
      const payload = {
        decision,
        approver_id: elements.approverId.value.trim(),
        reason: elements.approvalReason.value.trim() || null,
      };

      setFeedback(elements.approvalFeedback, "");
      setButtonLoading(elements.approvalSubmit, true);

      try {
        const updated = await requestJSON(
          `/api/tickets/${encodeURIComponent(ticketId)}/approval`,
          {
            method: "POST",
            headers: { "X-Approver-Token": token },
            body: JSON.stringify(payload),
          },
        );
        renderTicket(updated);
        showToast(
          decision === "approved"
            ? "审批已通过，系统已重新校验并完成处理"
            : "审批已拒绝，本次操作已终止",
        );
      } catch (error) {
        const message =
          error instanceof ApiError && error.status === 401
            ? "审批令牌无效，或服务端尚未配置审批令牌。"
            : error instanceof ApiError && error.status === 409
              ? "该工单已不在等待审批状态，请刷新后查看最新结果。"
              : userFacingError(error);
        setFeedback(elements.approvalFeedback, message);
        showToast(message, "danger");
      } finally {
        setButtonLoading(elements.approvalSubmit, false);
      }
    });
  }

  function restoreApprovalToken() {
    try {
      const token = window.sessionStorage.getItem(APPROVER_TOKEN_KEY);
      if (token) {
        elements.approverToken.value = token;
      }
    } catch {
      // Session storage can be unavailable in privacy-restricted browser contexts.
    }
  }

  function saveApprovalToken(token) {
    try {
      if (token) {
        window.sessionStorage.setItem(APPROVER_TOKEN_KEY, token);
      } else {
        window.sessionStorage.removeItem(APPROVER_TOKEN_KEY);
      }
    } catch {
      // The form still works when session storage is unavailable.
    }
  }

  function validateApprovalForm() {
    const approverId = elements.approverId.value.trim();
    const token = elements.approverToken.value;
    const reason = elements.approvalReason.value;
    let message = "";
    let focusTarget = null;

    if (!approverId || approverId.length > 128) {
      message = "请填写有效的审批人编号（最多 128 个字符）。";
      focusTarget = elements.approverId;
    } else if (!token) {
      message = "请输入审批令牌。";
      focusTarget = elements.approverToken;
    } else if (reason.length > 1000) {
      message = "审批意见不能超过 1000 个字符。";
      focusTarget = elements.approvalReason;
    }

    setFeedback(elements.approvalFeedback, message);
    focusTarget?.focus();
    return !message;
  }

  function updateApprovalSubmit() {
    const checked = elements.approvalForm.querySelector('input[name="decision"]:checked');
    const decision = checked?.value || "approved";
    elements.approvalSubmit.dataset.decision = decision;
    elements.approvalSubmit.querySelector(".button-label").textContent =
      decision === "approved" ? "确认批准并继续" : "确认拒绝本次申请";
  }

  function renderTicket(ticket) {
    const previousTicketId = currentTicket?.ticket_id;
    currentTicket = ticket;

    elements.ticketEmpty.hidden = true;
    elements.ticketContent.hidden = false;
    elements.refreshTicket.hidden = false;
    elements.ticketId.textContent = ticket.ticket_id;
    elements.lookupTicketId.value = ticket.ticket_id;
    elements.ticketIntent.textContent = INTENT_LABELS[ticket.intent] || "已受理";

    const status = TICKET_STATUS[ticket.status] || {
      label: "处理中",
      tone: "neutral",
    };
    elements.ticketStatus.textContent = status.label;
    elements.ticketStatus.dataset.tone = status.tone;

    renderProgress(ticket);
    renderReceipt(ticket);
    renderApproval(ticket, previousTicketId);
    elements.rawResponse.textContent = JSON.stringify(ticket, null, 2);
  }

  function renderProgress(ticket) {
    const approvalStatus = ticket.approval_status;
    let approvalStep;
    if (approvalStatus === "pending") {
      approvalStep = { state: "active", detail: "等待人工决定" };
    } else if (approvalStatus === "approved") {
      approvalStep = { state: "complete", detail: "人工审批通过" };
    } else if (approvalStatus === "rejected") {
      approvalStep = { state: "error", detail: "人工审批拒绝" };
    } else {
      approvalStep = { state: "skipped", detail: "无需人工审批" };
    }

    let receiptStep;
    if (ticket.status === "executed") {
      receiptStep = { state: "complete", detail: "操作已完成" };
    } else if (ticket.status === "rejected") {
      receiptStep = { state: "error", detail: "请求已终止" };
    } else if (ticket.status === "needs_human") {
      receiptStep = { state: "error", detail: "需要人工处理" };
    } else if (ticket.status === "pending_approval") {
      receiptStep = { state: "pending", detail: "等待审批结果" };
    } else if (ticket.status === "approved") {
      receiptStep = { state: "active", detail: "等待继续执行" };
    } else {
      receiptStep = { state: "complete", detail: "已生成回复" };
    }

    const steps = [
      { label: "受理诉求", state: "complete", detail: "工单已创建" },
      { label: "策略判定", state: "complete", detail: "规则检查完成" },
      { label: "人工审批", ...approvalStep },
      { label: "执行回执", ...receiptStep },
    ];
    const markers = {
      complete: "✓",
      active: "·",
      error: "!",
      skipped: "—",
      pending: "·",
    };

    const fragment = document.createDocumentFragment();
    steps.forEach((step, index) => {
      const item = document.createElement("li");
      item.className = `progress-step is-${step.state}`;

      const marker = document.createElement("span");
      marker.className = "progress-marker";
      marker.textContent = markers[step.state] || String(index + 1);
      marker.setAttribute("aria-hidden", "true");

      const label = document.createElement("strong");
      label.textContent = step.label;
      const detail = document.createElement("small");
      detail.textContent = step.detail;

      item.append(marker, label, detail);
      fragment.append(item);
    });
    elements.progressTrack.replaceChildren(fragment);
  }

  function renderReceipt(ticket) {
    const presentation = describeTicket(ticket);
    elements.receiptCard.dataset.tone = presentation.tone;
    elements.receiptKicker.textContent = presentation.kicker;
    elements.receiptTitle.textContent = presentation.title;
    elements.receiptMessage.textContent = presentation.message;

    const fragment = document.createDocumentFragment();
    for (const detail of presentation.details) {
      if (detail.value === null || detail.value === undefined || detail.value === "") {
        continue;
      }
      const wrapper = document.createElement("div");
      const term = document.createElement("dt");
      const description = document.createElement("dd");
      term.textContent = detail.label;
      description.textContent = String(detail.value);
      if (detail.monetary) {
        description.className = "monetary";
      }
      wrapper.append(term, description);
      fragment.append(wrapper);
    }
    elements.resultDetails.replaceChildren(fragment);
  }

  function describeTicket(ticket) {
    const result = isObject(ticket.result) ? ticket.result : {};

    if (typeof result.answer === "string") {
      const references = Array.isArray(result.references)
        ? result.references.join("、")
        : "暂无";
      return {
        kicker: "POLICY ANSWER",
        title: "政策检索回复",
        tone: "success",
        message: result.answer,
        details: [
          { label: "政策依据", value: references },
          { label: "处理方式", value: "检索售后政策并生成回复" },
        ],
      };
    }

    if (result.tool_name === "request_refund" && result.status === "executed") {
      return {
        kicker: "REFUND RECEIPT",
        title: "退款已执行",
        tone: "success",
        message: "策略检查与执行均已完成，退款记录已写入业务库并关联审计。",
        details: [
          { label: "订单编号", value: result.order_id },
          {
            label: "退款金额",
            value: formatCents(result.amount_cents),
            monetary: true,
          },
          { label: "退款单号", value: result.refund_id },
          { label: "处理结果", value: OUTCOME_LABELS[result.outcome] || "处理完成" },
          { label: "请求编号", value: result.request_id },
        ],
      };
    }

    if (result.tool_name === "update_address") {
      return {
        kicker: "ADDRESS REQUEST",
        title: "地址修改申请已登记",
        tone: "success",
        message:
          "修改申请已成功记录并进入待处理队列。订单库中的原始收货地址暂未变更。",
        details: [
          { label: "订单编号", value: result.order_id },
          { label: "新收货地址", value: result.new_address },
          { label: "申请单号", value: result.address_request_id },
          {
            label: "申请状态",
            value:
              result.address_request_status === "pending" ? "待处理" : result.address_request_status,
          },
          { label: "处理结果", value: OUTCOME_LABELS[result.outcome] || "申请已记录" },
          { label: "请求编号", value: result.request_id },
        ],
      };
    }

    if (result.found === false) {
      return {
        kicker: "ORDER LOOKUP",
        title: "未找到对应订单",
        tone: "warning",
        message: `订单库中没有编号为 ${result.order_id || "—"} 的订单，请核对后重试。`,
        details: [{ label: "查询订单", value: result.order_id }],
      };
    }

    if (typeof result.order_id === "string" && typeof result.status === "string") {
      return {
        kicker: "ORDER SNAPSHOT",
        title: "订单信息已查到",
        tone: "info",
        message: "已从只读订单库获取当前快照，以下信息不会因本次查询而改变。",
        details: [
          { label: "订单编号", value: result.order_id },
          {
            label: "订单状态",
            value: ORDER_STATUS_LABELS[result.status] || result.status,
          },
          {
            label: "订单金额",
            value: formatCents(result.amount_cents),
            monetary: true,
          },
          { label: "客户编号", value: result.customer_id },
          { label: "收货地址", value: result.address },
          {
            label: "活跃退款",
            value: result.active_refund_status
              ? statusLabel(result.active_refund_status)
              : "无",
          },
        ],
      };
    }

    if (ticket.status === "rejected" || result.status === "denied") {
      const reason = result.reason || "denied";
      return {
        kicker: "POLICY DECISION",
        title: "请求未通过策略校验",
        tone: "danger",
        message:
          result.message ||
          "本次请求已被策略门拦截，没有产生退款、地址申请或其他业务写入。",
        details: [
          { label: "判定结果", value: "未放行" },
          { label: "策略原因", value: POLICY_REASON_LABELS[reason] || reason },
        ],
      };
    }

    if (result.status === "rejected") {
      return {
        kicker: "HUMAN DECISION",
        title: "申请已被人工拒绝",
        tone: "danger",
        message: result.message || "审批人拒绝了本次申请，相关操作已终止且未执行。",
        details: [
          { label: "申请状态", value: "已拒绝" },
          { label: "拒绝原因", value: result.reason || "审批未通过" },
        ],
      };
    }

    if (ticket.status === "needs_human" || result.status === "handoff") {
      const reason = result.reason || "requires_manual_review";
      return {
        kicker: "MANUAL HANDOFF",
        title: "已转交人工进一步处理",
        tone: "warning",
        message:
          result.message || "当前情况不适合自动继续，系统已停止自动执行并转交人工处理。",
        details: [
          { label: "当前状态", value: "待人工介入" },
          { label: "转交原因", value: POLICY_REASON_LABELS[reason] || reason },
        ],
      };
    }

    if (typeof result.message === "string") {
      return {
        kicker: "ADDITIONAL INFO",
        title: "需要补充信息或人工确认",
        tone: "warning",
        message: result.message,
        details: [
          { label: "工单状态", value: statusLabel(ticket.status) },
          { label: "建议", value: "补充订单号、金额或更具体的诉求后重新提交" },
        ],
      };
    }

    return {
      kicker: "PROCESS RECEIPT",
      title: "工单已受理",
      tone: "neutral",
      message: "系统已经记录本次请求，目前暂未返回更多结构化处理信息。",
      details: [
        { label: "工单状态", value: statusLabel(ticket.status) },
        {
          label: "审批状态",
          value: APPROVAL_LABELS[ticket.approval_status] || "暂无",
        },
      ],
    };
  }

  function renderApproval(ticket, previousTicketId) {
    const approval = ticket.approval;
    const shouldShow =
      ticket.status === "pending_approval" && isObject(approval);
    elements.approvalSection.hidden = !shouldShow;
    if (!shouldShow) {
      return;
    }

    if (previousTicketId !== ticket.ticket_id) {
      elements.approvalReason.value = "";
    }
    setFeedback(elements.approvalFeedback, "");

    const args = isObject(approval.tool_args) ? approval.tool_args : {};
    const toolName = approval.tool_name || "";
    const toolLabel = TOOL_LABELS[toolName] || "受控操作";
    const orderId = args.order_id || "—";
    const amount = formatCents(args.amount_cents);

    elements.approvalSummary.textContent =
      toolName === "request_refund"
        ? `系统希望为订单 ${orderId} 执行退款 ${amount}。该操作超过自动处理阈值，必须由审批人确认后才能继续。`
        : `系统希望为订单 ${orderId} 执行「${toolLabel}」。该操作需要人工确认，批准后会重新校验订单状态。`;

    const facts = [
      { label: "操作类型", value: toolLabel },
      { label: "订单编号", value: orderId },
    ];
    if (args.amount_cents !== undefined) {
      facts.push({ label: "退款金额", value: amount });
    }
    facts.push({
      label: "策略判定",
      value:
        POLICY_REASON_LABELS[approval.policy_decision?.reason] ||
        approval.policy_decision?.reason ||
        "需要人工审批",
    });

    const fragment = document.createDocumentFragment();
    for (const fact of facts) {
      const wrapper = document.createElement("div");
      const term = document.createElement("dt");
      const description = document.createElement("dd");
      term.textContent = fact.label;
      description.textContent = fact.value;
      wrapper.append(term, description);
      fragment.append(wrapper);
    }
    elements.approvalFacts.replaceChildren(fragment);
    updateApprovalSubmit();
  }

  async function requestJSON(url, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set("Accept", "application/json");
    if (options.body !== undefined && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }

    let response;
    try {
      response = await fetch(url, { ...options, headers });
    } catch {
      throw new ApiError("无法连接服务，请确认后端已启动后重试。", 0);
    }

    let payload = null;
    try {
      payload = await response.json();
    } catch {
      // A proxy or server error may not include a JSON body.
    }

    if (!response.ok) {
      throw new ApiError(formatApiError(response.status, payload), response.status);
    }
    return payload;
  }

  function formatApiError(status, payload) {
    const detail = payload?.detail;
    if (status === 401) {
      return "审批令牌无效，或服务端尚未配置审批令牌。";
    }
    if (status === 404) {
      return "没有找到对应工单。";
    }
    if (status === 409) {
      return "工单当前状态已变化，请刷新后重试。";
    }
    if (status === 422) {
      return "提交内容不符合要求，请检查必填项与长度后重试。";
    }
    if (status >= 500) {
      return "服务暂时无法完成处理，请稍后重试。";
    }
    if (typeof detail === "string" && detail) {
      return detail;
    }
    return `请求未成功（HTTP ${status}）。`;
  }

  function userFacingError(error) {
    if (error instanceof ApiError) {
      return error.message;
    }
    return "操作未完成，请稍后重试。";
  }

  async function checkHealth() {
    elements.serviceCard.dataset.state = "checking";
    elements.serviceStatus.textContent = "正在连接服务";
    elements.retryHealth.classList.add("is-spinning");

    try {
      const response = await fetch("/health", {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      if (!response.ok) {
        throw new Error("health check failed");
      }
      elements.serviceCard.dataset.state = "online";
      elements.serviceStatus.textContent = "服务运行正常";
    } catch {
      elements.serviceCard.dataset.state = "offline";
      elements.serviceStatus.textContent = "暂时无法连接服务";
    } finally {
      elements.retryHealth.classList.remove("is-spinning");
    }
  }

  function setButtonLoading(button, loading) {
    button.classList.toggle("is-loading", loading);
    button.disabled = loading;
    button.setAttribute("aria-busy", String(loading));
  }

  function setFeedback(element, message) {
    element.textContent = message;
    element.hidden = !message;
  }

  function showFieldError(input, errorElement, message) {
    input.setAttribute("aria-invalid", "true");
    setFeedback(errorElement, message);
  }

  function clearFieldError(input, errorElement) {
    input.removeAttribute("aria-invalid");
    setFeedback(errorElement, "");
  }

  function showToast(message, tone = "success") {
    const toast = document.createElement("div");
    const id = ++toastSequence;
    toast.className = "toast";
    toast.dataset.tone = tone;
    toast.dataset.toastId = String(id);
    toast.textContent = message;
    elements.toastRegion.append(toast);

    window.setTimeout(() => {
      toast.classList.add("is-leaving");
      window.setTimeout(() => toast.remove(), 190);
    }, 3600);
  }

  async function copyText(value) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(value);
        return true;
      }
      const field = document.createElement("textarea");
      field.value = value;
      field.setAttribute("readonly", "");
      field.style.position = "fixed";
      field.style.opacity = "0";
      document.body.append(field);
      field.select();
      const copied = document.execCommand("copy");
      field.remove();
      return copied;
    } catch {
      return false;
    }
  }

  function updateTicketQuery(ticketId) {
    try {
      const url = new URL(window.location.href);
      url.searchParams.set("ticket", ticketId);
      url.hash = "";
      window.history.replaceState(null, "", url);
    } catch {
      // Keeping the ticket visible in the page is sufficient if history is unavailable.
    }
  }

  function formatCents(value) {
    if (!Number.isSafeInteger(value)) {
      return "—";
    }
    const sign = value < 0 ? "-" : "";
    const absolute = Math.abs(value);
    const yuan = Math.floor(absolute / 100);
    const fen = String(absolute % 100).padStart(2, "0");
    return `${sign}¥${yuan.toLocaleString("zh-CN")}.${fen}`;
  }

  function statusLabel(status) {
    return (
      TICKET_STATUS[status]?.label ||
      APPROVAL_LABELS[status] ||
      ORDER_STATUS_LABELS[status] ||
      status ||
      "—"
    );
  }

  function shortTicketId(ticketId) {
    return ticketId.startsWith("TKT-") ? ticketId.slice(-8) : ticketId;
  }

  function isObject(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }

  document.addEventListener("DOMContentLoaded", initialize);
})();
