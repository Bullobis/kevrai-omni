// renderer/modules/verifier.js — LLM-as-a-Verifier 自验证择优卡片（AI 引擎页）。
//
// 移植自斯坦福开源的 llm-as-a-verifier（MIT，Terminal-Bench 2.1 自验证：
// DeepSeek V4 Flash 5 条轨迹 + 同模型细粒度打分，Pass@1 78.7% → 88.0%，
// 单任务成本仍约为 Claude Fable 5 的 1/11）。代价是 token 消耗成倍增加：
// N 条候选轨迹 + N+k(N-k)+C(k,2) 次成对校验（× 评分标准数 × 重复次数）。
// 后端是任意返回 logprobs 的 OpenAI 兼容 /chat/completions（本地 vLLM/SGLang
// 或 https://api.deepseek.com）。
"use strict";
import { api } from "./api.js";
import { toast } from "./toast.js";
import { t } from "./i18n.js";
import { escapeHtml } from "./net.js";

const $ = (s, r = document) => r.querySelector(s);

let mounted = false;

function body(res) { return (res && res.body) ? res.body : res; }

function fmtInt(n) { return Number(n || 0).toLocaleString(); }

function parseCriteria(text) {
  const raw = (text || "").trim();
  if (!raw) return "coding";
  const out = {};
  for (const line of raw.split(/\r?\n/)) {
    const s = line.trim();
    if (!s) continue;
    const i = s.indexOf("|");
    if (i <= 0) continue;
    const name = s.slice(0, i).trim();
    const desc = s.slice(i + 1).trim();
    if (name && desc) out[name] = desc;
  }
  return Object.keys(out).length ? out : "coding";
}

function parseCandidates(text) {
  return String(text || "")
    .split(/^\s*---\s*$/m)
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
}

function usageLine(u, label) {
  if (!u) return "";
  return `${label}: ${fmtInt(u.calls)} calls · in ${fmtInt(u.input_tokens)} ` +
    `(cached ${fmtInt(u.cached_input_tokens)}, ${(100 * (u.cache_hit_rate || 0)).toFixed(1)}%) · ` +
    `out ${fmtInt(u.output_tokens)} · reasoning ${fmtInt(u.reasoning_tokens)}`;
}

export function mountVerifierCard() {
  if (mounted) return;
  const pane = document.querySelector("#pane-engines");
  if (!pane) return;
  mounted = true;

  const card = document.createElement("section");
  card.className = "card external-runtime-card";
  card.id = "verifier-card";
  card.innerHTML = `
    <div class="card-head">
      <div>
        <div class="card-title">${t("engines.verifierTitle")}</div>
        <p class="hint">${t("engines.verifierHint")}</p>
      </div>
      <span class="pill" id="verifier-state">${t("app.detecting")}</span>
    </div>
    <p class="mut tiny" id="verifier-detail" aria-live="polite"></p>
    <div class="verifier-switch">
      <label class="verifier-toggle" for="verifier-enabled">
        <input type="checkbox" id="verifier-enabled" />
        <span>${t("engines.verifierToggle")}</span>
      </label>
      <p class="verifier-warn" id="verifier-warn">${t("engines.verifierToggleHint")}</p>
    </div>
    <div class="form-grid">
      <div class="form-row wide">
        <label for="verifier-base">${t("engines.verifierBaseUrl")}</label>
        <input id="verifier-base" type="text" placeholder="http://127.0.0.1:8000/v1" spellcheck="false" />
      </div>
      <div class="form-row">
        <label for="verifier-model">${t("engines.verifierModel")}</label>
        <input id="verifier-model" type="text" placeholder="deepseek-flash" spellcheck="false" />
      </div>
      <div class="form-row">
        <label for="verifier-key">${t("engines.verifierApiKey")}</label>
        <input id="verifier-key" type="password" autocomplete="off" placeholder="sk-…" />
      </div>
      <div class="form-row">
        <label for="verifier-effort">${t("engines.verifierEffort")}</label>
        <select id="verifier-effort">
          <option value="off">off</option>
          <option value="low">low</option>
          <option value="high" selected>high</option>
          <option value="max">max</option>
        </select>
      </div>
      <div class="form-row">
        <label for="verifier-maxtok">${t("engines.verifierMaxTokens")}</label>
        <input id="verifier-maxtok" type="number" min="2048" max="65536" step="1024" value="65536" />
      </div>
    </div>
    <div class="form-actions">
      <button class="secondary" id="verifier-save" type="button">${t("engines.verifierSave")}</button>
      <button class="secondary" id="verifier-probe" type="button">${t("engines.verifierProbe")}</button>
      <button class="secondary" id="verifier-usage-reset" type="button">${t("engines.verifierResetUsage")}</button>
    </div>

    <div class="verifier-body">
      <div class="form-row wide">
        <label for="verifier-problem">${t("engines.verifierProblem")}</label>
        <textarea id="verifier-problem" rows="2" placeholder="${t("engines.verifierProblemPh")}"></textarea>
      </div>
      <div class="form-row wide">
        <label for="verifier-candidates">${t("engines.verifierCandidates")}</label>
        <textarea id="verifier-candidates" rows="8" class="mono" spellcheck="false" placeholder="${t("engines.verifierCandidatesPh")}"></textarea>
      </div>
      <div class="form-row wide">
        <label for="verifier-criteria">${t("engines.verifierCriteria")}</label>
        <textarea id="verifier-criteria" rows="2" placeholder="${t("engines.verifierCriteriaPh")}"></textarea>
      </div>
      <div class="form-grid">
        <div class="form-row"><label for="verifier-neval">${t("engines.verifierNEval")}</label><input id="verifier-neval" type="number" min="1" max="8" value="2" /></div>
        <div class="form-row"><label for="verifier-pivots">${t("engines.verifierPivots")}</label><input id="verifier-pivots" type="number" min="0" max="8" value="1" /></div>
        <div class="form-row"><label for="verifier-seed">${t("engines.verifierSeed")}</label><input id="verifier-seed" type="number" min="0" value="0" /></div>
      </div>
      <div class="form-actions">
        <button class="primary" id="verifier-select" type="button">${t("engines.verifierSelect")}</button>
        <button class="secondary" id="verifier-compare" type="button">${t("engines.verifierCompare")}</button>
      </div>
      <p class="hint">${t("engines.verifierCostHint")}</p>
      <p class="mut tiny" id="verifier-usage"></p>
      <div id="verifier-result" class="verifier-result"></div>
    </div>
  `;
  pane.appendChild(card);

  const st = card.querySelector("#verifier-state");
  const detail = card.querySelector("#verifier-detail");
  const baseInput = card.querySelector("#verifier-base");
  const modelInput = card.querySelector("#verifier-model");
  const keyInput = card.querySelector("#verifier-key");
  const effortInput = card.querySelector("#verifier-effort");
  const maxTokInput = card.querySelector("#verifier-maxtok");
  const enabledInput = card.querySelector("#verifier-enabled");
  const bodyEl = card.querySelector(".verifier-body");
  const selectBtn = card.querySelector("#verifier-select");
  const compareBtn = card.querySelector("#verifier-compare");
  const usageEl = card.querySelector("#verifier-usage");

  function applyEnabled(enabled) {
    enabledInput.checked = !!enabled;
    if (bodyEl) {
      bodyEl.classList.toggle("verifier-off", !enabled);
      bodyEl.querySelectorAll("input, textarea, button").forEach((el) => { el.disabled = !enabled; });
    }
  }
  const out = card.querySelector("#verifier-result");

  function paintUsage(u) {
    usageEl.textContent = u && u.calls
      ? usageLine(u, t("engines.verifierUsageTitle"))
      : t("engines.verifierUsageEmpty");
  }

  function paintStatus(s) {
    if (!s) return;
    const cfg = s.config || {};
    if (cfg.base_url && document.activeElement !== baseInput) baseInput.value = cfg.base_url;
    if (cfg.model && document.activeElement !== modelInput) modelInput.value = cfg.model;
    if (cfg.effort) effortInput.value = cfg.effort;
    if (cfg.max_tokens) maxTokInput.value = cfg.max_tokens;
    keyInput.placeholder = cfg.has_api_key ? t("engines.verifierKeySet") : "sk-…";
    applyEnabled(!!s.enabled);
    st.textContent = !s.enabled ? t("engines.verifierDisabled")
      : s.reachable ? t("engines.verifierReachable")
      : s.configured ? t("engines.verifierUnreachable") : t("engines.verifierNotConfigured");
    st.className = "pill " + (!s.enabled ? "" : s.reachable ? "ok" : s.configured ? "warn" : "");
    detail.textContent = (cfg.base_url || "") +
      (s.models && s.models.length ? " · " + s.models.slice(0, 6).join(", ") : "") +
      (s.error ? " · " + s.error : "") +
      (cfg.deepseek_mode ? " · DeepSeek mode (thinking + reasoning_effort)" : "");
    paintUsage(s.usage);
  }

  async function refresh(probe = true) {
    try {
      const res = body(await api.verifierStatus(probe));
      paintStatus(res || {});
    } catch (e) {
      st.textContent = t("engines.verifierUnreachable");
      st.className = "pill warn";
      detail.textContent = e.message || String(e);
    }
  }

  card.querySelector("#verifier-save").addEventListener("click", async () => {
    try {
      const res = body(await api.verifierConfig({
        base_url: baseInput.value.trim(),
        model: modelInput.value.trim(),
        api_key: keyInput.value,
        effort: effortInput.value,
        max_tokens: Number(maxTokInput.value) || 65536,
      }));
      if (res && res.ok === false) { toast(res.error || t("engines.verifierSaveFailed"), { kind: "err" }); return; }
      keyInput.value = "";
      toast(t("engines.verifierSaved"), { kind: "ok" });
      await refresh(true);
    } catch (e) { toast(e.message, { kind: "err" }); }
  });
  card.querySelector("#verifier-probe").addEventListener("click", () => refresh(true));
  enabledInput.addEventListener("change", async () => {
    const want = enabledInput.checked;
    applyEnabled(want);
    try {
      const res = body(await api.verifierConfig({ enabled: want }));
      if (res && res.ok === false) {
        applyEnabled(!want);
        toast(res.error || t("engines.verifierSaveFailed"), { kind: "err" });
        return;
      }
      toast(t("engines.verifierSaved"), { kind: "ok" });
      await refresh(want);
    } catch (e) {
      applyEnabled(!want);
      toast(e.message || String(e), { kind: "err" });
    }
  });
  card.querySelector("#verifier-usage-reset").addEventListener("click", async () => {
    try {
      const res = body(await api.verifierUsageReset());
      paintUsage((res && res.usage) || {});
    } catch (e) { toast(e.message, { kind: "err" }); }
  });

  function numOr(sel, fallback) {
    const raw = card.querySelector(sel).value.trim();
    if (raw === "") return fallback;
    const n = Number(raw);
    return Number.isFinite(n) ? n : fallback;
  }

  function basePayload() {
    return { criteria: parseCriteria(card.querySelector("#verifier-criteria").value) };
  }

  card.querySelector("#verifier-select").addEventListener("click", async () => {
    const btn = card.querySelector("#verifier-select");
    const problem = card.querySelector("#verifier-problem").value.trim();
    const candidates = parseCandidates(card.querySelector("#verifier-candidates").value);
    if (!problem) { toast(t("engines.verifierNeedProblem"), { kind: "err" }); return; }
    if (candidates.length < 2) { toast(t("engines.verifierNeedCandidates"), { kind: "err" }); return; }
    btn.disabled = true;
    out.innerHTML = `<p class="muted">${escapeHtml(t("engines.verifierRunning"))}</p>`;
    try {
      const res = body(await api.verifierSelect({
        problem, candidates, ...basePayload(),
        n_evaluations: numOr("#verifier-neval", 2),
        pivots: numOr("#verifier-pivots", 1),
        seed: numOr("#verifier-seed", 0),
        max_workers: 4,
      }));
      if (!res || res.ok === false) {
        out.innerHTML = `<div class="sculta-error"><strong>${escapeHtml(t("engines.verifierFailed"))}</strong>` +
          `<pre class="sculta-pre">${escapeHtml(String((res && res.error) || ""))}</pre></div>`;
        return;
      }
      const scores = res.scores || [];
      const maxScore = Math.max(...scores, 0.0001);
      const rows = (res.ranking || []).map((idx, rank) => {
        const s = scores[idx] || 0;
        const isBest = idx === res.index;
        const preview = String(candidates[idx] || "").replace(/\s+/g, " ").slice(0, 90);
        return `<li class="verifier-rank ${isBest ? "best" : ""}">` +
          `<span class="verifier-pos">#${rank + 1}</span> ` +
          `<span class="verifier-cand">${escapeHtml(t("engines.verifierCandidateLabel", { n: idx + 1 }))}: ${escapeHtml(preview)}${isBest ? " 👑" : ""}</span>` +
          `<span class="verifier-bar"><span style="width:${Math.round(100 * s / maxScore)}%"></span></span>` +
          `<span class="verifier-score">${s.toFixed(4)}</span></li>`;
      }).join("");
      out.innerHTML =
        `<h3 class="mm-answer-title">${escapeHtml(t("engines.verifierWinner", { n: res.index + 1 }))}</h3>` +
        `<ul class="verifier-ranks">${rows}</ul>` +
        `<div class="verifier-preview"><pre class="sculta-pre">${escapeHtml(String(res.best || "").slice(0, 4000))}</pre></div>` +
        `<p class="mut tiny">${escapeHtml(t("engines.verifierStats", {
          cmp: res.n_comparisons, crit: (res.criteria || []).length,
          rep: res.n_evaluations, piv: res.pivots, err: res.errors || 0,
        }))}</p>` +
        `<p class="mut tiny">${escapeHtml(usageLine(res.usage, t("engines.verifierUsageDelta")))}</p>`;
    } catch (e) {
      out.innerHTML = `<div class="sculta-error"><pre class="sculta-pre">${escapeHtml(e.message || String(e))}</pre></div>`;
    } finally {
      btn.disabled = false;
      refresh(true).catch(() => {});
    }
  });

  card.querySelector("#verifier-compare").addEventListener("click", async () => {
    const btn = card.querySelector("#verifier-compare");
    const problem = card.querySelector("#verifier-problem").value.trim();
    const candidates = parseCandidates(card.querySelector("#verifier-candidates").value);
    if (!problem || candidates.length < 2) { toast(t("engines.verifierNeedCandidates"), { kind: "err" }); return; }
    btn.disabled = true;
    out.innerHTML = `<p class="muted">${escapeHtml(t("engines.verifierRunning"))}</p>`;
    try {
      const res = body(await api.verifierCompare({
        problem, candidate_a: candidates[0], candidate_b: candidates[1], ...basePayload(),
        n_evaluations: numOr("#verifier-neval", 1),
      }));
      if (!res || res.ok === false) {
        out.innerHTML = `<div class="sculta-error"><pre class="sculta-pre">${escapeHtml(String((res && res.error) || ""))}</pre></div>`;
        return;
      }
      const a = Number(res.reward_a || 0), b = Number(res.reward_b || 0);
      const winner = a === b ? t("engines.verifierTie") : t("engines.verifierBetter", { n: a > b ? 1 : 2 });
      out.innerHTML =
        `<h3 class="mm-answer-title">${escapeHtml(t("engines.verifierCompareTitle"))}</h3>` +
        `<p>${escapeHtml(t("engines.verifierCandidateLabel", { n: 1 }))}: <strong>${a.toFixed(4)}</strong> · ` +
        `${escapeHtml(t("engines.verifierCandidateLabel", { n: 2 }))}: <strong>${b.toFixed(4)}</strong> — ${escapeHtml(winner)}</p>` +
        `<p class="mut tiny">${escapeHtml(t("engines.verifierCriteriaUsed", { crit: (res.criteria || []).join(", "), rep: res.n_evaluations }))}</p>` +
        `<p class="mut tiny">${escapeHtml(usageLine(res.usage, t("engines.verifierUsageDelta")))}</p>`;
    } catch (e) {
      out.innerHTML = `<div class="sculta-error"><pre class="sculta-pre">${escapeHtml(e.message || String(e))}</pre></div>`;
    } finally {
      btn.disabled = false;
      refresh(true).catch(() => {});
    }
  });

  refresh(true);
  window.addEventListener("kevrai:view-change", (e) => {
    if (e.detail && e.detail.view === "engines") refresh(false).catch(() => {});
  });
}