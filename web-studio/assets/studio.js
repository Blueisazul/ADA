/* ADA Developer Studio UI (AD-08) — 100% Local, Zero CDN, WCAG 2.2 AA, Strict XSS-Safe DOM */
(function () {
  "use strict";

  const state = {
    token: "",
    sessionId: null,
    activeJobId: null,
    activeFilePath: null,
    lastSequence: 0,
    ws: null,
    streamBubble: null,
    sending: false,
  };

  const el = {
    html: document.documentElement,
    btnToggleSidebar: document.getElementById("btn-toggle-sidebar"),
    sidebar: document.getElementById("workspace-sidebar"),
    mainChat: document.getElementById("main-chat"),
    codeTerminalPanel: document.getElementById("code-terminal-panel"),
    workspaceBadge: document.getElementById("workspace-badge"),
    tokenInput: document.getElementById("token-input"),
    sessionSelect: document.getElementById("session-select"),
    btnNewSession: document.getElementById("btn-new-session"),
    modeSelect: document.getElementById("mode-select"),
    btnThemeToggle: document.getElementById("btn-theme-toggle"),
    connStatus: document.getElementById("conn-status"),
    globalErrorBanner: document.getElementById("global-error-banner"),
    globalErrorText: document.getElementById("global-error-text"),
    btnDismissError: document.getElementById("btn-dismiss-error"),
    tabFiles: document.getElementById("tab-files"),
    tabGit: document.getElementById("tab-git"),
    btnRefreshWs: document.getElementById("btn-refresh-ws"),
    fileTree: document.getElementById("file-tree"),
    gitPane: document.getElementById("git-pane"),
    gitBranch: document.getElementById("git-branch"),
    gitStatus: document.getElementById("git-status"),
    gitDiff: document.getElementById("git-diff"),
    jobPill: document.getElementById("job-pill"),
    btnCancelJob: document.getElementById("btn-cancel-job"),
    approvalsPanel: document.getElementById("approvals-panel"),
    approvalsList: document.getElementById("approvals-list"),
    planPanel: document.getElementById("plan-panel"),
    planStateBadge: document.getElementById("plan-state-badge"),
    goalStatusBadge: document.getElementById("goal-status-badge"),
    goalActionBadge: document.getElementById("goal-action-badge"),
    goalRecommendationBanner: document.getElementById("goal-recommendation-banner"),
    goalCriteriaSection: document.getElementById("goal-criteria-section"),
    goalCriteriaList: document.getElementById("goal-criteria-list"),
    goalVerificationsSection: document.getElementById("goal-verifications-section"),
    goalVerificationsList: document.getElementById("goal-verifications-list"),
    planGoal: document.getElementById("plan-goal"),
    planSteps: document.getElementById("plan-steps"),
    chatMessages: document.getElementById("chat-messages"),
    promptForm: document.getElementById("prompt-form"),
    promptInput: document.getElementById("prompt-input"),
    btnSend: document.getElementById("btn-send"),
    viewerFilename: document.getElementById("viewer-filename"),
    viewerMeta: document.getElementById("viewer-meta"),
    fileViewer: document.getElementById("file-viewer"),
    terminalConsole: document.getElementById("terminal-console"),
    btnClearConsole: document.getElementById("btn-clear-console"),
    toastRegion: document.getElementById("toast-region"),
    mobTabExplorer: document.getElementById("mob-tab-explorer"),
    mobTabChat: document.getElementById("mob-tab-chat"),
    mobTabCode: document.getElementById("mob-tab-code"),
    surfaceDev: document.getElementById("surface-dev"),
    surfaceData: document.getElementById("surface-data"),
    devStudioGrid: document.getElementById("dev-studio-grid"),
    dkView: document.getElementById("data-knowledge-view"),
    btnDkRefresh: document.getElementById("btn-dk-refresh"),
    dkIngestForm: document.getElementById("dk-ingest-form"),
    dkIngestPath: document.getElementById("dk-ingest-path"),
    btnDkIngest: document.getElementById("btn-dk-ingest"),
    dkDocsList: document.getElementById("dk-docs-list"),
    dkDatasetForm: document.getElementById("dk-dataset-form"),
    dkDatasetPath: document.getElementById("dk-dataset-path"),
    dkDatasetName: document.getElementById("dk-dataset-name"),
    btnDkRegisterDs: document.getElementById("btn-dk-register-ds"),
    dkDatasetsList: document.getElementById("dk-datasets-list"),
    dkSearchForm: document.getElementById("dk-search-form"),
    dkSearchInput: document.getElementById("dk-search-input"),
    btnDkSearch: document.getElementById("btn-dk-search"),
    dkSearchMode: document.getElementById("dk-search-mode"),
    dkCitationsBadge: document.getElementById("dk-citations-badge"),
    dkRagAnswer: document.getElementById("dk-rag-answer"),
    dkCitationsList: document.getElementById("dk-citations-list"),
    dkSqlForm: document.getElementById("dk-sql-form"),
    dkSqlInput: document.getElementById("dk-sql-input"),
    dkChartType: document.getElementById("dk-chart-type"),
    btnDkRunSql: document.getElementById("btn-dk-run-sql"),
    dkQueryMeta: document.getElementById("dk-query-meta"),
    dkChartContainer: document.getElementById("dk-chart-container"),
    dkTableContainer: document.getElementById("dk-table-container"),
    dkProfileView: document.getElementById("dk-profile-view"),
  };

  /* ------------------------------------------------------------------------
     Theme & Notifications
     ------------------------------------------------------------------------ */
  function applyTheme(theme) {
    const clean = theme === "dark" ? "dark" : "light";
    el.html.setAttribute("data-theme", clean);
    el.btnThemeToggle.textContent = clean === "dark" ? "Light" : "Dark";
    el.btnThemeToggle.setAttribute("aria-pressed", String(clean === "dark"));
    try {
      localStorage.setItem("ada_studio_theme", clean);
    } catch (_e) {
      /* ignore storage restrictions */
    }
  }

  function showToast(message, variant) {
    const toast = document.createElement("div");
    toast.className = "toast " + (variant || "info");
    toast.textContent = message;
    el.toastRegion.appendChild(toast);
    setTimeout(() => {
      if (toast.parentNode) toast.parentNode.removeChild(toast);
    }, 4200);
  }

  function showError(message) {
    el.globalErrorText.textContent = message;
    el.globalErrorBanner.classList.remove("hidden");
    logConsole("ERROR: " + message, "err");
  }

  function clearError() {
    el.globalErrorText.textContent = "";
    el.globalErrorBanner.classList.add("hidden");
  }

  function setButtonLoading(btn, isLoading, idleLabel, loadingLabel) {
    btn.disabled = isLoading;
    btn.setAttribute("aria-busy", String(isLoading));
    if (idleLabel && loadingLabel) {
      btn.textContent = isLoading ? loadingLabel : idleLabel;
    }
  }

  /* ------------------------------------------------------------------------
     API Transport
     ------------------------------------------------------------------------ */
  function authHeaders() {
    const h = { "Content-Type": "application/json" };
    if (state.token) {
      h["Authorization"] = "Bearer " + state.token;
    }
    return h;
  }

  async function api(method, path, body) {
    const opts = { method, headers: authHeaders() };
    if (body !== undefined) {
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    if (!resp.ok) {
      const txt = await resp.text();
      if (resp.status === 401) {
        el.tokenInput.setAttribute("aria-invalid", "true");
      }
      throw new Error(resp.status + ": " + txt);
    }
    el.tokenInput.removeAttribute("aria-invalid");
    return resp.json();
  }

  /* ------------------------------------------------------------------------
     Safe DOM Helpers (textContent only — Strictly XSS-Safe)
     ------------------------------------------------------------------------ */
  function logConsole(text, level) {
    const line = document.createElement("div");
    line.className = "term-line " + (level || "");
    const ts = new Date().toLocaleTimeString();
    line.textContent = "[" + ts + "] " + text;
    el.terminalConsole.appendChild(line);
    el.terminalConsole.scrollTop = el.terminalConsole.scrollHeight;
  }

  function renderEmptyState(container, message) {
    container.textContent = "";
    const box = document.createElement("div");
    box.className = "empty-state";
    box.textContent = message;
    container.appendChild(box);
  }

  function appendChat(role, text) {
    const empty = el.chatMessages.querySelector(".empty-state");
    if (empty) empty.remove();

    const article = document.createElement("article");
    article.className = "msg " + role;

    const label = document.createElement("span");
    label.className = "msg-role";
    label.textContent = role === "user" ? "You" : "ADA";

    const body = document.createElement("div");
    body.className = "msg-body";
    body.textContent = text;

    article.appendChild(label);
    article.appendChild(body);
    el.chatMessages.appendChild(article);
    el.chatMessages.scrollTop = el.chatMessages.scrollHeight;
    return body;
  }

  function renderDiffNodes(container, diffText) {
    container.textContent = "";
    const raw = String(diffText || "").trim();
    if (!raw) {
      const empty = document.createElement("span");
      empty.className = "diff-ctx";
      empty.textContent = "No unstaged changes.";
      container.appendChild(empty);
      return;
    }
    const lines = raw.split("\n");
    for (const line of lines) {
      const span = document.createElement("span");
      if (line.startsWith("+") && !line.startsWith("+++")) {
        span.className = "diff-add";
      } else if (line.startsWith("-") && !line.startsWith("---")) {
        span.className = "diff-del";
      } else if (line.startsWith("@@")) {
        span.className = "diff-hunk";
      } else {
        span.className = "diff-ctx";
      }
      span.textContent = line;
      container.appendChild(span);
    }
  }

  /* ------------------------------------------------------------------------
     Workspace Explorer & Git
     ------------------------------------------------------------------------ */
  async function loadHealth() {
    try {
      const h = await fetch("/health").then((r) => r.json());
      el.workspaceBadge.textContent = h.workspace || "workspace";
    } catch (err) {
      showError("Health check failed: " + err.message);
    }
  }

  async function loadWorkspaceTree() {
    el.fileTree.setAttribute("aria-busy", "true");
    try {
      const data = await api("GET", "/api/v1/workspace/tree?max_depth=4");
      el.fileTree.textContent = "";
      const entries = data.entries || [];
      if (!entries.length) {
        renderEmptyState(el.fileTree, "Workspace is empty.");
        return;
      }
      const renderEntries = (items, depth) => {
        for (const entry of items) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "tree-item" + (entry.type === "dir" ? " tree-dir" : "");
          btn.style.paddingLeft = (depth * 14 + 8) + "px";
          btn.textContent = (entry.type === "dir" ? "▸ " : "  ") + entry.name;
          btn.title = entry.path;
          btn.setAttribute("aria-label", (entry.type === "dir" ? "Directory " : "Open file ") + entry.path);
          if (entry.path === state.activeFilePath) {
            btn.setAttribute("aria-current", "page");
          }
          if (entry.type === "file") {
            btn.addEventListener("click", () => openFile(entry.path));
          }
          el.fileTree.appendChild(btn);
          if (entry.children && entry.children.length) {
            renderEntries(entry.children, depth + 1);
          }
        }
      };
      renderEntries(entries, 0);
    } catch (err) {
      renderEmptyState(el.fileTree, "Unable to load workspace tree (" + err.message + ")");
    } finally {
      el.fileTree.setAttribute("aria-busy", "false");
    }
  }

  async function openFile(relPath) {
    state.activeFilePath = relPath;
    el.viewerFilename.textContent = relPath;
    el.viewerMeta.textContent = "Loading…";
    el.fileViewer.setAttribute("aria-busy", "true");
    try {
      const data = await api("GET", "/api/v1/workspace/file?path=" + encodeURIComponent(relPath));
      el.viewerFilename.textContent = data.path;
      el.viewerMeta.textContent = data.size + " bytes" + (data.truncated ? " (truncated)" : "");
      const lines = String(data.content || "").split("\n");
      const numbered = lines.map((line, i) => String(i + 1).padStart(4, " ") + " │ " + line).join("\n");
      el.fileViewer.textContent = numbered;
      loadWorkspaceTree();
      setMobileView("code");
    } catch (err) {
      el.viewerMeta.textContent = "Access denied or unavailable";
      el.fileViewer.textContent = "Cannot open file: " + err.message;
      showToast("Could not open " + relPath, "err");
    } finally {
      el.fileViewer.setAttribute("aria-busy", "false");
    }
  }

  async function loadGitStatus() {
    el.gitPane.setAttribute("aria-busy", "true");
    try {
      const data = await api("GET", "/api/v1/workspace/git");
      if (!data.is_git_repo) {
        el.gitBranch.textContent = "Not a Git repository";
        el.gitStatus.textContent = "No Git repository detected in this workspace.";
        renderDiffNodes(el.gitDiff, "");
        return;
      }
      el.gitBranch.textContent = "Branch: " + (data.branch || "(detached)");
      el.gitStatus.textContent = data.status || "Working tree clean.";
      renderDiffNodes(el.gitDiff, data.diff || "");
    } catch (err) {
      el.gitBranch.textContent = "Git status unavailable";
      el.gitStatus.textContent = err.message;
    } finally {
      el.gitPane.setAttribute("aria-busy", "false");
    }
  }

  /* ------------------------------------------------------------------------
     Approvals & Active Plan
     ------------------------------------------------------------------------ */
  async function refreshApprovals() {
    if (!state.sessionId) return;
    try {
      const data = await api("GET", "/api/v1/sessions/" + encodeURIComponent(state.sessionId) + "/approvals");
      const items = data.approvals || [];
      el.approvalsList.textContent = "";
      if (!items.length) {
        el.approvalsPanel.classList.add("hidden");
        return;
      }
      el.approvalsPanel.classList.remove("hidden");
      for (const req of items) {
        const card = document.createElement("div");
        card.className = "approval-card";

        const title = document.createElement("div");
        title.className = "approval-card-header";
        title.textContent = "[" + req.target_type + "] " + req.target_name + " (" + req.request_id + ")";
        card.appendChild(title);

        const pre = document.createElement("pre");
        pre.className = "code-block";
        pre.textContent = JSON.stringify(req.details || {}, null, 2);
        card.appendChild(pre);

        const actions = document.createElement("div");
        actions.className = "approval-actions";

        const btnApprove = document.createElement("button");
        btnApprove.type = "button";
        btnApprove.className = "btn success small";
        btnApprove.textContent = "Approve Action";
        btnApprove.setAttribute("aria-label", "Approve " + req.target_name + " request " + req.request_id);
        btnApprove.addEventListener("click", () => resolveApproval(req.request_id, true, btnApprove));

        const btnReject = document.createElement("button");
        btnReject.type = "button";
        btnReject.className = "btn danger small";
        btnReject.textContent = "Reject Action";
        btnReject.setAttribute("aria-label", "Reject " + req.target_name + " request " + req.request_id);
        btnReject.addEventListener("click", () => resolveApproval(req.request_id, false, btnReject));

        actions.appendChild(btnApprove);
        actions.appendChild(btnReject);
        card.appendChild(actions);
        el.approvalsList.appendChild(card);
      }
    } catch (err) {
      logConsole("Approval refresh error: " + err.message, "err");
    }
  }

  async function resolveApproval(requestId, approved, triggerBtn) {
    if (!state.sessionId) return;
    if (triggerBtn) setButtonLoading(triggerBtn, true);
    try {
      await api("POST", "/api/v1/approvals/" + encodeURIComponent(requestId), {
        session_id: state.sessionId,
        approved: Boolean(approved),
      });
      const label = approved ? "APPROVED" : "REJECTED";
      logConsole("Approval " + requestId + " -> " + label, approved ? "ok" : "err");
      showToast("Approval " + requestId + " " + label.toLowerCase(), approved ? "ok" : "warn");
      await refreshApprovals();
    } catch (err) {
      showError("Failed to resolve approval: " + err.message);
    } finally {
      if (triggerBtn) setButtonLoading(triggerBtn, false);
    }
  }

  function statusBadgeClass(status) {
    const s = String(status || "").toUpperCase();
    if (s === "FULFILLED" || s === "SATISFIED" || s === "COMPLETE") return "badge status-ok";
    if (s === "UNFULFILLED" || s === "UNSATISFIED" || s === "FAILED") return "badge status-fail";
    if (s === "PARTIALLY_FULFILLED" || s === "UNKNOWN" || s === "REPLAN" || s === "WAIT_FOR_USER") return "badge status-warn";
    return "badge";
  }

  function renderPlan(plan, goalDomain, goalEvaluation, verificationSummary) {
    if (!plan && !goalDomain && !goalEvaluation) {
      el.planPanel.classList.add("hidden");
      return;
    }
    el.planPanel.classList.remove("hidden");
    const planMeta = (plan && plan.metadata) || {};
    const effGoal = goalDomain || planMeta.goal_domain || null;
    const effEval = goalEvaluation || planMeta.goal_evaluation || null;
    const effVerifs = verificationSummary || planMeta.verification_summary || [];

    el.planStateBadge.textContent = (plan && plan.state) || "DRAFT";
    el.planGoal.textContent = (effGoal && effGoal.statement) || (plan && plan.goal) || "";

    const gStatus = (effEval && effEval.status) || (effGoal && effGoal.status) || "PENDING";
    el.goalStatusBadge.textContent = gStatus;
    el.goalStatusBadge.className = statusBadgeClass(gStatus);

    const recAction = effEval && effEval.recommended_action;
    if (recAction) {
      el.goalActionBadge.textContent = recAction;
      el.goalActionBadge.className = statusBadgeClass(recAction);
      el.goalActionBadge.classList.remove("hidden");
    } else {
      el.goalActionBadge.classList.add("hidden");
    }

    if (recAction === "REPLAN" || recAction === "WAIT_FOR_USER") {
      const prefix = recAction === "REPLAN" ? "Replanning recommended: " : "Human intervention required: ";
      el.goalRecommendationBanner.textContent = prefix + (effEval.rationale || "Review criteria and evidence.");
      el.goalRecommendationBanner.classList.remove("hidden");
    } else {
      el.goalRecommendationBanner.classList.add("hidden");
    }

    const evalMap = {};
    for (const ev of (effEval && effEval.evaluations) || []) {
      evalMap[ev.criterion_id] = ev;
    }
    const criteria = (effGoal && effGoal.criteria) || [];
    el.goalCriteriaList.textContent = "";
    if (criteria.length) {
      el.goalCriteriaSection.classList.remove("hidden");
      for (const crit of criteria) {
        const ev = evalMap[crit.criterion_id];
        const st = ev ? ev.status : "PENDING";
        const evidenceStr = ev && ev.evidence_ids && ev.evidence_ids.length
          ? " · evidence: " + ev.evidence_ids.join(", ")
          : "";
        const li = document.createElement("li");
        li.textContent = "[" + st + "] (" + crit.criterion_id + " · " + crit.criteria_type + ") " + crit.description + evidenceStr;
        el.goalCriteriaList.appendChild(li);
      }
    } else {
      el.goalCriteriaSection.classList.add("hidden");
    }

    el.planSteps.textContent = "";
    for (const step of (plan && plan.steps) || []) {
      const cids = step.criterion_ids && step.criterion_ids.length ? " → " + step.criterion_ids.join(", ") : "";
      const li = document.createElement("li");
      li.textContent = "[" + (step.status || "PENDING") + "] " + (step.objective || step.id) + cids;
      el.planSteps.appendChild(li);
    }

    el.goalVerificationsList.textContent = "";
    if (effVerifs.length) {
      el.goalVerificationsSection.classList.remove("hidden");
      for (const v of effVerifs) {
        const li = document.createElement("li");
        const tag = v.passed ? "PASS" : "FAIL";
        const cidTag = v.criterion_id ? " (" + v.criterion_id + ")" : "";
        li.textContent = "[" + tag + "] " + (v.name || v.check_id) + cidTag + (v.details ? " — " + v.details : "");
        el.goalVerificationsList.appendChild(li);
      }
    } else {
      el.goalVerificationsSection.classList.add("hidden");
    }
  }

  /* ------------------------------------------------------------------------
     WebSocket Live Stream & Session Management
     ------------------------------------------------------------------------ */
  function handleStreamEvent(ev) {
    if (ev.sequence && ev.sequence > state.lastSequence) {
      state.lastSequence = ev.sequence;
    }
    const t = ev.type;
    const p = ev.payload || {};

    if (t === "token_delta") {
      if (!state.streamBubble) {
        state.streamBubble = appendChat("assistant", "");
      }
      state.streamBubble.textContent += (p.delta || "");
      el.chatMessages.scrollTop = el.chatMessages.scrollHeight;
      return;
    }

    if (t === "job_queued" || t === "job_started") {
      state.activeJobId = p.job_id || state.activeJobId;
      el.jobPill.textContent = t === "job_queued" ? "Queued" : "Running…";
      el.btnCancelJob.disabled = false;
      logConsole("Job " + (p.job_id || "") + ": " + t, "info");
    } else if (t === "job_completed" || t === "job_failed" || t === "job_cancelled") {
      state.streamBubble = null;
      state.activeJobId = null;
      const nice = t.replace("job_", "").toUpperCase();
      el.jobPill.textContent = nice;
      el.btnCancelJob.disabled = true;
      logConsole("Job " + (p.job_id || "") + ": " + nice + (p.error ? " — " + p.error : ""), t === "job_completed" ? "ok" : "err");
      if (t === "job_failed" && p.error) {
        showToast("Job failed: " + String(p.error).slice(0, 120), "err");
      }
      loadSessionDetails(state.sessionId);
      loadWorkspaceTree();
      loadGitStatus();
    } else if (t === "state_change" && p.change_type === "approval_requested") {
      logConsole("Approval requested: " + (p.tool_name || p.target_type) + " (" + p.request_id + ")", "info");
      showToast("Approval required for " + (p.tool_name || p.target_type), "warn");
      refreshApprovals();
    } else if (t === "state_change" && p.change_type === "goal_evaluated") {
      const gEval = p.goal_evaluation || {};
      logConsole("Goal evaluated: " + (gEval.status || "UNKNOWN") + " (" + (gEval.recommended_action || "") + ")", gEval.status === "FULFILLED" ? "ok" : "info");
      loadSessionDetails(state.sessionId);
    } else if (t === "tool_call" || t === "tool_result" || t === "tool_error") {
      logConsole("[" + t + "] " + (p.message || p.tool || "") + (p.result ? " -> " + String(p.result).slice(0, 240) : ""), t === "tool_error" ? "err" : "info");
    } else if (t === "verification_pass" || t === "verification_fail") {
      logConsole("[" + t + "] " + JSON.stringify(p), t === "verification_pass" ? "ok" : "err");
    }
  }

  function connectWebSocket(sessionId) {
    if (state.ws) {
      state.ws.close();
      state.ws = null;
    }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const qs = new URLSearchParams({ after_sequence: String(state.lastSequence) });
    if (state.token) {
      qs.set("token", state.token);
    }
    const ws = new WebSocket(proto + "//" + location.host + "/api/v1/sessions/" + encodeURIComponent(sessionId) + "/ws?" + qs.toString());
    state.ws = ws;
    ws.onopen = () => {
      el.connStatus.textContent = "Connected";
      el.connStatus.className = "status-pill connected";
      clearError();
    };
    ws.onclose = () => {
      el.connStatus.textContent = "Disconnected";
      el.connStatus.className = "status-pill disconnected";
    };
    ws.onerror = () => {
      el.connStatus.textContent = "Connection Error";
      el.connStatus.className = "status-pill error";
    };
    ws.onmessage = (msg) => {
      try {
        const parsed = JSON.parse(msg.data);
        if (parsed.type !== "heartbeat" && parsed.type !== "pong") {
          handleStreamEvent(parsed);
        }
      } catch (err) {
        logConsole("Stream parse error: " + err.message, "err");
      }
    };
  }

  async function loadSessionDetails(sessionId) {
    if (!sessionId) return;
    try {
      const data = await api("GET", "/api/v1/sessions/" + encodeURIComponent(sessionId));
      el.modeSelect.value = data.active_mode || "CODE";
      renderPlan(data.active_plan, data.goal_domain, data.goal_evaluation, data.verification_summary);
      const msgs = (data.messages || []).filter((m) => (m.role === "user" || m.role === "assistant") && m.content);
      el.chatMessages.textContent = "";
      if (!msgs.length) {
        renderEmptyState(
          el.chatMessages,
          "Session ready (" + (data.active_mode || "CODE") + "). Send a prompt to begin."
        );
      } else {
        for (const m of msgs) {
          appendChat(m.role, String(m.content));
        }
      }
      await refreshApprovals();
    } catch (err) {
      showError("Load session failed: " + err.message);
    }
  }

  async function loadSessions(autoCreate) {
    try {
      const data = await api("GET", "/api/v1/sessions");
      const sessions = data.sessions || [];
      el.sessionSelect.textContent = "";
      for (const s of sessions) {
        const opt = document.createElement("option");
        opt.value = s.session_id;
        opt.textContent = s.session_id.slice(0, 14) + " (" + s.active_mode + ")";
        el.sessionSelect.appendChild(opt);
      }
      if (!sessions.length && autoCreate) {
        await createNewSession();
        return;
      }
      if (sessions.length && !state.sessionId) {
        selectSession(sessions[0].session_id);
      }
    } catch (err) {
      showError("Session list failed: " + err.message);
    }
  }

  async function createNewSession() {
    setButtonLoading(el.btnNewSession, true, "+ New Session", "Creating…");
    try {
      const created = await api("POST", "/api/v1/sessions", { mode: el.modeSelect.value || "CODE" });
      await loadSessions(false);
      selectSession(created.session_id);
      logConsole("Created session " + created.session_id + " (" + created.active_mode + ")", "ok");
      showToast("Session created (" + created.active_mode + ")", "ok");
    } catch (err) {
      showError("Create session failed: " + err.message);
    } finally {
      setButtonLoading(el.btnNewSession, false, "+ New Session", "Creating…");
    }
  }

  function selectSession(sessionId) {
    state.sessionId = sessionId;
    state.lastSequence = 0;
    state.streamBubble = null;
    el.sessionSelect.value = sessionId;
    loadSessionDetails(sessionId);
    connectWebSocket(sessionId);
  }

  /* ------------------------------------------------------------------------
     Responsive & Keyboard Navigation
     ------------------------------------------------------------------------ */
  function switchSidebarTab(which) {
    const isFiles = which === "files";
    el.tabFiles.setAttribute("aria-selected", String(isFiles));
    el.tabFiles.tabIndex = isFiles ? 0 : -1;
    el.tabGit.setAttribute("aria-selected", String(!isFiles));
    el.tabGit.tabIndex = isFiles ? -1 : 0;
    el.fileTree.classList.toggle("hidden", !isFiles);
    el.gitPane.classList.toggle("hidden", isFiles);
    if (!isFiles) loadGitStatus();
  }

  function setMobileView(view) {
    const map = {
      explorer: [el.sidebar, el.mobTabExplorer],
      chat: [el.mainChat, el.mobTabChat],
      code: [el.codeTerminalPanel, el.mobTabCode],
    };
    for (const [key, pair] of Object.entries(map)) {
      const active = key === view;
      pair[0].setAttribute("data-mobile-hidden", String(!active));
      pair[1].setAttribute("aria-selected", String(active));
    }
  }

  function toggleSidebarDrawer(forceState) {
    const next = forceState !== undefined ? forceState : !el.sidebar.classList.contains("drawer-open");
    el.sidebar.classList.toggle("drawer-open", next);
    el.btnToggleSidebar.setAttribute("aria-expanded", String(next));
  }

  /* ------------------------------------------------------------------------
     Event Wiring
     ------------------------------------------------------------------------ */
  el.btnThemeToggle.addEventListener("click", () => {
    const curr = el.html.getAttribute("data-theme");
    applyTheme(curr === "dark" ? "light" : "dark");
  });

  el.btnToggleSidebar.addEventListener("click", () => toggleSidebarDrawer());
  el.btnDismissError.addEventListener("click", clearError);

  el.tokenInput.addEventListener("change", () => {
    state.token = el.tokenInput.value.trim();
    clearError();
    loadSessions(true);
    loadWorkspaceTree();
    loadGitStatus();
  });

  el.btnNewSession.addEventListener("click", createNewSession);
  el.sessionSelect.addEventListener("change", () => selectSession(el.sessionSelect.value));

  el.modeSelect.addEventListener("change", async () => {
    if (!state.sessionId) return;
    try {
      await api("PATCH", "/api/v1/sessions/" + encodeURIComponent(state.sessionId) + "/mode", {
        mode: el.modeSelect.value,
      });
      logConsole("Mode changed to " + el.modeSelect.value, "info");
      showToast("Governance mode set to " + el.modeSelect.value, "info");
    } catch (err) {
      showError("Mode change failed: " + err.message);
    }
  });

  async function submitPrompt() {
    const prompt = el.promptInput.value.trim();
    if (!prompt || !state.sessionId || state.sending) return;
    state.sending = true;
    setButtonLoading(el.btnSend, true, "Send Prompt", "Sending…");
    el.promptInput.value = "";
    appendChat("user", prompt);
    state.streamBubble = null;
    try {
      const job = await api("POST", "/api/v1/sessions/" + encodeURIComponent(state.sessionId) + "/messages", { prompt });
      state.activeJobId = job.job_id;
      el.btnCancelJob.disabled = false;
      el.jobPill.textContent = "Queued";
    } catch (err) {
      showError("Message submit failed: " + err.message);
    } finally {
      state.sending = false;
      setButtonLoading(el.btnSend, false, "Send Prompt", "Sending…");
    }
  }

  el.promptForm.addEventListener("submit", (e) => {
    e.preventDefault();
    submitPrompt();
  });

  el.promptInput.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      submitPrompt();
    }
  });

  el.btnCancelJob.addEventListener("click", async () => {
    if (!state.activeJobId) return;
    setButtonLoading(el.btnCancelJob, true, "Cancel Job", "Cancelling…");
    try {
      await api("POST", "/api/v1/jobs/" + encodeURIComponent(state.activeJobId) + "/cancel", {});
      logConsole("Cancellation requested for " + state.activeJobId, "info");
      showToast("Job cancellation requested", "warn");
    } catch (err) {
      showError("Cancel failed: " + err.message);
    } finally {
      setButtonLoading(el.btnCancelJob, false, "Cancel Job", "Cancelling…");
    }
  });

  el.tabFiles.addEventListener("click", () => switchSidebarTab("files"));
  el.tabGit.addEventListener("click", () => switchSidebarTab("git"));

  [el.tabFiles, el.tabGit].forEach((tab) => {
    tab.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        const next = tab === el.tabFiles ? "git" : "files";
        switchSidebarTab(next);
        (next === "files" ? el.tabFiles : el.tabGit).focus();
      }
    });
  });

  el.mobTabExplorer.addEventListener("click", () => setMobileView("explorer"));
  el.mobTabChat.addEventListener("click", () => setMobileView("chat"));
  el.mobTabCode.addEventListener("click", () => setMobileView("code"));

  el.btnRefreshWs.addEventListener("click", () => {
    loadWorkspaceTree();
    loadGitStatus();
    showToast("Workspace refreshed", "info");
  });

  el.btnClearConsole.addEventListener("click", () => {
    el.terminalConsole.textContent = "";
    logConsole("Console cleared.", "info");
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      toggleSidebarDrawer(false);
      clearError();
    }
  });

  /* ------------------------------------------------------------------------
     Phase 4.4 — Data & Knowledge AI View Handlers (XSS-Safe DOM)
     ------------------------------------------------------------------------ */
  function switchProductSurface(surface) {
    const isData = surface === "data";
    el.surfaceDev.setAttribute("aria-selected", String(!isData));
    el.surfaceDev.tabIndex = isData ? -1 : 0;
    el.surfaceData.setAttribute("aria-selected", String(isData));
    el.surfaceData.tabIndex = isData ? 0 : -1;
    el.devStudioGrid.classList.toggle("hidden", isData);
    el.dkView.classList.toggle("hidden", !isData);
    if (isData) {
      loadDkDocuments();
      loadDkDatasets();
    }
  }

  async function loadDkDocuments() {
    try {
      const data = await api("GET", "/api/v1/knowledge/documents");
      const docs = data.documents || [];
      el.dkDocsList.textContent = "";
      if (!docs.length) {
        const li = document.createElement("li");
        li.className = "muted";
        li.textContent = "No documents ingested yet.";
        el.dkDocsList.appendChild(li);
        return;
      }
      for (const doc of docs) {
        const li = document.createElement("li");
        li.className = "dk-list-row";
        const span = document.createElement("span");
        span.textContent = doc.title + " (" + doc.source_path + " · " + doc.chunk_count + " chunks)";
        const btnDel = document.createElement("button");
        btnDel.type = "button";
        btnDel.className = "btn danger small";
        btnDel.textContent = "Remove";
        btnDel.setAttribute("aria-label", "Remove document " + doc.source_path);
        btnDel.addEventListener("click", async () => {
          try {
            await api("DELETE", "/api/v1/knowledge/documents/" + encodeURIComponent(doc.doc_id));
            showToast("Document removed", "info");
            loadDkDocuments();
          } catch (err) {
            showError("Delete document failed: " + err.message);
          }
        });
        li.appendChild(span);
        li.appendChild(btnDel);
        el.dkDocsList.appendChild(li);
      }
    } catch (err) {
      showError("Load documents failed: " + err.message);
    }
  }

  async function loadDkDatasets() {
    try {
      const data = await api("GET", "/api/v1/analytics/datasets");
      const list = data.datasets || [];
      el.dkDatasetsList.textContent = "";
      if (!list.length) {
        const li = document.createElement("li");
        li.className = "muted";
        li.textContent = "No datasets registered yet.";
        el.dkDatasetsList.appendChild(li);
        return;
      }
      for (const ds of list) {
        const li = document.createElement("li");
        li.className = "dk-list-row";
        const span = document.createElement("span");
        span.textContent = ds.name + " [" + ds.format + ", " + ds.row_count + " rows]";
        const btnProf = document.createElement("button");
        btnProf.type = "button";
        btnProf.className = "btn small";
        btnProf.textContent = "Profile";
        btnProf.setAttribute("aria-label", "Inspect profile of dataset " + ds.name);
        btnProf.addEventListener("click", () => {
          el.dkProfileView.textContent = JSON.stringify(ds, null, 2);
          if (!el.dkSqlInput.value.trim()) {
            el.dkSqlInput.value = "SELECT * FROM " + ds.name + " LIMIT 20";
          }
        });
        li.appendChild(span);
        li.appendChild(btnProf);
        el.dkDatasetsList.appendChild(li);
      }
    } catch (err) {
      showError("Load datasets failed: " + err.message);
    }
  }

  function renderSvgSafe(container, svgMarkup) {
    container.textContent = "";
    if (!svgMarkup) {
      renderEmptyState(container, "No chart generated for this query.");
      return;
    }
    const parser = new DOMParser();
    const doc = parser.parseFromString(svgMarkup, "image/svg+xml");
    const svgEl = doc.documentElement;
    if (svgEl && svgEl.nodeName.toLowerCase() === "svg") {
      container.appendChild(document.importNode(svgEl, true));
    } else {
      renderEmptyState(container, "Unable to parse local SVG chart.");
    }
  }

  function renderQueryTable(container, result) {
    container.textContent = "";
    const cols = result.columns || [];
    const rows = result.rows || [];
    if (!cols.length) {
      renderEmptyState(container, "Query returned no columns.");
      return;
    }
    const table = document.createElement("table");
    table.className = "dk-table";
    const thead = document.createElement("thead");
    const htr = document.createElement("tr");
    for (const col of cols) {
      const th = document.createElement("th");
      th.textContent = col;
      htr.appendChild(th);
    }
    thead.appendChild(htr);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    for (const row of rows) {
      const tr = document.createElement("tr");
      for (const cell of row) {
        const td = document.createElement("td");
        td.textContent = cell === null || cell === undefined ? "" : String(cell);
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    container.appendChild(table);
  }

  el.surfaceDev.addEventListener("click", () => switchProductSurface("dev"));
  el.surfaceData.addEventListener("click", () => switchProductSurface("data"));
  el.btnDkRefresh.addEventListener("click", () => {
    loadDkDocuments();
    loadDkDatasets();
    showToast("Knowledge & datasets refreshed", "info");
  });

  el.dkIngestForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const p = el.dkIngestPath.value.trim();
    if (!p) return;
    setButtonLoading(el.btnDkIngest, true, "Ingest Document", "Ingesting…");
    try {
      const res = await api("POST", "/api/v1/knowledge/ingest", { path: p });
      el.dkIngestPath.value = "";
      showToast(res.skipped_unchanged ? "Document unchanged (SHA-256 match)" : "Document ingested", "ok");
      loadDkDocuments();
    } catch (err) {
      showError("Ingest failed: " + err.message);
    } finally {
      setButtonLoading(el.btnDkIngest, false, "Ingest Document", "Ingesting…");
    }
  });

  el.dkDatasetForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const p = el.dkDatasetPath.value.trim();
    if (!p) return;
    const name = el.dkDatasetName.value.trim() || undefined;
    setButtonLoading(el.btnDkRegisterDs, true, "Register Dataset", "Registering…");
    try {
      const res = await api("POST", "/api/v1/analytics/datasets", { path: p, name });
      el.dkDatasetPath.value = "";
      el.dkDatasetName.value = "";
      el.dkProfileView.textContent = JSON.stringify(res.dataset, null, 2);
      showToast("Dataset registered: " + res.dataset.name, "ok");
      loadDkDatasets();
    } catch (err) {
      showError("Register dataset failed: " + err.message);
    } finally {
      setButtonLoading(el.btnDkRegisterDs, false, "Register Dataset", "Registering…");
    }
  });

  el.dkSearchForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = el.dkSearchInput.value.trim();
    if (!q) return;
    setButtonLoading(el.btnDkSearch, true, "Search Knowledge", "Searching…");
    try {
      const res = await api("POST", "/api/v1/knowledge/search", { query: q, top_k: 5 });
      el.dkSearchMode.textContent = String(res.mode || "bm25").toUpperCase();
      el.dkCitationsBadge.textContent = res.citations_verified ? "Citations Verified" : "Unverified";
      el.dkCitationsBadge.className = res.citations_verified ? "badge status-ok" : "badge status-warn";
      el.dkCitationsBadge.classList.remove("hidden");
      el.dkRagAnswer.textContent = res.answer || "";
      el.dkCitationsList.textContent = "";
      for (const cit of res.citations || []) {
        const li = document.createElement("li");
        li.textContent = cit.ref + " — " + cit.source_path + " (p." + cit.page_number + "): " + cit.excerpt;
        el.dkCitationsList.appendChild(li);
      }
    } catch (err) {
      showError("Knowledge search failed: " + err.message);
    } finally {
      setButtonLoading(el.btnDkSearch, false, "Search Knowledge", "Searching…");
    }
  });

  el.dkSqlForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const sql = el.dkSqlInput.value.trim();
    if (!sql) return;
    const chartType = el.dkChartType.value || null;
    setButtonLoading(el.btnDkRunSql, true, "Run Read-Only SQL", "Running…");
    try {
      const res = await api("POST", "/api/v1/analytics/query", {
        sql,
        chart_type: chartType,
      });
      const qr = res.result;
      el.dkQueryMeta.textContent = qr.row_count + " rows · " + qr.duration_ms + " ms" + (qr.truncated ? " (truncated)" : "");
      renderQueryTable(el.dkTableContainer, qr);
      renderSvgSafe(el.dkChartContainer, res.chart ? res.chart.svg : "");
    } catch (err) {
      showError("SQL query rejected or failed: " + err.message);
    } finally {
      setButtonLoading(el.btnDkRunSql, false, "Run Read-Only SQL", "Running…");
    }
  });

  /* ------------------------------------------------------------------------
     Boot
     ------------------------------------------------------------------------ */
  try {
    const savedTheme = localStorage.getItem("ada_studio_theme");
    applyTheme(savedTheme || "light");
  } catch (_e) {
    applyTheme("light");
  }
  loadHealth();
  loadSessions(true);
  loadWorkspaceTree();
  loadGitStatus();
})();
