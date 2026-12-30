(() => {
  const html = document.documentElement;
  const themeBtn = document.getElementById("theme-toggle");
  const form = document.getElementById("run-form");
  const runBtn = document.getElementById("run-btn");
  const clearBtn = document.getElementById("clear-btn");
  const logEl = document.getElementById("log");
  const agentInput = document.getElementById("agent-type");
  const resultPanel = document.getElementById("result-panel");
  const resultText = document.getElementById("result-text");
  const resultHint = document.getElementById("result-hint");
  const tracePanel = document.getElementById("trace-panel");
  const traceIdEl = document.getElementById("trace-id");
  const copyTraceBtn = document.getElementById("copy-trace-btn");
  const traceHint = document.getElementById("trace-hint");
  const configSummary = document.getElementById("config-summary");
  const runStateText = document.getElementById("run-state-text");
  const terminalMeta = document.getElementById("terminal-meta");
  const pulse = document.getElementById("pulse");
  const progress = document.getElementById("progress");
  const progressList = document.getElementById("progress-list");
  const ignoreTls = document.getElementById("ignore-tls");

  let currentTraceId = "";
  const TRACE_HINT_OK = "Paste into Perses / Tempo. Trace ID only (not traceparent). New ID every Run.";
  const TRACE_HINT_WAIT = "Waiting for Trace ID from the server…";
  const TRACE_HINT_MISS = "No Trace ID from OpenTelemetry yet — check inject-nodejs and pod logs.";

  const HINTS = {
    demonstrated: "Exit 0 — the scenario evidence matched expectations.",
    contradicted: "Exit 1 — evidence contradicted the expected story.",
    inconclusive: "Exit 2 — the run could not prove the outcome.",
  };

  function isDark() {
    return html.classList.contains("pf-v6-theme-dark");
  }

  function setTheme(dark) {
    html.classList.toggle("pf-v6-theme-dark", dark);
    localStorage.setItem("demo-ui-theme", dark ? "dark" : "light");
    themeBtn.setAttribute(
      "aria-label",
      dark ? "Switch to light theme" : "Switch to dark theme",
    );
  }

  themeBtn.addEventListener("click", () => setTheme(!isDark()));
  setTheme(isDark());

  document.querySelectorAll(".agent-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".agent-btn").forEach((other) => {
        other.classList.toggle("pf-m-selected", other === btn);
        other.setAttribute("aria-pressed", other === btn ? "true" : "false");
      });
      agentInput.value = btn.dataset.agent;
    });
  });

  function setRunState(text) {
    runStateText.textContent = text;
  }

  function appendLog(text, className) {
    const span = document.createElement("span");
    if (className) {
      span.className = className;
    }
    span.textContent = text;
    logEl.appendChild(span);
    logEl.scrollTop = logEl.scrollHeight;
  }

  function normalizeTraceId(traceId) {
    const id = String(traceId || "").trim();
    if (!id) {
      return "";
    }
    // Accept either raw trace id or a full traceparent.
    if (id.includes("-")) {
      const parts = id.split("-");
      if (parts.length >= 4 && /^[0-9a-f]{32}$/i.test(parts[1])) {
        return parts[1].toLowerCase();
      }
    }
    if (/^[0-9a-f]{32}$/i.test(id)) {
      return id.toLowerCase();
    }
    return id;
  }

  function showTrace(traceId, opts = {}) {
    if (!tracePanel || !traceIdEl || !copyTraceBtn) {
      return;
    }
    const waiting = Boolean(opts.waiting);
    const normalized = normalizeTraceId(traceId);
    currentTraceId = normalized;
    tracePanel.hidden = false;
    tracePanel.removeAttribute("hidden");
    if (normalized) {
      traceIdEl.value = normalized;
      if ("textContent" in traceIdEl && traceIdEl.tagName !== "INPUT") {
        traceIdEl.textContent = normalized;
      }
      copyTraceBtn.disabled = false;
      copyTraceBtn.textContent = "Copy";
      if (traceHint) {
        traceHint.textContent = TRACE_HINT_OK;
      }
      return;
    }
    traceIdEl.value = "";
    copyTraceBtn.disabled = true;
    copyTraceBtn.textContent = "Copy";
    if (traceHint) {
      traceHint.textContent = waiting ? TRACE_HINT_WAIT : TRACE_HINT_MISS;
    }
  }

  function hideTrace() {
    currentTraceId = "";
    if (!tracePanel) {
      return;
    }
    tracePanel.hidden = true;
    if (traceIdEl) {
      traceIdEl.value = "";
    }
    if (copyTraceBtn) {
      copyTraceBtn.disabled = true;
      copyTraceBtn.textContent = "Copy";
    }
  }

  function clearOutput() {
    logEl.textContent = "";
    resultPanel.hidden = true;
    resultPanel.classList.remove("is-demonstrated", "is-contradicted", "is-inconclusive");
    hideTrace();
    progress.hidden = true;
    progressList.innerHTML = "";
    terminalMeta.textContent = "";
    pulse.hidden = true;
    setRunState("Idle");
  }

  if (copyTraceBtn) {
    copyTraceBtn.addEventListener("click", async () => {
      if (!currentTraceId) {
        return;
      }
      try {
        await navigator.clipboard.writeText(currentTraceId);
        copyTraceBtn.textContent = "Copied";
        setTimeout(() => { copyTraceBtn.textContent = "Copy"; }, 1500);
      } catch (_err) {
        if (traceIdEl && traceIdEl.select) {
          traceIdEl.focus();
          traceIdEl.select();
        }
        try {
          document.execCommand("copy");
          copyTraceBtn.textContent = "Copied";
          setTimeout(() => { copyTraceBtn.textContent = "Copy"; }, 1500);
        } catch (_err2) {
          copyTraceBtn.textContent = "Select & copy";
        }
      }
    });
  }

  clearBtn.addEventListener("click", clearOutput);

  function showResult(label) {
    resultPanel.hidden = false;
    resultPanel.classList.remove("is-demonstrated", "is-contradicted", "is-inconclusive");
    resultPanel.classList.add(`is-${label}`);
    resultText.textContent = label.toUpperCase();
    resultHint.textContent = HINTS[label] || "";
  }

  const STATUS_ICONS = {
    running: '<svg class="demo-status-icon demo-status-icon--running" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2" stroke-dasharray="40 20"/></svg>',
    ok: '<svg class="demo-status-icon demo-status-icon--ok" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M9.0 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4z"/></svg>',
    fail: '<svg class="demo-status-icon demo-status-icon--fail" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M19 6.4 17.6 5 12 10.6 6.4 5 5 6.4 10.6 12 5 17.6 6.4 19 12 13.4 17.6 19 19 17.6 13.4 12z"/></svg>',
    warn: '<svg class="demo-status-icon demo-status-icon--warn" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z"/></svg>',
  };

  function statusIcon(kind, label) {
    return `<span class="demo-status" data-status="${kind}" title="${label}" aria-label="${label}">${STATUS_ICONS[kind]}</span>`;
  }

  function ensureProgressItem(number, name) {
    let item = progressList.querySelector(`[data-number="${number}"]`);
    if (!item) {
      item = document.createElement("li");
      item.dataset.number = String(number);
      item.innerHTML = `<span>${number}. ${name}</span>${statusIcon("running", "Running")}`;
      progressList.appendChild(item);
    } else {
      const status = item.querySelector(".demo-status");
      if (status) {
        status.outerHTML = statusIcon("running", "Running");
      }
    }
    progress.hidden = false;
    progressList.querySelectorAll("li").forEach((li) => li.classList.remove("is-running"));
    item.classList.add("is-running");
    return item;
  }

  function markProgress(number, code) {
    const item = progressList.querySelector(`[data-number="${number}"]`);
    if (!item) {
      return;
    }
    item.classList.remove("is-running");
    const status = item.querySelector(".demo-status");
    let kind = "warn";
    let label = "Inconclusive";
    if (code === 0) {
      kind = "ok";
      label = "Passed";
    } else if (code === 1) {
      kind = "fail";
      label = "Failed";
    }
    if (status) {
      status.outerHTML = statusIcon(kind, label);
    }
  }

  async function loadConfig() {
    try {
      const res = await fetch("/api/config");
      const cfg = await res.json();
      const bits = [];
      if (cfg.clusterDomain) {
        bits.push(cfg.clusterDomain);
      }
      bits.push(`realm ${cfg.realm}`);
      bits.push(cfg.ignoreTls ? "TLS ignore on" : "TLS verify on");
      configSummary.textContent = bits.join(" · ");
      ignoreTls.checked = cfg.ignoreTls !== false;
      if (!cfg.agentDirPresent) {
        appendLog("Warning: agent scripts are not available in this container.\n", "log-stderr");
      }
    } catch (err) {
      configSummary.textContent = "config unavailable";
      appendLog(`Failed to load config: ${err.message}\n`, "log-stderr");
    }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    clearOutput();
    runBtn.disabled = true;
    pulse.hidden = false;
    setRunState("Running");
    showTrace("", { waiting: true });
    const agent = agentInput.value;
    const scenario = form.querySelector('input[name="scenario"]:checked').value;
    const skipTls = ignoreTls.checked;
    const url = `/api/run?agent=${encodeURIComponent(agent)}`
      + `&scenario=${encodeURIComponent(scenario)}`
      + `&ignoreTls=${skipTls ? "true" : "false"}`;
    terminalMeta.textContent = `${agent} · ${scenario}`
      + (skipTls ? " · TLS ignored" : " · TLS verified");
    appendLog(
      `Starting ${agent} / ${scenario}`
        + (skipTls ? " (TLS verification disabled for lab certs)" : " (TLS verification enabled)")
        + "…\n",
      "log-meta",
    );

    try {
      const response = await fetch(url);
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.error || `HTTP ${response.status}`);
      }
      // Header is available immediately; SSE "trace" event is the primary source.
      const headerTrace = response.headers.get("X-Trace-Id")
        || response.headers.get("x-trace-id");
      if (headerTrace) {
        showTrace(headerTrace);
        appendLog(`Trace ID: ${normalizeTraceId(headerTrace)}\n`, "log-meta");
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop() || "";
        for (const part of parts) {
          handleSse(part);
        }
      }
      if (buffer.trim()) {
        handleSse(buffer);
      }
      if (!currentTraceId) {
        showTrace("");
      }
    } catch (err) {
      appendLog(`\n${err.message}\n`, "log-stderr");
      showResult("inconclusive");
      setRunState("Failed");
    } finally {
      runBtn.disabled = false;
      pulse.hidden = true;
    }
  });

  function handleSse(block) {
    const lines = block.split("\n");
    let event = "message";
    let data = "";
    for (const line of lines) {
      if (line.startsWith("event:")) {
        event = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        data += line.slice(5).trim();
      }
    }
    if (!data) {
      return;
    }
    let payload;
    try {
      payload = JSON.parse(data);
    } catch {
      return;
    }
    if (event === "trace") {
      if (payload.traceId) {
        showTrace(payload.traceId);
        appendLog(`Trace ID: ${normalizeTraceId(payload.traceId)}\n`, "log-meta");
        appendLog("(copy the Trace ID field → paste into Perses / Tempo)\n", "log-meta");
      } else {
        showTrace("");
        appendLog("Trace ID unavailable from OpenTelemetry context\n", "log-stderr");
      }
    } else if (event === "status") {
      if (payload.traceId) {
        showTrace(payload.traceId);
      }
    } else if (event === "scenario") {
      ensureProgressItem(payload.number, payload.name);
      appendLog(`\n=== Scenario ${payload.number}: ${payload.name} (${payload.agentType}) ===\n`, "log-meta");
      setRunState(`Scenario ${payload.number}`);
    } else if (event === "log") {
      appendLog(payload.text, payload.stream === "stderr" ? "log-stderr" : "");
    } else if (event === "scenario-done") {
      markProgress(payload.number, payload.code);
      appendLog(`\n(scenario exit ${payload.code})\n`, "log-meta");
    } else if (event === "done") {
      if (payload.traceId) {
        showTrace(payload.traceId);
      }
      appendLog(`\nRun finished: ${payload.label} (exit ${payload.exitCode})\n`, "log-meta");
      showResult(payload.label);
      setRunState(payload.label);
    }
  }

  loadConfig();
})();
