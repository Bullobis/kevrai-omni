// renderer/modules/mcp-input.js — interactive MRTR (2026-07-28 input_required)
// dialog. When an MCP tool call needs input from the user, the sidecar parks
// the request and the tool call waits (up to its timeout). This module polls
// for pending requests and shows a form generated from the requested JSON
// schema; the answer resumes the blocked tool call. Declining is always safe.
"use strict";

import { api } from "./api.js";
import { toast } from "./toast.js";
import { t } from "./i18n.js";
import { unwrap } from "./net.js";

let _timer = null;
let _shownId = "";
let _sending = false;

/** Turn a JSON Schema object into a flat list of form field descriptors. */
export function schemaFields(schema) {
  const props = schema && typeof schema === "object" && schema.properties &&
    typeof schema.properties === "object" ? schema.properties : {};
  const required = new Set(Array.isArray(schema?.required) ? schema.required : []);
  return Object.entries(props).map(([name, raw]) => {
    const def = raw && typeof raw === "object" ? raw : {};
    let type = "string";
    if (Array.isArray(def.enum) && def.enum.length) type = "enum";
    else if (def.type === "boolean") type = "boolean";
    else if (def.type === "number" || def.type === "integer") type = "number";
    else if (def.type === "array") type = "array";
    return {
      name,
      type,
      required: required.has(name),
      enum: Array.isArray(def.enum) ? def.enum : [],
      description: typeof def.description === "string" ? def.description : "",
    };
  });
}

/** Coerce one raw form control value into the schema-declared type. */
export function coerceFieldValue(field, raw) {
  if (field.type === "boolean") return raw === true || raw === "true" || raw === "on";
  if (field.type === "number") {
    const n = Number(raw);
    return Number.isFinite(n) ? n : 0;
  }
  if (field.type === "array") {
    return String(raw || "").split(",").map((x) => x.trim()).filter(Boolean);
  }
  return String(raw ?? "");
}

/**
 * Render one request into the modal root. Returns a promise resolving to
 * `{action, content}` when the user answers, or `{action: "decline", content: {}}`
 * when dismissed. Pure DOM, no innerHTML interpolation of server text.
 */
export function buildInputDialog(root, req) {
  return new Promise((resolve) => {
    const card = root.querySelector(".agent-modal-card");
    card.replaceChildren();

    const head = document.createElement("div");
    head.className = "agent-modal-head";
    const h3 = document.createElement("h3");
    h3.textContent = t("mcp.inputTitle");
    const close = document.createElement("button");
    close.type = "button";
    close.className = "agent-modal-close";
    close.setAttribute("aria-label", t("mcp.inputDecline"));
    close.textContent = "×";
    head.append(h3, close);

    const sub = document.createElement("p");
    sub.className = "hint";
    sub.textContent = req.tool ? `${t("mcp.inputTool")}: ${req.tool}` : "";
    const msg = document.createElement("p");
    msg.className = "mcp-input-message";
    msg.textContent = req.message || t("mcp.inputHint");

    const form = document.createElement("div");
    form.className = "mcp-input-form";
    const fields = schemaFields(req.requestedSchema);
    const controls = [];
    for (const f of fields) {
      const row = document.createElement("label");
      row.className = "field";
      const label = document.createElement("span");
      label.textContent = `${f.name}${f.required ? " *" : ""}`;
      let ctrl;
      if (f.type === "enum") {
        ctrl = document.createElement("select");
        ctrl.className = "input";
        for (const v of f.enum) {
          const opt = document.createElement("option");
          opt.value = String(v);
          opt.textContent = String(v);
          ctrl.appendChild(opt);
        }
      } else if (f.type === "boolean") {
        ctrl = document.createElement("input");
        ctrl.type = "checkbox";
      } else if (f.type === "number") {
        ctrl = document.createElement("input");
        ctrl.type = "number";
        ctrl.className = "input";
      } else {
        ctrl = document.createElement("input");
        ctrl.type = "text";
        ctrl.className = "input";
      }
      if (f.description) ctrl.title = f.description;
      row.append(label, ctrl);
      form.appendChild(row);
      controls.push({ field: f, ctrl });
    }
    if (!fields.length) {
      const p = document.createElement("p");
      p.className = "mut tiny";
      p.textContent = t("mcp.inputNoFields");
      form.appendChild(p);
    }

    const foot = document.createElement("div");
    foot.className = "mcp-input-foot";
    const decline = document.createElement("button");
    decline.type = "button";
    decline.className = "btn btn-sm ghost";
    decline.textContent = t("mcp.inputDecline");
    const accept = document.createElement("button");
    accept.type = "button";
    accept.className = "btn btn-sm";
    accept.textContent = t("mcp.inputAccept");
    foot.append(decline, accept);

    card.append(head, sub, msg, form, foot);
    root.hidden = false;

    const finish = (result) => {
      root.hidden = true;
      root.removeEventListener("keydown", onKey);
      resolve(result);
    };
    const onKey = (e) => { if (e.key === "Escape") finish({ action: "decline", content: {} }); };
    root.addEventListener("keydown", onKey);
    close.addEventListener("click", () => finish({ action: "decline", content: {} }));
    decline.addEventListener("click", () => finish({ action: "decline", content: {} }));
    accept.addEventListener("click", () => {
      const content = {};
      for (const { field, ctrl } of controls) {
        const raw = field.type === "boolean" ? ctrl.checked : ctrl.value;
        content[field.name] = coerceFieldValue(field, raw);
      }
      finish({ action: "accept", content });
    });
  });
}

function ensureRoot() {
  let root = document.getElementById("mcp-input-modal");
  if (root) return root;
  root = document.createElement("div");
  root.id = "mcp-input-modal";
  root.className = "agent-modal";
  root.hidden = true;
  root.setAttribute("role", "dialog");
  root.setAttribute("aria-modal", "true");
  const card = document.createElement("div");
  card.className = "agent-modal-card";
  root.appendChild(card);
  document.body.appendChild(root);
  return root;
}

async function pollOnce() {
  if (_sending) return;
  let reqs = [];
  try {
    const res = await api.mcpListInputRequests();
    reqs = unwrap(res).requests || [];
  } catch (_) { return; }
  if (!reqs.length) { _shownId = ""; return; }
  const req = reqs[0];
  if (req.id === _shownId) return;
  _shownId = req.id;
  const root = ensureRoot();
  const answer = await buildInputDialog(root, req);
  _sending = true;
  try {
    await api.mcpRespondInput(req.id, answer.action, answer.content);
    if (answer.action === "accept") toast(t("mcp.inputSent"), { kind: "ok" });
  } catch (err) {
    toast(t("mcp.inputFailed", { err: err.message || err }), { kind: "err" });
  } finally {
    _sending = false;
    _shownId = "";
  }
}

/** Begin polling for pending MRTR requests (idempotent). */
export function startMcpInputPolling(intervalMs = 2500) {
  if (_timer) return;
  _timer = setInterval(() => { pollOnce().catch(() => {}); }, intervalMs);
  pollOnce().catch(() => {});
}