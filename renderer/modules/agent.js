// renderer/modules/agent.js — Kevrai Agent 通用 AI 助手面板
// 基于 ReAct 循环的本地 Agent：自然语言管理模型（搜索/推荐/硬件/下载规划）
// 借鉴 OpenClaw 的 Gateway+Runtime 架构，定制为 Kevrai Omni 本地模型管理场景
"use strict";
import { api } from "./api.js";
import { toast } from "./toast.js";
import { unwrap } from "./net.js";
import { t, getLocale } from "./i18n.js";
import { approvalCardHtml, parseEditedParams } from "./agent-approval.js";
import {
  QUICK_PHRASE_GROUPS, findPhraseById, composePhraseValue,
} from "./agent-quickphrases.js";
import { attachTokenCounter } from "./token-estimate.js";
import { attachSlashMenu } from "./agent-slash.js";
import { personaOptionsHtml } from "./agent-persona-ui.js";
import { renderMarkdown } from "./md-render.js";
import { StreamBubble } from "./agent-stream.js";

const $ = (s, r) => (r || document).querySelector(s);

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (m) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[m]));
}

let _sessionId = "default";
let _busy = false;
let _status = { llm_ready: false, mode: "rule_based", tool_count: 0 };
let _execution = null;

// ---------------------------------------------------------------------------
// 初始化
// ---------------------------------------------------------------------------
export async function initAgent() {
  const root = document.getElementById("agent-root");
  if (!root) return;
  root.innerHTML = _renderShell();
  _wireEvents(root);
  _wireMessageActions(document.getElementById("agent-messages"));
  await _refreshStatus();
  _loadBrain();
  _loadPersona();
  _loadSkills();
  _loadSessionList();
  _loadApprovalPolicy();
  _loadExecutionMode();
  _wireApprovals(document.getElementById("agent-approvals"));
}

function _agentEmptyHtml() {
  return `
    <div class="agent-welcome">
      <div class="agent-welcome-mark" aria-hidden="true">
        <svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3"/><path d="M13 15h4"/></svg>
      </div>
      <div class="agent-empty-copy">
        <h3 class="agent-welcome-title">${t("agent.welcomeTitle")}</h3>
        <p class="agent-welcome-hint">${t("agent.welcomeHint")}</p>
        <div class="agent-empty-actions">
          <button type="button" class="agent-empty-action" data-agent-starter="hardware">${t("agent.starterHardware")}</button>
          <button type="button" class="agent-empty-action" data-agent-starter="models">${t("agent.starterModels")}</button>
          <button type="button" class="agent-empty-action" data-agent-starter="local">${t("agent.starterLocal")}</button>
        </div>
      </div>
    </div>`;
}

function _renderShell() {
  return `
    <div class="agent-container">
      <header class="agent-header">
        <div class="agent-header-copy">
          <span class="agent-kicker">${t("agent.kicker")}</span>
          <div class="agent-title-row">
            <h2>${t("agent.title")}</h2>
            <span id="agent-mode-badge" class="agent-badge">${t("agent.loading")}</span>
          </div>
          <p class="agent-hint">${t("agent.hint")}</p>
        </div>
        <div class="agent-actions">
          <select id="agent-session-select" class="agent-session-select" title="${t("agent.historyTitle")}"></select>
          <button id="agent-new-btn" class="btn btn-sm" title="${t("agent.newSessionTitle")}">${t("agent.newSession")}</button>
          <button id="agent-rename-btn" class="btn btn-sm ghost" title="${t("agent.renameTitle")}">${t("agent.rename")}</button>
          <button id="agent-export-btn" class="btn btn-sm ghost" title="${t("agent.exportSessionTitle")}">${t("agent.exportSession")}</button>
          <button id="agent-trace-view-btn" class="btn btn-sm ghost" title="${t("agent.traceViewTitle")}">${t("agent.traceView")}</button>
          <button id="agent-trace-btn" class="btn btn-sm ghost" title="${t("agent.exportTraceTitle")}">${t("agent.exportTrace")}</button>
        </div>
      </header>
      <div class="agent-brain-bar" role="group" aria-label="${t("agent.brain")} / ${t("agent.persona")}">
        <div class="agent-field">
          <label class="agent-brain-label" for="agent-brain-select">${t("agent.brain")}</label>
          <select id="agent-brain-select" class="agent-brain-select" title="${t("agent.brainTitle")}"></select>
        </div>
        <div class="agent-field">
          <label class="agent-brain-label" for="agent-persona-select">${t("agent.persona")}</label>
          <select id="agent-persona-select" class="agent-brain-select" title="${t("agent.personaTitle")}"></select>
        </div>
        <span class="hint" id="agent-brain-hint"></span>
        <label class="agent-approval-policy" title="${t("agent.approvalPolicyTooltip")}">
          <span>${t("agent.approvalPolicyLabel")}</span>
          <select id="agent-approval-select" class="agent-approval-select">
            <option value="confirm">${t("agent.approvalPolicyAll")}</option>
            <option value="auto">${t("agent.approvalPolicyAuto")}</option>
            <option value="no_confirm">${t("agent.approvalPolicyNone")}</option>
          </select>
        </label>
      </div>
      <div class="agent-execution-bar" id="agent-execution-bar" data-mode="none">
        <span class="agent-brain-label">${t("agent.executionLabel")}</span>
        <button type="button" id="agent-execution-btn" class="agent-execution-btn"
          title="${t("agent.executionChangeTitle")}">
          <span id="agent-execution-current">${t("agent.executionLoading")}</span>
          <span class="agent-execution-change">${t("agent.executionChange")}</span>
        </button>
        <span id="agent-execution-note" class="hint agent-execution-note"></span>
      </div>
      <div id="agent-approvals" class="agent-approvals" aria-live="polite" hidden></div>
      <details class="agent-skills-panel" id="agent-skills-panel">
        <summary>
          ${t("agent.skillsLibrary")}
          <span class="agent-skills-summary" id="agent-skills-summary">${t("agent.loading")}</span>
        </summary>
        <div class="agent-skills-body">
          <div class="agent-skills-toolbar">
            <span class="hint">${t("agent.skillsHint")}</span>
            <button id="agent-skills-reset" class="btn btn-sm" type="button">${t("agent.resetDefault")}</button>
          </div>
          <div id="agent-skills-list" class="agent-skills-list">${t("agent.loading")}</div>
          <div class="agent-skillhub">
            <div class="agent-skillhub-head">
              <span class="agent-skillhub-title">${t("agent.importSkillTitle")}</span>
              <button id="agent-skillhub-toggle" class="btn btn-sm" type="button">${t("agent.expand")}</button>
            </div>
            <div id="agent-skillhub-body" class="agent-skillhub-body" hidden>
              <p class="hint">${t("agent.skillhubHint")}</p>
              <div class="agent-skillhub-inputs">
                <input id="agent-skillhub-path" class="agent-skillhub-input" type="text"
                  placeholder="${t("agent.dirPlaceholder")}" maxlength="4096">
                <button id="agent-skillhub-import-dir" class="btn btn-sm" type="button">${t("agent.importDir")}</button>
                <button id="agent-skillhub-import-zip" class="btn btn-sm" type="button">${t("agent.importZip")}</button>
              </div>
              <div class="agent-skillhub-inputs">
                <input id="agent-skillhub-git" class="agent-skillhub-input" type="text"
                  placeholder="${t("agent.gitPlaceholder")}" maxlength="2048">
                <button id="agent-skillhub-import-git" class="btn btn-sm" type="button">${t("agent.importFromRepo")}</button>
              </div>
              <div id="agent-skillhub-list" class="agent-skillhub-list">${t("agent.notLoaded")}</div>
            </div>
          </div>
        </div>
      </details>
      <div id="agent-execution-dialog" class="agent-modal" hidden role="dialog"
        aria-modal="true" aria-labelledby="agent-execution-title">
        <div class="agent-modal-backdrop" data-execution-close></div>
        <div class="agent-modal-card">
          <div class="agent-modal-head">
            <h3 id="agent-execution-title">${t("agent.executionDialogTitle")}</h3>
            <button type="button" class="agent-modal-close" data-execution-close
              aria-label="${t("agent.executionClose")}">×</button>
          </div>
          <p class="hint">${t("agent.executionDialogHint")}</p>
          <div class="agent-workspace-picker">
            <div class="agent-workspace-head">
              <span>${t("agent.workspaceLabel")}</span>
              <span class="hint">${t("agent.workspaceHint")}</span>
            </div>
            <div class="agent-workspace-row">
              <input id="agent-workspace-path" type="text" readonly
                placeholder="${t("agent.workspaceLoading")}">
              <button type="button" id="agent-workspace-pick" class="btn btn-sm">${t("agent.workspacePick")}</button>
              <button type="button" id="agent-workspace-reset" class="btn btn-sm">${t("agent.workspaceReset")}</button>
            </div>
          </div>
          <div id="agent-execution-options" class="agent-execution-options"></div>
          <label class="agent-risk-ack" id="agent-execution-risk" hidden>
            <input type="checkbox" id="agent-execution-risk-ack">
            <span>${t("agent.executionRiskAck")}</span>
          </label>
          <div class="agent-modal-actions">
            <button type="button" id="agent-execution-save" class="btn btn-primary">${t("agent.executionSave")}</button>
          </div>
        </div>
      </div>
      <div class="agent-surface">
        <div id="agent-messages" class="agent-messages">${_agentEmptyHtml()}</div>
        <div class="agent-quickphrases" id="agent-quickphrases">
          <button type="button" id="agent-qp-toggle" class="agent-qp-toggle"
            title="${t("agent.quickPhrasesTitle")}"
            aria-expanded="false" aria-controls="agent-qp-body">
            ${t("agent.quickPhrases")}
          </button>
          <div class="agent-qp-body" id="agent-qp-body" hidden>
            ${QUICK_PHRASE_GROUPS.map(_renderQpGroup).join("")}
          </div>
        </div>
        <div class="agent-input-area">
          <div class="agent-composer">
            <textarea id="agent-input" class="agent-input" rows="2"
              placeholder="${t("agent.inputPlaceholder")}"
              maxlength="5000"></textarea>
            <div class="agent-composer-foot">
              <span class="agent-composer-hint">${t("agent.composerHint")}</span>
              <div class="agent-composer-actions">
                <button id="agent-cancel-btn" class="btn agent-cancel-btn" hidden>${t("agent.stop")}</button>
                <button id="agent-send-btn" class="btn btn-primary agent-send-btn" disabled>${t("agent.send")}</button>
              </div>
            </div>
          </div>
          <div id="agent-thinking" class="agent-thinking" style="display:none;">
            <span class="agent-spinner"></span>
            <span id="agent-thinking-text">${t("agent.thinking")}</span>
          </div>
        </div>
      </div>
    </div>
  `;
}

// ---------------------------------------------------------------------------
// 快捷短语（对标 Cherry Studio）：折叠按钮 + 分组 chips，点击填入输入框。
// 数据与「点完输入框变成什么」抽在 agent-quickphrases.js（纯函数，可单测）。
// ---------------------------------------------------------------------------
function _renderQpGroup(g) {
  const en = getLocale() === "en-US";
  const chips = g.phrases.map((p) =>
    `<button type="button" class="agent-qp-chip" data-qp="${esc(p.id)}"
      title="${esc(en && p.textEn ? p.textEn : p.text)}">${esc(en && p.labelEn ? p.labelEn : p.label)}</button>`).join("");
  return `
    <div class="agent-qp-group">
      <span class="agent-qp-group-label">${esc(en && g.labelEn ? g.labelEn : g.label)}</span>
      <div class="agent-qp-chips">${chips}</div>
    </div>`;
}

// ---------------------------------------------------------------------------
// 事件绑定
// ---------------------------------------------------------------------------
function _wireEvents(root) {
  // Native <details> keeps its own open state; keep the small summary hint in
  // sync so an expanded trace never still says "点击展开".
  const syncTraceHint = (details) => {
    const hint = details.querySelector(".agent-trace-summary-hint");
    if (hint) hint.textContent = t(details.open ? "agent.traceHintOpen" : "agent.traceHint");
  };
  root.addEventListener("toggle", (e) => {
    if (!e.target.matches?.("details.agent-trace")) return;
    syncTraceHint(e.target);
  }, true);
  // The native toggle event is not delivered reliably for every synthetic
  // click in embedded Chromium; update the hint from the summary click too.
  root.addEventListener("click", (e) => {
    const summary = (typeof Element !== "undefined" && e.target instanceof Element)
      ? e.target.closest("summary") : null;
    const details = summary?.closest("details.agent-trace");
    if (!details) return;
    // <summary>'s native toggle happens after this click event; compute the
    // intended state now instead of racing the default action.
    const willOpen = !details.open;
    setTimeout(() => {
      const hint = details.querySelector(".agent-trace-summary-hint");
      if (hint) hint.textContent = t(willOpen ? "agent.traceHintOpen" : "agent.traceHint");
    }, 0);
  });
  const input = $("#agent-input", root);
  const sendBtn = $("#agent-send-btn", root);
  attachTokenCounter(input);
  attachSlashMenu(input);
  const newBtn = $("#agent-new-btn", root);
  const sessionSelect = $("#agent-session-select", root);

  input.addEventListener("input", () => {
    sendBtn.disabled = !input.value.trim() || _busy;
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      _sendMessage();
    }
  });
  sendBtn.addEventListener("click", _sendMessage);
  newBtn.addEventListener("click", () => {
    _sessionId = "sess_" + Date.now().toString(36);
    _resetSessionView(root);
    _loadSessionList();
    toast(t("agent.sessionCreated"), { kind: "info" });
  });
  sessionSelect.addEventListener("change", () => {
    if (sessionSelect.value) {
      _sessionId = sessionSelect.value;
      // 切换会话同样要整体重置视图。以前这条路径只重载了消息，
      // 漏掉草稿和发送按钮——切过去后输入框还留着上一个会话的半句话。
      _resetSessionView(root);
      _loadSessionMessages();
      _loadApprovalPolicy();
    }
  });

  const renameBtn = $("#agent-rename-btn", root);
  if (renameBtn) {
    renameBtn.addEventListener("click", async () => {
      const current = sessionSelect.selectedOptions?.[0]?.textContent || "";
      const title = window.prompt(t("agent.renamePrompt"), current);
      if (title == null || !title.trim()) return;
      try {
        await unwrap(api.agentRenameSession(_sessionId, title.trim()));
        toast(t("agent.renameDone"), { kind: "ok" });
        _loadSessionList();
      } catch (err) {
        toast(t("agent.renameFailed", { err: err.message || err }), { kind: "err" });
      }
    });
  }

  const exportBtn = $("#agent-export-btn", root);
  if (exportBtn) {
    exportBtn.addEventListener("click", async () => {
      try {
        const md = unwrap(await api.agentExportSession(_sessionId));
        const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `session-${_sessionId.slice(0, 8)}.md`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => { try { URL.revokeObjectURL(url); } catch (_) {} }, 1000);
        toast(t("agent.exportDone"), { kind: "ok" });
      } catch (err) {
        toast(t("agent.exportFailed", { err: err.message || err }), { kind: "err" });
      }
    });
  }

  const traceBtn = $("#agent-trace-btn", root);
  if (traceBtn) {
    traceBtn.addEventListener("click", async () => {
      try {
        const trace = unwrap(await api.agentExportTrace(_sessionId));
        const text = typeof trace === "string" ? trace : JSON.stringify(trace, null, 2);
        const blob = new Blob([text], { type: "application/json;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `session-${_sessionId.slice(0, 8)}-trace.json`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => { try { URL.revokeObjectURL(url); } catch (_) {} }, 1000);
        toast(t("agent.exportTraceDone"), { kind: "ok" });
      } catch (err) {
        toast(t("agent.exportTraceFailed", { err: err.message || err }), { kind: "err" });
      }
    });
  }

  const traceViewBtn = $("#agent-trace-view-btn", root);
  if (traceViewBtn) {
    traceViewBtn.addEventListener("click", () => openTraceReview(_sessionId).catch(() => {}));
  }

  const brainSelect = $("#agent-brain-select", root);
  if (brainSelect) {
    brainSelect.addEventListener("change", async () => {
      brainSelect.disabled = true;
      try {
        const r = unwrap(await api.agentSetBrain(brainSelect.value));
        const picked = brainSelect.options[brainSelect.selectedIndex];
        const pickedLabel = (picked && picked.textContent) || brainSelect.value;
        toast(brainSelect.value
          ? t("agent.brainSelected", { model: pickedLabel })
          : t("agent.ruleSelected"), { kind: "ok" });
        await Promise.all([_refreshStatus(), _loadBrain()]);
        if (!r.llm_ready && brainSelect.value) {
          toast(t("agent.brainWillLoad"), { kind: "info" });
        }
      } catch (err) {
        toast(t("agent.brainFailed", { err: err.message || err }), { kind: "err" });
        await _loadBrain();
      } finally {
        brainSelect.disabled = false;
      }
    });
  }

  const personaSelect = $("#agent-persona-select", root);
  if (personaSelect) {
    personaSelect.addEventListener("change", async () => {
      try {
        await unwrap(api.agentSetPersona(personaSelect.value));
        toast(t("agent.personaSelected", { name: personaSelect.selectedOptions[0]?.textContent || "" }), { kind: "ok" });
      } catch (err) {
        toast(t("agent.personaFailed", { err: err.message || err }), { kind: "err" });
        await _loadPersona();
      }
    });
  }

  const cancelBtn = $("#agent-cancel-btn", root);
  if (cancelBtn) cancelBtn.addEventListener("click", async () => {
    try {
      await api.agentCancel(_sessionId);
      toast(t("agent.stopSent"), { kind: "info" });
    } catch (err) {
      toast(err.message || String(err), { kind: "err" });
    }
  });

  // Tool approval policy: three visible choices. `auto` is the recommended
  // middle ground (ordinary tools run, requires_confirmation tools still ask);
  // `no_confirm` is an explicit high-risk bypass.
  const approvalSelect = $("#agent-approval-select", root);
  if (approvalSelect) {
    approvalSelect.addEventListener("change", async () => {
      const policy = approvalSelect.value;
      const previous = approvalSelect.dataset.previous || "auto";
      approvalSelect.disabled = true;
      try {
        const res = unwrap(await api.agentSetApprovalPolicy(_sessionId, policy));
        const savedPolicy = res && res.policy ? res.policy : policy;
        approvalSelect.value = savedPolicy;
        approvalSelect.dataset.previous = savedPolicy;
        const label = approvalSelect.selectedOptions[0]?.textContent || savedPolicy;
        toast(t("agent.approvalPolicySaved", { mode: label }), {
          kind: savedPolicy === "no_confirm" ? "err" : "ok",
        });
        if (savedPolicy === "no_confirm") {
          toast(t("agent.approvalPolicyNoConfirmWarn"), { kind: "err" });
        }
      } catch (err) {
        approvalSelect.value = previous;
        toast(t("agent.approvalFailed", { err: err.message || err }), { kind: "err" });
      } finally {
        approvalSelect.disabled = false;
      }
    });
  }

  // 技能库：开关（事件委托）+ 恢复默认
  const skillsList = $("#agent-skills-list", root);
  if (skillsList) {
    skillsList.addEventListener("change", async (e) => {
      const cb = e.target.closest(".agent-skill-toggle");
      if (!cb) return;
      const id = cb.dataset.id;
      cb.disabled = true;
      try {
        await api.agentToggleSkill(id, cb.checked);
        toast(cb.checked ? t("agent.skillAdded", { id }) : t("agent.skillDisabled", { id }), { kind: "ok" });
        await Promise.all([_loadSkills(), _refreshStatus()]);
        if (id === "coding_workspace" && cb.checked && !(_execution && _execution.explicit)) {
          _openExecutionDialog(true);
        }
      } catch (err) {
        cb.checked = !cb.checked; // 回滚 UI
        toast(t("agent.toggleFailed", { err: err.message || err }), { kind: "err" });
      } finally {
        cb.disabled = false;
      }
    });
  }
  const resetBtn = $("#agent-skills-reset", root);
  if (resetBtn) {
    resetBtn.addEventListener("click", async () => {
      resetBtn.disabled = true;
      try {
        await api.agentResetSkills();
        toast(t("agent.skillsReset"), { kind: "ok" });
        await Promise.all([_loadSkills(), _refreshStatus()]);
      } catch (err) {
        toast(t("agent.resetFailed", { err: err.message || err }), { kind: "err" });
      } finally {
        resetBtn.disabled = false;
      }
    });
  }
  _wireQuickPhrases(root, input, sendBtn);
  _wireSkillHub(root);
  _wireExecution(root);
}

function _wireExecution(root) {
  const btn = $("#agent-execution-btn", root);
  if (btn) btn.addEventListener("click", () => _openExecutionDialog(false));
  root.querySelectorAll("[data-execution-close]").forEach((el) => {
    el.addEventListener("click", _closeExecutionDialog);
  });
  const pickWorkspace = $("#agent-workspace-pick", root);
  if (pickWorkspace) pickWorkspace.addEventListener("click", async () => {
    try {
      const dir = await api.pickFolder();
      if (!dir) return;
      await _setAgentWorkspace(dir);
    } catch (e) {
      toast(t("agent.workspaceSaveFailed", { err: e.message || e }), { kind: "err" });
    }
  });
  const resetWorkspace = $("#agent-workspace-reset", root);
  if (resetWorkspace) resetWorkspace.addEventListener("click", async () => {
    try {
      await _setAgentWorkspace("");
    } catch (e) {
      toast(t("agent.workspaceSaveFailed", { err: e.message || e }), { kind: "err" });
    }
  });
  const options = $("#agent-execution-options", root);
  if (options) {
    options.addEventListener("change", () => {
      const selected = options.querySelector("input[name=agent-exec-mode]:checked");
      const risk = $("#agent-execution-risk", root);
      if (risk) risk.hidden = selected?.value !== "approval_shell";
    });
  }
  const save = $("#agent-execution-save", root);
  if (save) save.addEventListener("click", _saveExecutionMode);
  const dialog = $("#agent-execution-dialog", root);
  if (dialog) {
    dialog.addEventListener("keydown", (e) => {
      if (e.key === "Escape") _closeExecutionDialog();
    });
  }
}

// 折叠开关 + chip 点击（事件委托到 #agent-qp-body）。
// 点击 chip：把短语填入 #agent-input、聚焦、启用发送按钮；不自动发送，留给用户修改。
function _wireQuickPhrases(root, input, sendBtn) {
  const toggle = $("#agent-qp-toggle", root);
  const body = $("#agent-qp-body", root);
  if (!body) return;

  if (toggle) {
    toggle.addEventListener("click", () => {
      const open = body.hidden;
      body.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      toggle.classList.toggle("is-open", open);
    });
  }

  body.addEventListener("click", (e) => {
    const chip = e.target.closest(".agent-qp-chip");
    if (!chip) return;
    const hit = findPhraseById(chip.dataset.qp);
    if (!hit || !input) return;
    input.value = composePhraseValue(input.value, getLocale() === "en-US" && hit.phrase.textEn ? hit.phrase.textEn : hit.phrase.text);
    // 触发既有 input 监听，使发送按钮随内容启用（不在此处发送）。
    input.dispatchEvent(new Event("input"));
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  });
}

// ---------------------------------------------------------------------------
// Skill hub（导入外部 SKILL.md 技能，v2.9.0）
// CSP 为 script-src 'self'，内联事件处理器会被拦截，全部走 addEventListener。
// ---------------------------------------------------------------------------
function _wireSkillHub(root) {
  const box = $("#agent-skillhub-body", root);
  const toggle = $("#agent-skillhub-toggle", root);
  if (!box || !toggle) return;

  toggle.addEventListener("click", () => {
    box.hidden = !box.hidden;
    toggle.textContent = box.hidden ? t("agent.expand") : t("agent.collapse");
    if (!box.hidden) _loadSkillHub();
  });

  const pathInput = $("#agent-skillhub-path", root);
  const gitInput = $("#agent-skillhub-git", root);

  const runImport = async (btn, fn, label) => {
    const raw = (pathInput && pathInput.value || "").trim();
    btn.disabled = true;
    try {
      await fn(raw);
      toast(t("agent.importOk", { label }), { kind: "ok" });
      if (pathInput) pathInput.value = "";
      await Promise.all([_loadSkillHub(), _loadSkills(), _refreshStatus()]);
    } catch (err) {
      toast(t("agent.importFailed", { label, err: err.message || err }), { kind: "err" });
    } finally {
      btn.disabled = false;
    }
  };

  const dirBtn = $("#agent-skillhub-import-dir", root);
  if (dirBtn) {
    dirBtn.addEventListener("click", () => {
      const raw = (pathInput && pathInput.value || "").trim();
      if (!raw) { toast(t("agent.needDirPath"), { kind: "err" }); return; }
      runImport(dirBtn, (p) => api.skillHubImportDir(p), t("agent.importDir"));
    });
  }
  const zipBtn = $("#agent-skillhub-import-zip", root);
  if (zipBtn) {
    zipBtn.addEventListener("click", () => {
      const raw = (pathInput && pathInput.value || "").trim();
      if (!raw) { toast(t("agent.needZipPath"), { kind: "err" }); return; }
      runImport(zipBtn, (p) => api.skillHubImportZip(p), t("agent.importZip"));
    });
  }
  const gitBtn = $("#agent-skillhub-import-git", root);
  if (gitBtn) {
    gitBtn.addEventListener("click", async () => {
      const url = (gitInput && gitInput.value || "").trim();
      if (!url) { toast(t("agent.needGitUrl"), { kind: "err" }); return; }
      gitBtn.disabled = true;
      try {
        await api.skillHubImportGit(url);
        toast(t("agent.gitImportOk"), { kind: "ok" });
        if (gitInput) gitInput.value = "";
        await Promise.all([_loadSkillHub(), _loadSkills(), _refreshStatus()]);
      } catch (err) {
        toast(t("agent.gitImportFailed", { err: err.message || err }), { kind: "err" });
      } finally {
        gitBtn.disabled = false;
      }
    });
  }

  // 删除已导入技能（事件委托）。内置技能后端返回 403，这里也不会渲染删除按钮。
  const list = $("#agent-skillhub-list", root);
  if (list) {
    list.addEventListener("click", async (e) => {
      const btn = e.target.closest(".agent-skillhub-remove");
      if (!btn) return;
      const id = btn.dataset.id;
      btn.disabled = true;
      try {
        await api.skillHubRemove(id);
        toast(t("agent.skillRemoved", { id }), { kind: "ok" });
        await Promise.all([_loadSkillHub(), _loadSkills(), _refreshStatus()]);
      } catch (err) {
        toast(t("agent.removeFailed", { err: err.message || err }), { kind: "err" });
        btn.disabled = false;
      }
    });
  }
}

async function _loadSkillHub() {
  const list = document.getElementById("agent-skillhub-list");
  if (!list) return;
  try {
    const res = unwrap(await api.skillHubList());
    const items = res.skills || [];
    if (!items.length) {
      list.innerHTML = `<span class="hint">${t("agent.noImportedSkills")}</span>`;
      return;
    }
    list.innerHTML = items.map(_renderHubRow).join("");
  } catch (e) {
    list.innerHTML = `<span class="hint">${t("agent.skillLoadFailed", { err: esc(e.message || e) })}</span>`;
  }
}

function _renderHubRow(it) {
  const ok = !!it.ok;
  const tags = [];
  if (it.has_scripts) tags.push('<span class="agent-tool-tag">scripts/</span>');
  if (it.has_references) tags.push('<span class="agent-tool-tag">references/</span>');
  if (it.has_assets) tags.push('<span class="agent-tool-tag">assets/</span>');
  return `
    <div class="agent-skillhub-row ${ok ? "" : "is-broken"}">
      <div class="agent-skillhub-rowhead">
        <span class="agent-skillhub-name">${esc(it.name || it.id)}</span>
        <span class="agent-skillhub-id">${esc(it.id)}</span>
        <button class="btn btn-sm agent-skillhub-remove" data-id="${esc(it.id)}"
          type="button" title="${t("agent.deleteSkill")}">${t("agent.deleteSkill")}</button>
      </div>
      <p class="agent-skill-desc">${esc(ok ? (it.description || "") : t("agent.parseFailed", { err: it.error || "" }))}</p>
      ${tags.length ? `<div class="agent-skill-tools">${tags.join("")}</div>` : ""}
    </div>
  `;
}

// ---------------------------------------------------------------------------
// 状态与会话
// ---------------------------------------------------------------------------
async function _refreshStatus() {
  try {
    const res = unwrap(await api.agentStatus());
    _status = res;
    const badge = document.getElementById("agent-mode-badge");
    if (badge) {
      if (res.llm_ready) {
        badge.textContent = t("agent.llmReady", { model: res.model_name || "" });
        badge.className = "agent-badge is-ready";
      } else {
        badge.textContent = t("agent.ruleMode");
        badge.className = "agent-badge is-basic";
      }
      badge.title = res.llm_ready
        ? t("agent.llmReadyTitle", { model: res.model_name || "" })
        : t("agent.ruleModeTitle");
    }
  } catch (e) {
    console.warn("agent status failed:", e);
  }
}

// ---------------------------------------------------------------------------
// 本地大脑（自主模式）
// ---------------------------------------------------------------------------
async function _loadBrain() {
  const sel = document.getElementById("agent-brain-select");
  if (!sel) return;
  try {
    const res = unwrap(await api.agentBrain());
    const models = Array.isArray(res.models) ? res.models : [];
    const specOf = (m) => m.spec || `transformers:${m.repo}`;
    const opts = [
      `<option value="">${t("agent.ruleAuto")}</option>`,
      ...models.map((m) => {
        const size = Number(m.size_gb) > 0
          ? ` · ${Number(m.size_gb).toFixed(1)} GB` : "";
        const blocked = m.available === false;
        const label = `${m.label || m.repo}${size}${
          blocked ? ` · ${t("agent.brainNeedsEngine")}` : ""}`;
        return `<option value="${esc(specOf(m))}"${
          blocked ? " disabled" : ""} title="${
          esc(m.repo_id || m.repo || "")}">${esc(label)}</option>`;
      }),
    ];
    const current = res.spec || "";
    // A configured remote/OpenAI backend is not in the downloaded-model list;
    // keep it visible instead of silently resetting the select to rule mode.
    if (current && !models.some((m) => specOf(m) === current)) {
      opts.push(`<option value="${esc(current)}">${esc(current)}</option>`);
    }
    sel.innerHTML = opts.join("");
    sel.value = current;
    const hint = document.getElementById("agent-brain-hint");
    if (hint) hint.textContent = ["transformers", "mnn"].includes(res.backend)
      ? t("agent.brainNote") : "";
  } catch (e) {
    console.warn("brain load failed:", e);
  }
}

async function _loadPersona() {
  const sel = document.getElementById("agent-persona-select");
  if (!sel) return;
  try {
    const res = unwrap(await api.agentPersona());
    sel.innerHTML = personaOptionsHtml(res.items, esc);
    sel.value = res.persona || "general";
  } catch (e) {
    console.warn("persona load failed:", e);
  }
}

// ---------------------------------------------------------------------------
// 技能库（可插拔技能，v2.8.0）
// ---------------------------------------------------------------------------
async function _loadSkills() {
  const list = document.getElementById("agent-skills-list");
  const summary = document.getElementById("agent-skills-summary");
  if (!list) return;
  try {
    const res = unwrap(await api.agentSkills());
    const skills = res.skills || [];
    const active = res.active_count ?? skills.filter((s) => s.enabled).length;
    if (summary) {
      summary.textContent = t("agent.skillsSummary", { active, total: res.count ?? skills.length, tools: res.active_tool_count ?? "" });
    }
    list.innerHTML = skills.map(_renderSkillRow).join("") || `<span class="hint">${t("agent.noSkills")}</span>`;
  } catch (e) {
    list.innerHTML = `<span class="hint">${t("agent.skillLoadFailed", { err: esc(e.message || e) })}</span>`;
    if (summary) summary.textContent = t("agent.loadFailed");
  }
}

function _skillGlyph(text) {
  const value = String(text == null ? "" : text).trim();
  return value ? value.slice(0, 1).toUpperCase() : "S";
}

// Skill display names come from manifests and may carry a leading emoji.
// The workspace uses a letter glyph and plain names; strip only the leading
// pictographs, leaving the actual title intact.
function _skillName(text) {
  const raw = String(text == null ? "" : text).trim();
  return raw.replace(/^[\p{Extended_Pictographic}\uFE0F\u200D\s]+/u, "").trim() || raw;
}

function _renderSkillRow(s) {
  const displayName = _skillName(s.name);
  const locked = !!s.required;
  const tools = (s.tool_names || []).map((t) =>
    `<span class="agent-tool-tag">${esc(t)}</span>`
  ).join("");
  return `
    <div class="agent-skill-row ${s.enabled ? "is-on" : "is-off"}">
      <label class="agent-skill-head">
        <input type="checkbox" class="agent-skill-toggle" data-id="${esc(s.id)}"
          ${s.enabled ? "checked" : ""} ${locked ? "disabled" : ""}>
        <span class="agent-skill-icon" aria-hidden="true">${esc(_skillGlyph(s.id || displayName))}</span>
        <span class="agent-skill-name">${esc(displayName)}
          ${locked ? `<span class="agent-skill-lock" title="${t("agent.mandatoryTitle")}">${t("agent.mandatoryBadge")}</span>` : ""}
          ${s.default_enabled && !locked ? `<span class="agent-skill-default">${t("agent.defaultBadge")}</span>` : ""}
          ${s.source === "imported" ? `<span class="agent-skill-imported" title="${t("agent.externalTitle")}">${t("agent.externalBadge")}</span>` : ""}
        </span>
      </label>
      <p class="agent-skill-desc">${esc(s.description || "")}</p>
      <div class="agent-skill-tools">${tools}</div>
    </div>
  `;
}

async function _loadSessionList() {
  const select = document.getElementById("agent-session-select");
  if (!select) return;
  try {
    const res = unwrap(await api.agentSessions(20));
    select.innerHTML = `<option value="">${t("agent.historyPlaceholder")}</option>`;
    for (const s of res.sessions || []) {
      const opt = document.createElement("option");
      opt.value = s.id;
      opt.textContent = t("agent.sessionLabel", { id: s.id, n: s.message_count || 0 });
      if (s.id === _sessionId) opt.selected = true;
      select.appendChild(opt);
    }
  } catch (e) {
    console.warn("session list failed:", e);
  }
}

/**
 * 把视图重置到"刚进会话"的样子。
 *
 * Cherry Studio 用 ``key={topic.id}`` 让 React 在切换话题时整棵重建子树，
 * 一次性清掉滚动位置/输入草稿/编辑态/消息锚点，而不是在 effect 里逐项
 * setState——后者既容易漏字段，又会渲染出中间帧。
 *
 * 这里是原生 JS，没有 key 机制可用，所以把"重建"显式收敛成一个函数：
 * 所有切换会话的入口都必须调它，避免各处手写一半的重置逻辑。
 */
function _resetSessionView(root) {
  const messages = $("#agent-messages", root);
  if (messages) messages.innerHTML = _agentEmptyHtml();
  const input = $("#agent-input", root);
  if (input) {
    input.value = "";
    input.style.height = "";   // 自适应高度也要复位，否则新会话开头一屏空白
  }
  const sendBtn = $("#agent-send-btn", root);
  if (sendBtn) sendBtn.disabled = true;
  // Pending approvals belong to the session that produced them. Do not leave
  // the previous session's checkpoint cards mounted after a switch.
  const approvals = document.getElementById("agent-approvals");
  if (approvals) {
    approvals.hidden = true;
    approvals.innerHTML = "";
    approvals.dataset.approvalIds = "";
  }
  _stopApprovalPolling();
  // 上一会话若还在流式输出/等待审批，切换后那些回调仍会往旧容器写东西。
  // 这里不断流（后端仍按 sessionId 归属），只让 UI 不再被旧会话污染。
  _busy = false;
}

async function _loadSessionMessages() {
  const container = document.getElementById("agent-messages");
  if (!container) return;
  // Snapshot the session this load belongs to. If the user switches chats while
  // the request is in flight, the late response must not fill the new chat's
  // container with the old chat's messages.
  const sid = _sessionId;
  container.innerHTML = "";
  try {
    const res = unwrap(await api.agentSessionMessages(sid, 100));
    if (_sessionId !== sid) return;
    const rows = res.messages || [];
    for (const msg of rows) {
      _appendMessage(msg.role, msg.content, false, msg.tools_used || [], msg.id);
    }
    if (!rows.length) container.innerHTML = _agentEmptyHtml();
    container.scrollTop = container.scrollHeight;
  } catch (e) {
    console.warn("load messages failed:", e);
  }
}

// ---------------------------------------------------------------------------
// 发送消息
// ---------------------------------------------------------------------------
const _MEDIA_EXT = /\.(png|jpe?g|webp|wav|mp3|flac|ogg|m4a|json|srt|txt|npy)$/i;
const _ARTIFACT_HINT = /(^|[/_])(agent_artifacts|generated|separated|artifacts)([/_]|$)/;

function _looksLikePath(v) {
  return typeof v === "string" && v.length < 4096
    && (_MEDIA_EXT.test(v) || _ARTIFACT_HINT.test(v));
}

// Recursively gather file/dir paths produced by a tool observation.
function _collectArtifacts(obs, out = [], depth = 0) {
  if (depth > 5 || out.length > 24) return out;
  if (_looksLikePath(obs)) {
    if (!out.includes(obs)) out.push(obs);
  } else if (Array.isArray(obs)) {
    for (const it of obs.slice(0, 32)) _collectArtifacts(it, out, depth + 1);
  } else if (obs && typeof obs === "object") {
    for (const k of Object.keys(obs)) {
      const v = obs[k];
      if (_looksLikePath(v)) {
        if (!out.includes(v)) out.push(v);
      } else {
        _collectArtifacts(v, out, depth + 1);
      }
    }
  }
  return out;
}

function _artifactKind(p) {
  if (/\.(png|jpe?g|webp)$/i.test(p)) return "IMG";
  if (/\.(wav|mp3|flac|ogg|m4a)$/i.test(p)) return "AUD";
  if (/\.(json|npy)$/i.test(p)) return "DATA";
  if (/\.(srt|txt)$/i.test(p)) return "TXT";
  return "DIR";
}

function _basename(p) {
  const m = String(p).match(/[^/\\]+$/);
  return m ? m[0] : p;
}

function _summarizeObservation(obs) {
  if (obs == null) return "";
  if (typeof obs !== "object") return String(obs);
  const keys = Object.keys(obs).slice(0, 6).join(", ");
  return `{ ${keys}${Object.keys(obs).length > 6 ? ", …" : ""} }`;
}

function _editSummary(tool, obs) {
  if (tool !== "edit_file" && tool !== "write_file" && tool !== "edit_lines") return null;
  if (!obs || typeof obs !== "object" || obs.ok === false) return null;
  const path = String(obs.path || "");
  if (!path) return null;
  const additions = Number(obs.additions);
  const deletions = Number(obs.deletions);
  if (!Number.isFinite(additions) || !Number.isFinite(deletions)) return null;
  const startLine = Number(obs.start_line);
  const endLine = Number(obs.end_line);
  return {
    path,
    additions: Math.max(0, additions),
    deletions: Math.max(0, deletions),
    diff: typeof obs.diff === "string" ? obs.diff : "",
    startLine: Number.isFinite(startLine) ? startLine : null,
    endLine: Number.isFinite(endLine) ? endLine : null,
    operation: typeof obs.operation === "string" ? obs.operation : "replace",
  };
}

function _renderEditDiff(diff) {
  if (!diff) return "";
  const lines = diff.split("\n").slice(0, 180);
  const html = lines.map((line) => {
    const cls = line.startsWith("+++") || line.startsWith("---")
      ? "is-meta"
      : line.startsWith("@@")
        ? "is-hunk"
        : line.startsWith("+")
          ? "is-add"
          : line.startsWith("-")
            ? "is-del"
            : "";
    return `<span class="agent-edit-line ${cls}">${esc(line) || " "}</span>`;
  }).join("");
  return `<details class="agent-edit-details">
    <summary>${t("agent.viewFullContent")}</summary>
    <pre class="agent-edit-diff"><code>${html}</code></pre>
  </details>`;
}

function _editPathLabel(p) {
  const path = String(p || "").replace(/\\/g, "/").replace(/^\.\//, "");
  return path || String(p || "");
}

function _renderEditCard(edit) {
  const name = _editPathLabel(edit.path);
  let title = t("agent.editedFile", { name });
  if (edit.startLine != null) {
    if (edit.operation === "insert_before") {
      title = t("agent.insertedBefore", { name, line: edit.startLine });
    } else if (edit.operation === "insert_after") {
      title = t("agent.insertedAfter", { name, line: edit.startLine });
    } else if (edit.endLine != null && edit.endLine !== edit.startLine) {
      title = t("agent.editedLines", {
        name, start: edit.startLine, end: edit.endLine,
      });
    } else {
      title = t("agent.editedLine", { name, line: edit.startLine });
    }
  }
  return `<div class="agent-edit-card">
    <div class="agent-edit-head">
      <span class="agent-edit-title" title="${esc(edit.path)}">${esc(title)}</span>
      <span class="agent-edit-stats" title="${esc(edit.path)}">
        <span class="is-add">+${edit.additions}</span>
        <span class="is-del">-${edit.deletions}</span>
      </span>
    </div>
    ${_renderEditDiff(edit.diff)}
  </div>`;
}

// Render the autonomous reasoning trace (thoughts + tool calls + artifacts).
// The collapsed summary intentionally shows the most recent thought, so the
// card is useful without opening it (matching the "deep thinking" pattern in
// mainstream assistants), while the expanded body keeps every step readable.
function _tracePreview(steps) {
  const thought = [...steps].reverse().map((s) => s && s.thought).find(Boolean);
  if (thought) {
    return String(thought).replace(/\s+/g, " ").trim().slice(0, 190);
  }
  const tools = steps.filter((s) => s && s.action_tool).map((s) => s.action_tool);
  return tools.slice(0, 3).join(" → ") + (tools.length > 3 ? " …" : "");
}

function _renderTrace(steps, { open = false, live = false } = {}) {
  if (!Array.isArray(steps) || !steps.length) return "";
  const meaningful = steps.filter((s) => s && (s.thought || s.action_tool));
  if (!meaningful.length) return "";
  const preview = _tracePreview(meaningful);
  const blocks = meaningful.map((s, i) => {
    const params = s.action_params && typeof s.action_params === "object"
      ? Object.entries(s.action_params)
        .filter(([, v]) => v != null && v !== "")
        .map(([k, v]) => `${k}=${String(typeof v === "object"
          ? JSON.stringify(v) : v).slice(0, 60)}`).join(" ")
      : "";
    const artifacts = _collectArtifacts(s.observation);
    const edit = _editSummary(s.action_tool, s.observation);
    const chips = artifacts.map((p) =>
      `<button type="button" class="agent-artifact" data-open="${esc(p)}"
         title="${esc(p)}"><span class="agent-artifact-ext">${_artifactKind(p)}</span><span class="agent-artifact-name">${esc(_basename(p))}</span></button>`
    ).join("");
    const obsText = edit
      ? `+${edit.additions} -${edit.deletions}`
      : s.observation != null
        ? _summarizeObservation(s.observation)
        : (s.observation_ok === false ? t("agent.traceStepFailed") : t("agent.traceStepDone"));
    const thought = s.thought
      ? `<div class="deep-think-thought">${renderMarkdown(s.thought)}</div>`
      : "";
    const tool = s.action_tool
      ? `<div class="deep-think-tool">
          <div class="deep-think-tool-head">
            <span class="deep-think-tool-name">${esc(s.action_tool)}</span>
            <span class="deep-think-tool-index">${i + 1}</span>
            <span class="deep-think-tool-state ${s.observation_ok === false ? "failed" : ""}">${esc(obsText)}</span>
          </div>
          ${params ? `<div class="deep-think-tool-params">${esc(params)}</div>` : ""}
          ${edit ? _renderEditCard(edit) : ""}
          ${chips ? `<div class="agent-trace-artifacts">${chips}</div>` : ""}
        </div>`
      : "";
    return `<div class="deep-think-step">
      <div class="deep-think-rail"><span class="deep-think-dot"></span></div>
      <div class="deep-think-main">${thought}${tool}</div>
    </div>`;
  }).join("");
  return `<details class="agent-trace deep-think"${open ? " open" : ""}>
    <summary class="deep-think-summary">
      <span class="deep-think-icon" aria-hidden="true"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l1.7 4.9L19 9.6l-5.3 1.7L12 16l-1.7-4.7L5 9.6l5.3-1.7L12 3z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15z"/></svg></span>
      <span class="deep-think-title">${t(live ? "agent.deepThinkLive" : "agent.deepThink")}</span>
      <span class="deep-think-meta">${t("agent.deepThinkMeta", { n: meaningful.length })}</span>
      <span class="agent-trace-summary-hint">${t(open ? "agent.traceHintOpen" : "agent.traceHint")}</span>
      <span class="deep-think-chevron" aria-hidden="true">⌄</span>
      <span class="deep-think-preview">${esc(preview)}</span>
    </summary>
    <div class="deep-think-body">${blocks}</div>
  </details>`;
}

// A live trace occupies its own slot above the answer while the ReAct loop is
// running. It starts open so thinking is visible in real time, collapses when
// the answer starts streaming, and is replaced by the final trace in the
// message bubble once the turn completes.
let _liveTraceEl = null;

function _clearLiveTrace() {
  if (_liveTraceEl) {
    _liveTraceEl.remove();
    _liveTraceEl = null;
  }
}

function _renderLiveTrace(steps, open, force = false) {
  const container = document.getElementById("agent-messages");
  if (!container) return;
  if (!_liveTraceEl) {
    _liveTraceEl = document.createElement("div");
    _liveTraceEl.className = "agent-live-trace";
    container.appendChild(_liveTraceEl);
  }
  // A step update must not fight the user: if they collapsed the live card,
  // keep it collapsed until the answer starts (force=true closes it).
  const current = _liveTraceEl.querySelector("details.deep-think");
  const actualOpen = (!force && current) ? current.open : open;
  _liveTraceEl.innerHTML = _renderTrace(steps, { open: actualOpen, live: true });
  container.scrollTop = container.scrollHeight;
}

// ---------------------------------------------------------------------------
// 执行方式（用户显式选择：不执行 / 测试运行器 / 完整 Shell）
// 这不是高级设置里的隐藏开关：状态条常驻，选择面板列出三种方式的真实代价。
// ---------------------------------------------------------------------------
async function _loadAgentWorkspace() {
  const input = document.getElementById("agent-workspace-path");
  try {
    const res = unwrap(await api.agentWorkspace());
    if (input) input.value = res.root || "";
    if (_execution) {
      _execution.root = res.root;
      _execution.default_root = res.default_root;
    }
    return res;
  } catch (e) {
    if (input) input.value = t("agent.workspaceLoadFailed", { err: e.message || e });
    throw e;
  }
}

async function _setAgentWorkspace(root) {
  const input = document.getElementById("agent-workspace-path");
  const res = unwrap(await api.agentSetWorkspace(root));
  if (input) input.value = res.root || "";
  if (_execution) {
    _execution.root = res.root;
    _execution.default_root = res.default_root;
  }
  toast(t(root ? "agent.workspaceSaved" : "agent.workspaceResetDone", { root: res.root || "" }), { kind: "ok" });
}

async function _loadExecutionMode() {
  try {
    const res = unwrap(await api.agentExecutionMode());
    _execution = res;
    _renderExecutionMode(res);
  } catch (e) {
    console.warn("execution mode load failed:", e);
    const note = document.getElementById("agent-execution-note");
    if (note) note.textContent = t("agent.executionLoadFailed", { err: e.message || e });
  }
}

function _renderExecutionMode(data) {
  const bar = document.getElementById("agent-execution-bar");
  const current = document.getElementById("agent-execution-current");
  const note = document.getElementById("agent-execution-note");
  if (!bar || !current) return;
  const modes = data.modes || [];
  const mode = modes.find((m) => m.id === data.mode);
  const label = _executionLabel(data.mode, mode?.label);
  bar.dataset.mode = data.mode || "none";
  bar.classList.toggle("is-unset", !data.explicit);
  current.textContent = data.explicit
    ? t("agent.executionCurrent", { mode: label })
    : t("agent.executionUnset");
  if (note) {
    const key = data.mode === "approval_shell"
      ? "agent.executionShellHint"
      : data.mode === "test_runner"
        ? "agent.executionTestHint"
        : data.explicit ? "agent.executionNoneHint" : "agent.executionUnsetHint";
    note.textContent = t(key);
  }
}

function _executionLabel(id, fallback) {
  const key = {
    none: "agent.executionNone",
    test_runner: "agent.executionTest",
    approval_shell: "agent.executionShell",
  }[id];
  return key ? t(key) : (fallback || id);
}

function _executionDescription(id, fallback) {
  const key = {
    none: "agent.executionNoneDesc",
    test_runner: "agent.executionTestDesc",
    approval_shell: "agent.executionShellDesc",
  }[id];
  return key ? t(key) : (fallback || "");
}

function _executionOptionsHtml(selected) {
  const modes = _execution?.modes || [];
  return modes.map((m) => `
    <label class="agent-execution-option ${m.id === "approval_shell" ? "is-danger" : ""}">
      <input type="radio" name="agent-exec-mode" value="${esc(m.id)}"
        ${m.id === selected ? "checked" : ""}>
      <span class="agent-execution-option-copy">
        <strong>${esc(_executionLabel(m.id, m.label))}</strong>
        <span>${esc(_executionDescription(m.id, m.description))}</span>
      </span>
    </label>`).join("");
}

async function _openExecutionDialog(fromSkill) {
  if (!_execution) await _loadExecutionMode();
  const dialog = document.getElementById("agent-execution-dialog");
  const options = document.getElementById("agent-execution-options");
  const risk = document.getElementById("agent-execution-risk");
  const ack = document.getElementById("agent-execution-risk-ack");
  if (!dialog || !options) return;
  const selected = _execution?.mode || "none";
  options.innerHTML = _executionOptionsHtml(selected);
  const workspaceInput = document.getElementById("agent-workspace-path");
  if (workspaceInput) workspaceInput.value = _execution?.root || "";
  _loadAgentWorkspace().catch(() => {});
  if (risk) risk.hidden = selected !== "approval_shell";
  if (ack) ack.checked = false;
  dialog.dataset.fromSkill = fromSkill ? "1" : "";
  dialog.hidden = false;
  dialog.querySelector("input[name=agent-exec-mode]:checked")?.focus();
}

function _closeExecutionDialog() {
  const dialog = document.getElementById("agent-execution-dialog");
  if (dialog) dialog.hidden = true;
}

async function _saveExecutionMode() {
  const dialog = document.getElementById("agent-execution-dialog");
  const selected = dialog?.querySelector("input[name=agent-exec-mode]:checked");
  const ack = document.getElementById("agent-execution-risk-ack");
  const save = document.getElementById("agent-execution-save");
  if (!selected) return;
  const mode = selected.value;
  if (mode === "approval_shell" && !(ack && ack.checked)) {
    toast(t("agent.executionRiskRequired"), { kind: "err" });
    return;
  }
  if (save) save.disabled = true;
  try {
    const res = unwrap(await api.agentSetExecutionMode(mode, mode === "approval_shell"));
    _execution = res;
    _renderExecutionMode(res);
    _closeExecutionDialog();
    const label = _executionLabel(res.mode, (res.modes || []).find((m) => m.id === res.mode)?.label);
    toast(t("agent.executionSaved", { mode: label }), { kind: "ok" });
  } catch (e) {
    toast(t("agent.executionSaveFailed", { err: e.message || e }), { kind: "err" });
  } finally {
    if (save) save.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Tool-call approval gate (confirm-before-run)
// While a chat is in flight we poll GET /approvals and render a card per pending
// tool call: the human can approve (optionally editing the JSON params), or
// reject. The blocked ReAct loop wakes on whichever they choose.
// ---------------------------------------------------------------------------
let _approvalTimer = null;

async function _loadApprovalPolicy() {
  const select = document.getElementById("agent-approval-select");
  if (!select) return;
  try {
    const res = unwrap(await api.agentApprovalPolicy(_sessionId));
    const policy = ["confirm", "auto", "no_confirm"].includes(res.policy)
      ? res.policy
      : "auto";
    select.value = policy;
    select.dataset.previous = policy;
  } catch (e) {
    console.warn("approval policy load failed:", e);
  }
}

function _wireApprovals(container) {
  if (!container) return;
  container.addEventListener("keydown", (e) => {
    const card = e.target.closest(".agent-approval-card");
    if (!card) return;
    if (e.key === "Escape") {
      e.preventDefault();
      card.querySelector("[data-approval-reject]")?.click();
      return;
    }
    // Enter on the card itself approves; controls and the editable params
    // keep their native Enter behaviour.
    if (e.key === "Enter" && !e.target.closest("button, textarea, input, summary")) {
      e.preventDefault();
      card.querySelector("[data-approval-approve]")?.click();
    }
  });
  container.addEventListener("click", async (e) => {
    const approveBtn = e.target.closest("[data-approval-approve]");
    const rejectBtn = e.target.closest("[data-approval-reject]");
    if (!approveBtn && !rejectBtn) return;
    const card = e.target.closest(".agent-approval-card");
    const id = card && card.dataset.id;
    if (!id) return;
    if (approveBtn) {
      const ta = card.querySelector("textarea.agent-approval-params");
      let edited;
      try {
        edited = parseEditedParams(ta ? ta.value : "");
      } catch (err) {
        toast(t("agent.paramsInvalid", { err: err.message || err }), { kind: "err" });
        return;
      }
      approveBtn.disabled = rejectBtn.disabled = true;
      try {
        unwrap(await api.agentApproveTool(id, _sessionId, edited));
      } catch (err) {
        toast(t("agent.approveFailed", { err: err.message || err }), { kind: "err" });
        approveBtn.disabled = rejectBtn.disabled = false;
      }
    } else if (rejectBtn) {
      approveBtn.disabled = rejectBtn.disabled = true;
      try {
        unwrap(await api.agentRejectTool(id, _sessionId));
      } catch (err) {
        toast(t("agent.rejectFailed", { err: err.message || err }), { kind: "err" });
        approveBtn.disabled = rejectBtn.disabled = false;
      }
    }
  });
}

function _renderApprovals(requests) {
  const container = document.getElementById("agent-approvals");
  if (!container) return;
  // Only surface approvals that belong to the chat currently on screen. The
  // backend rejects cross-session decisions (403), so showing another chat's
  // card here would just produce a dead button.
  const list = (Array.isArray(requests) ? requests : [])
    .filter((r) => !r || !r.session_id || r.session_id === _sessionId);
  if (!list.length) {
    container.hidden = true;
    container.innerHTML = "";
    container.dataset.approvalIds = "";
    return;
  }
  // The poll runs every second. Replacing innerHTML when the request set has
  // not changed would erase whatever the user is editing in the params box.
  // Keep the mounted cards unless the set of pending requests actually changes.
  const approvalIds = list.map((r) => String(r && r.id != null ? r.id : "")).join("|");
  if (container.dataset.approvalIds === approvalIds) {
    container.hidden = false;
    return;
  }
  container.dataset.approvalIds = approvalIds;
  container.innerHTML = list.map(approvalCardHtml).join("");
  container.hidden = false;
}

async function _pollApprovals() {
  try {
    const res = unwrap(await api.agentApprovals());
    _renderApprovals(res.requests || []);
  } catch (_) {
    /* transient poll error: leave the cards as-is */
  }
}

function _startApprovalPolling() {
  if (_approvalTimer) return;
  _pollApprovals();
  _approvalTimer = setInterval(_pollApprovals, 1000);
}

function _stopApprovalPolling() {
  if (_approvalTimer) {
    clearInterval(_approvalTimer);
    _approvalTimer = null;
  }
  _renderApprovals([]);
}

async function _sendMessage() {
  if (_busy) return;
  _clearLiveTrace();
  const input = document.getElementById("agent-input");
  const sendBtn = document.getElementById("agent-send-btn");
  const thinking = document.getElementById("agent-thinking");
  const thinkingText = document.getElementById("agent-thinking-text");
  const message = input.value.trim();
  if (!message) return;

  _busy = true;
  sendBtn.disabled = true;
  input.disabled = true;
  const cancelBtn = document.getElementById("agent-cancel-btn");
  if (cancelBtn) cancelBtn.hidden = false;
  thinking.style.display = "flex";
  thinkingText.textContent = t("agent.thinking");

  _appendMessage("user", message, false);
  input.value = "";
  // In "confirm" mode the run parks on each tool call; poll for pending
  // approvals so the cards appear while the run is still in flight.
  _startApprovalPolling();

  try {
    const res = await _runAgentTurn(message, thinking, thinkingText);
    // The streaming path renders its own bubble(s); only the REST fallback needs
    // a fresh append here.
    if (!res.fromStream) {
      // Surface the live tool being invoked in the status line.
      if (res.steps && res.steps.length > 0) {
        for (const step of res.steps) {
          if (step.action_tool) {
            thinkingText.textContent = `${t("agent.callingTool")}: ${step.action_tool}`;
            await new Promise((r) => setTimeout(r, 120));
          }
        }
      }
      const traceHtml = _renderTrace(res.steps || []);
      _appendMessage("assistant", res.answer, false, res.tools_used || [], null, traceHtml);
    }
    _loadSessionList();
  } catch (e) {
    _appendMessage("assistant", t("agent.requestFailed", { err: esc(e.message || e) }), false);
    toast(t("agent.requestFailedTitle"), { kind: "err" });
  } finally {
    _busy = false;
    thinking.style.display = "none";
    if (cancelBtn) cancelBtn.hidden = true;
    input.disabled = false;
    sendBtn.disabled = !input.value.trim();
    input.focus();
    _stopApprovalPolling();
  }
}

// Run one agent turn, preferring token-by-token streaming over the agent
// WebSocket. Falls back to the blocking REST chat when streaming is unavailable
// (older sidecar / socket error) so the user still gets an answer.
async function _runAgentTurn(message, thinking, thinkingText) {
  try {
    return await _sendViaStream(message, thinking, thinkingText);
  } catch (e) {
    _clearLiveTrace();
    console.warn("agent stream unavailable, falling back to REST:", e);
    const res = unwrap(await api.agentChat({ message, session_id: _sessionId }));
    return { ...res, fromStream: false };
  }
}

// Open /ws/agent/{sid}, send the message, and render the answer live.
// Resolves with { fromStream:true, answer, steps, tools_used }. Rejects when the
// socket cannot be established (so _runAgentTurn can fall back to REST).
function _sendViaStream(message, thinking, thinkingText) {
  return new Promise((resolve, reject) => {
    let settled = false;
    let ws = null;
    const fail = (err) => { if (!settled) { settled = true; try { ws && ws.close(); } catch (_) {} reject(err); } };

    api.agentWsInfo().then((r) => {
      const info = unwrap(r);
      if (!info || !info.baseUrl || !info.token) {
        fail(new Error("missing agent ws info"));
        return;
      }
      const url = `${info.baseUrl}/ws/agent/${encodeURIComponent(_sessionId)}?token=${encodeURIComponent(info.token)}`;
      ws = new WebSocket(url);
      let bubble = null;
      const steps = [];

      ws.onopen = () => ws.send(JSON.stringify({ message }));

      ws.onmessage = (ev) => {
        let msg;
        try { msg = JSON.parse(ev.data); } catch { return; }
        if (msg.event === "step") {
          steps.push(msg);
          _renderLiveTrace(steps, true);
          if (msg.action_tool) {
            thinkingText.textContent = `${t("agent.callingTool")}: ${msg.action_tool}`;
          }
        } else if (msg.event === "answer_delta") {
          if (!bubble) {
            bubble = new StreamBubble(
              document.getElementById("agent-messages"),
              { renderMarkdown, esc });
            thinking.style.display = "none";
            _renderLiveTrace(steps, false, true);
          }
          bubble.appendDelta(msg.delta);
        } else if (msg.event === "final") {
          _clearLiveTrace();
          const traceHtml = _renderTrace(steps);
          if (bubble) {
            if (msg.cancelled) {
              bubble.abort("\n\n" + t("agent.cancelled"));
            } else {
              bubble.finalize(msg.answer, {
                traceHtml, tools: msg.tools_used || [],
                onWire: (div, text) => _wireStreamedBubble(div, text),
              });
            }
          } else {
            // No streamed deltas (e.g. rule-based mode): render the whole thing.
            _appendMessage("assistant", msg.answer, false, msg.tools_used || [], null, traceHtml);
          }
          if (!settled) {
            settled = true;
            try { ws.close(); } catch (_) {}
            resolve({ fromStream: true, answer: msg.answer, steps, tools_used: msg.tools_used || [] });
          }
        } else if (msg.event === "error") {
          fail(new Error(msg.message || "agent error"));
        }
      };

      ws.onerror = () => fail(new Error("stream socket error"));
      ws.onclose = () => fail(new Error("stream closed before final"));
    }).catch((e) => fail(e));
  });
}

// Wire the per-message action buttons on a finalized streamed bubble (copy /
// regenerate). Delete / copy-code are handled by the container-level delegated
// handler in _wireMessageActions.
function _wireStreamedBubble(div, text) {
  div.querySelector('[data-msg-action="copy"]')?.addEventListener("click", () => _copyText(text));
  div.querySelector('[data-msg-action="regen"]')?.addEventListener("click", () => _regenerate());
}

// ---------------------------------------------------------------------------
// 消息渲染
// ---------------------------------------------------------------------------
function _appendMessage(role, content, animate = false, tools = [], msgId = null, traceHtml = "") {
  const container = document.getElementById("agent-messages");
  if (!container) return;
  const div = document.createElement("div");
  div.className = `agent-msg agent-msg-${role}`;
  if (msgId != null) div.dataset.msgId = String(msgId);
  const label = role === "user" ? t("agent.you") : t("agent.agentName");
  // A rendered process trace already names every tool; avoid printing the
  // same tool list twice under the answer.
  const toolsHtml = tools && tools.length && !traceHtml
    ? `<div class="agent-tools-used">${t("agent.toolsUsedLabel")} ${tools.map((t) => `<span class="agent-tool-tag">${esc(t)}</span>`).join("")}</div>`
    : "";
  const regenBtn = role === "assistant"
    ? `<button type="button" class="agent-msg-btn" data-msg-action="regen" title="${t("agent.regenTitle")}">${t("agent.regen")}</button>`
    : "";
  // Delete is offered on every persisted message; edit only on user messages
  // (and only when we know its row id — optimistic sends have no id yet).
  const canDelete = msgId != null;
  const canEdit = role === "user" && msgId != null;
  const editBtn = canEdit
    ? `<button type="button" class="agent-msg-btn" data-msg-action="edit-msg" title="${t("agent.editTitle")}">${t("agent.edit")}</button>`
    : "";
  const deleteBtn = canDelete
    ? `<button type="button" class="agent-msg-btn agent-msg-btn-danger" data-msg-action="delete-msg" title="${t("agent.deleteMsgTitle")}">${t("agent.deleteMsg")}</button>`
    : "";
  const contentHtml = role === "assistant"
    ? renderMarkdown(content)
    : esc(content).replace(/\n/g, "<br>");
  const contentCls = role === "assistant"
    ? "agent-msg-content agent-msg-md"
    : "agent-msg-content";
  div.innerHTML = `
    <div class="agent-msg-head"><span class="agent-msg-label">${esc(label)}</span></div>
    <div class="${contentCls}">${contentHtml}</div>
    ${traceHtml || ""}
    ${toolsHtml}
    <div class="agent-msg-actions">
      <button type="button" class="agent-msg-btn" data-msg-action="copy" title="${t("agent.copyTitle")}">${t("agent.copy")}</button>
      ${editBtn}
      ${regenBtn}
      ${deleteBtn}
    </div>
  `;
  container.querySelector(".agent-welcome")?.remove();
  container.appendChild(div);
  div.querySelector('[data-msg-action="copy"]').addEventListener("click", () => _copyText(content));
  div.querySelector('[data-msg-action="regen"]')?.addEventListener("click", () => _regenerate());
  container.scrollTop = container.scrollHeight;
}

// Delegated handlers for delete / edit (wired once on the messages container).
function _wireMessageActions(container) {
  if (!container) return;
  container.addEventListener("click", async (e) => {
    const starter = e.target.closest("[data-agent-starter]");
    if (starter) {
      const prompts = {
        hardware: t("agent.starterHardwarePrompt"),
        models: t("agent.starterModelsPrompt"),
        local: t("agent.starterLocalPrompt"),
      };
      const input = document.getElementById("agent-input");
      if (input && prompts[starter.dataset.agentStarter]) {
        input.value = prompts[starter.dataset.agentStarter];
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.focus();
        input.scrollIntoView({ block: "nearest" });
      }
      return;
    }
    const openBtn = e.target.closest("[data-open]");
    if (openBtn) {
      try {
        await api.openPath(openBtn.dataset.open);
      } catch (err) {
        toast(t("agent.openFailed", { err: err.message || err }), { kind: "err" });
      }
      return;
    }
    const copyCodeBtn = e.target.closest('[data-msg-action="copy-code"]');
    if (copyCodeBtn) {
      try {
        const code = decodeURIComponent(escape(atob(copyCodeBtn.dataset.code || "")));
        await navigator.clipboard.writeText(code);
        copyCodeBtn.textContent = t("agent.copied");
        setTimeout(() => { copyCodeBtn.textContent = t("agent.copyCode"); }, 1400);
      } catch (err) {
        toast(t("agent.copyFailed", { err: err.message || err }), { kind: "err" });
      }
      return;
    }
    const delBtn = e.target.closest('[data-msg-action="delete-msg"]');
    if (delBtn) { await _deleteMessage(delBtn); return; }
    const editBtn = e.target.closest('[data-msg-action="edit-msg"]');
    if (editBtn) { _startInlineEdit(editBtn); return; }
  });
}

async function _deleteMessage(btn) {
  if (_busy) return;
  const div = btn.closest(".agent-msg");
  const mid = Number(div && div.dataset.msgId);
  if (!mid) return;
  if (!window.confirm(t("agent.deleteConfirm"))) return;
  try {
    _busy = true;
    btn.disabled = true;
    await api.agentDeleteMessage(_sessionId, mid);
    await Promise.all([_loadSessionMessages(), _loadSessionList()]);
    toast(t("agent.deleteDone"), { kind: "ok" });
  } catch (err) {
    toast(t("agent.deleteFailed", { err: err.message || err }), { kind: "err" });
  } finally {
    _busy = false;
  }
}

// Turn a user message into an inline editor (save / cancel).
function _startInlineEdit(editBtn) {
  if (_busy) return;
  const div = editBtn.closest(".agent-msg");
  if (!div || div.dataset.editing === "1") return;
  const mid = Number(div.dataset.msgId);
  const contentEl = div.querySelector(".agent-msg-content");
  const actionsEl = div.querySelector(".agent-msg-actions");
  if (!contentEl || !mid) return;

  const originalHtml = contentEl.innerHTML;
  const originalText = (contentEl.textContent || "").trim();
  div.dataset.editing = "1";
  contentEl.innerHTML = "";
  const ta = document.createElement("textarea");
  ta.className = "agent-edit-input";
  ta.value = originalText;
  contentEl.appendChild(ta);
  actionsEl.innerHTML = "";

  const saveBtn = document.createElement("button");
  saveBtn.type = "button";
  saveBtn.className = "agent-msg-btn";
  saveBtn.textContent = t("agent.saveResend");
  const cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.className = "agent-msg-btn";
  cancelBtn.textContent = t("agent.cancelEdit");
  actionsEl.appendChild(saveBtn);
  actionsEl.appendChild(cancelBtn);
  ta.focus();
  ta.setSelectionRange(ta.value.length, ta.value.length);

  const cancel = () => {
    delete div.dataset.editing;
    contentEl.innerHTML = originalHtml;
    _loadSessionMessages();
  };
  cancelBtn.addEventListener("click", cancel);
  saveBtn.addEventListener("click", async () => {
    const newText = ta.value.trim();
    if (!newText) { toast(t("agent.emptyContent"), { kind: "err" }); return; }
    saveBtn.disabled = true;
    cancelBtn.disabled = true;
    await _editAndResend(mid, newText);
  });
}

// Cherry-Studio "edit & resend": persist the edited user turn (which also
// suffix-trims everything after it), then have the agent re-answer it.
async function _editAndResend(mid, newText) {
  if (_busy) return;
  const thinking = document.getElementById("agent-thinking");
  const thinkingText = document.getElementById("agent-thinking-text");
  try {
    _busy = true;
    // 1) Persist the edited user turn + drop everything after it.
    await api.agentEditMessage(_sessionId, mid, newText);
    // 2) The edited row is now the pending (last) user message. The normal chat
    //    path re-adds a user turn, so drop this pending row first — otherwise we
    //    would end up with two identical user bubbles. This mirrors how
    //    `regenerate` trims the user turn before re-running it.
    await api.agentDeleteMessage(_sessionId, mid);
    // 3) Re-send via the normal chat path (fresh user turn + assistant answer).
    if (thinking) { thinking.style.display = "flex"; thinkingText.textContent = t("agent.thinking"); }
    const res = unwrap(await api.agentChat({ message: newText, session_id: _sessionId }));
    await _loadSessionMessages();
    await _loadSessionList();
    if (!res.ok) toast(res.error || t("agent.resendFailed"), { kind: "err" });
  } catch (e) {
    toast(t("agent.editResendFailed", { err: e.message || e }), { kind: "err" });
    await _loadSessionMessages();
  } finally {
    _busy = false;
    if (thinking) thinking.style.display = "none";
  }
}

async function _copyText(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    toast(t("agent.copiedMsg"), { kind: "ok" });
  } catch (_) {
    toast(t("agent.copyFailedMsg"), { kind: "err" });
  }
}

// Regenerate the last assistant answer (backend trims the final pair and
// re-runs); then redraw the whole session so the UI matches the store.
async function _regenerate() {
  if (_busy) return;
  try {
    _busy = true;
    await api.agentRegenerate(_sessionId);
    await _loadSessionMessages();
  } catch (e) {
    console.warn("regenerate failed:", e);
  } finally {
    _busy = false;
  }
}

// ---------------------------------------------------------------------------
// v4.19.7 — trace review modal (ATIF replay timeline, read-only)
// ---------------------------------------------------------------------------
function _ensureTraceModal() {
  let root = document.getElementById("agent-trace-dialog");
  if (root) return root;
  root = document.createElement("div");
  root.id = "agent-trace-dialog";
  root.className = "agent-modal";
  root.hidden = true;
  root.setAttribute("role", "dialog");
  root.setAttribute("aria-modal", "true");
  const card = document.createElement("div");
  card.className = "agent-modal-card agent-trace-card";
  root.appendChild(card);
  document.body.appendChild(root);
  return root;
}

function _traceEventNode(ev) {
  const row = document.createElement("div");
  row.className = `agent-trace-event agent-trace-${ev.kind}`;
  const badge = document.createElement("span");
  badge.className = "agent-trace-badge";
  badge.textContent = ev.kind === "tool_call" ? "🔧 " + (ev.tool_name || "tool")
    : ev.kind === "observation" ? "📥 " + t("agent.traceObservation")
    : ev.source === "user" ? "🧑 " + t("agent.traceUser")
    : ev.source === "system" ? "⚙️ " + t("agent.traceSystem") : "🤖 " + t("agent.traceAgent");
  row.appendChild(badge);
  if (ev.kind === "tool_call") {
    const pre = document.createElement("pre");
    pre.className = "agent-trace-args";
    try { pre.textContent = JSON.stringify(ev.tool_args ?? {}, null, 2); }
    catch (_) { pre.textContent = String(ev.tool_args); }
    row.appendChild(pre);
  } else {
    const body = document.createElement("div");
    body.className = "agent-trace-text";
    body.textContent = ev.text || "";
    row.appendChild(body);
  }
  return row;
}

async function openTraceReview(sessionId) {
  const root = _ensureTraceModal();
  const card = root.querySelector(".agent-modal-card");
  card.replaceChildren();
  const head = document.createElement("div");
  head.className = "agent-modal-head";
  const h3 = document.createElement("h3");
  h3.textContent = t("agent.traceViewTitle");
  const close = document.createElement("button");
  close.type = "button";
  close.className = "agent-modal-close";
  close.setAttribute("aria-label", t("agent.traceClose"));
  close.textContent = "×";
  head.append(h3, close);
  const body = document.createElement("div");
  body.className = "agent-trace-body";
  body.textContent = t("agent.traceLoading");
  card.append(head, body);
  root.hidden = false;
  close.addEventListener("click", () => { root.hidden = true; });

  let payload;
  try {
    payload = unwrap(await api.agentExportTrace(sessionId, 1));
  } catch (err) {
    body.textContent = t("agent.traceLoadFailed", { err: err.message || err });
    return;
  }
  const summary = payload.summary || {};
  const ok = (payload.trace && payload.trace.validation && payload.trace.validation.ok) !== false;
  const meta = document.createElement("p");
  meta.className = "hint";
  meta.textContent = t("agent.traceSummary", {
    steps: summary.steps ?? 0,
    calls: summary.tool_calls ?? 0,
    state: ok ? t("agent.traceValid") : t("agent.traceInvalid"),
  });
  const timeline = document.createElement("div");
  timeline.className = "agent-trace-timeline";
  const events = payload.events || [];
  if (!events.length) {
    const p = document.createElement("p");
    p.className = "mut tiny";
    p.textContent = t("agent.traceEmpty");
    timeline.appendChild(p);
  } else {
    for (const ev of events) timeline.appendChild(_traceEventNode(ev));
  }
  const foot = document.createElement("div");
  foot.className = "mcp-input-foot";
  const dl = document.createElement("button");
  dl.type = "button";
  dl.className = "btn btn-sm";
  dl.textContent = t("agent.exportTrace");
  dl.addEventListener("click", async () => {
    try {
      const trace = unwrap(await api.agentExportTrace(sessionId));
      const text = typeof trace === "string" ? trace : JSON.stringify(trace, null, 2);
      const blob = new Blob([text], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `session-${sessionId.slice(0, 8)}-trace.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => { try { URL.revokeObjectURL(url); } catch (_) {} }, 1000);
      toast(t("agent.exportTraceDone"), { kind: "ok" });
    } catch (err) {
      toast(t("agent.exportTraceFailed", { err: err.message || err }), { kind: "err" });
    }
  });
  foot.appendChild(dl);
  body.replaceChildren(meta, timeline, foot);
}
