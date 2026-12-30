#!/usr/bin/env node
"use strict";

const express = require("express");
const { spawn } = require("child_process");
const path = require("path");
const fs = require("fs");
const basicAuth = require("basic-auth");
const bcrypt = require("bcryptjs");

// Load @opentelemetry/api from the operator autoinstrumentation mount first.
// Requiring only the app's node_modules copy often gets a second API instance
// that cannot see the Express span (empty inject → no Trace ID in the UI).
function loadOtelApi() {
  const candidates = [
    "/otel-auto-instrumentation-nodejs/node_modules/@opentelemetry/api",
    "/otel-auto-instrumentation/node_modules/@opentelemetry/api",
    path.join(__dirname, "node_modules", "@opentelemetry", "api"),
    "@opentelemetry/api",
  ];
  for (const candidate of candidates) {
    try {
      const api = require(candidate);
      if (api && api.propagation && api.context) {
        console.log(`OpenTelemetry API loaded from ${candidate}`);
        return api;
      }
    } catch (_err) {
      // try next
    }
  }
  console.warn("OpenTelemetry API not available; Trace ID panel will be empty");
  return null;
}

const otelApi = loadOtelApi();

function parseTraceparent(traceparent) {
  if (!traceparent) {
    return { traceId: null, spanId: null, traceparent: null };
  }
  const parts = String(traceparent).trim().split("-");
  if (parts.length < 4) {
    return { traceId: null, spanId: null, traceparent: null };
  }
  const traceId = parts[1];
  const spanId = parts[2];
  if (!traceId || traceId === "00000000000000000000000000000000") {
    return { traceId: null, spanId: null, traceparent: null };
  }
  return { traceId, spanId, traceparent: String(traceparent).trim() };
}

function activeTraceInfo() {
  // Each /api/run hit ⇒ new Express root span ⇒ new traceId.
  if (!otelApi) {
    return { traceId: null, spanId: null, traceparent: null };
  }
  try {
    const carrier = {};
    otelApi.propagation.inject(otelApi.context.active(), carrier);
    const fromCarrier = parseTraceparent(carrier.traceparent);
    if (fromCarrier.traceId) {
      return fromCarrier;
    }
    const span = otelApi.trace.getSpan(otelApi.context.active());
    const sc = span && span.spanContext ? span.spanContext() : null;
    if (sc && sc.traceId && sc.traceId !== "00000000000000000000000000000000") {
      const sampled = (sc.traceFlags & 1) === 1 ? "01" : "00";
      return {
        traceId: sc.traceId,
        spanId: sc.spanId,
        traceparent: `00-${sc.traceId}-${sc.spanId}-${sampled}`,
      };
    }
  } catch (err) {
    console.warn("activeTraceInfo failed:", err.message);
  }
  return { traceId: null, spanId: null, traceparent: null };
}

function envWithTraceContext(baseEnv, trace) {
  const env = { ...baseEnv };
  const info = trace && trace.traceparent ? trace : activeTraceInfo();
  if (info.traceparent) {
    env.TRACEPARENT = info.traceparent;
  }
  if (!otelApi) {
    return env;
  }
  try {
    const carrier = {};
    otelApi.propagation.inject(otelApi.context.active(), carrier);
    if (carrier.traceparent) {
      env.TRACEPARENT = carrier.traceparent;
    }
    if (carrier.tracestate) {
      env.TRACESTATE = carrier.tracestate;
    }
    if (carrier.baggage) {
      env.BAGGAGE = carrier.baggage;
    }
  } catch (_err) {
    // keep TRACEPARENT from info if inject failed
  }
  return env;
}

const PORT = Number(process.env.PORT || 8080);
const ROOT = __dirname;
const AGENT_DIR = process.env.AGENT_DIR
  || path.resolve(ROOT, "..", "agent");
const PUBLIC = path.join(ROOT, "public");
const PF = path.join(ROOT, "node_modules", "@patternfly", "patternfly");

const AGENT_FILES = {
  simple: "agent.py",
  llm: "llm_agent.py",
  mcp: "mcp_llm_agent.py",
};

const SCENARIOS = {
  1: "no-auth",
  2: "with-auth",
  3: "scope-violation",
};

function configFromEnv() {
  const domain = process.env.CLUSTER_DOMAIN || "";
  return {
    clusterDomain: domain,
    targetUnsecured: process.env.TARGET_UNSECURED
      || (domain && `https://target-api-unsecured-agent-demo.${domain}`) || "",
    targetSecured: process.env.TARGET_SECURED
      || (domain && `https://target-api-secured-agent-demo.${domain}`) || "",
    mcpUnsecured: process.env.MCP_UNSECURED
      || (domain && `https://mcp-server-unsecured-mcp-server.${domain}`) || "",
    mcpSecured: process.env.MCP_SECURED
      || (domain && `https://mcp-server-secured-mcp-server.${domain}`) || "",
    keycloakUrl: process.env.KEYCLOAK_URL
      || (domain && `https://keycloak-keycloak.${domain}`) || "",
    llmUrl: process.env.LLM_URL
      || (domain && `https://llm-server-llm-serving.${domain}`) || "",
    clientId: process.env.CLIENT_ID || "deployment-agent",
    realm: process.env.KEYCLOAK_REALM || "agents",
    // Lab default: accept OpenShift router self-signed certs.
    validateCerts: String(process.env.VALIDATE_CERTS || "false").toLowerCase() === "true",
    ignoreTls: String(process.env.VALIDATE_CERTS || "false").toLowerCase() !== "true",
    hasClientSecret: Boolean(process.env.CLIENT_SECRET || "deployment-agent-secret"),
  };
}

function parseIgnoreTls(queryValue, cfg) {
  if (queryValue === undefined || queryValue === null || queryValue === "") {
    return cfg.ignoreTls;
  }
  const raw = String(queryValue).toLowerCase();
  return !(raw === "0" || raw === "false" || raw === "no" || raw === "off");
}

function buildAgentArgs(agentType, scenarioName, cfg, ignoreTls) {
  const args = ["--scenario", scenarioName, "--realm", cfg.realm];
  // Always pass an explicit TLS policy to the agents for lab Routes.
  if (ignoreTls) {
    args.push("--no-verify");
  }
  if (scenarioName !== "no-auth") {
    args.push(
      "--keycloak-url", cfg.keycloakUrl,
      "--client-id", cfg.clientId,
      "--client-secret", process.env.CLIENT_SECRET || "deployment-agent-secret",
    );
  }
  if (agentType === "simple") {
    const target = scenarioName === "no-auth" ? cfg.targetUnsecured : cfg.targetSecured;
    args.push("--target", target);
  } else if (agentType === "llm") {
    const target = scenarioName === "no-auth" ? cfg.targetUnsecured : cfg.targetSecured;
    args.push("--target", target, "--llm-url", cfg.llmUrl);
  } else {
    const mcp = scenarioName === "no-auth" ? cfg.mcpUnsecured : cfg.mcpSecured;
    args.push("--mcp-url", `${mcp.replace(/\/$/, "")}/mcp`, "--llm-url", cfg.llmUrl);
  }
  return args;
}

function scenarioNumbers(scenario) {
  if (scenario === "all") {
    return [1, 2, 3];
  }
  const n = Number(scenario);
  if (![1, 2, 3].includes(n)) {
    throw new Error("scenario must be 1, 2, 3, or all");
  }
  return [n];
}

function sendSse(res, event, data) {
  res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
}

function stripAnsi(text) {
  return text.replace(/\u001b\[[0-9;]*m/g, "");
}

async function runAgent(file, args, onChunk, ignoreTls, trace) {
  return new Promise((resolve) => {
    const env = envWithTraceContext({
      ...process.env,
      PYTHONUNBUFFERED: "1",
    }, trace);
    if (ignoreTls) {
      // Belt-and-suspenders for any TLS stack that honors these flags.
      env.NODE_TLS_REJECT_UNAUTHORIZED = "0";
      env.PYTHONHTTPSVERIFY = "0";
      env.CURL_CA_BUNDLE = "";
      env.REQUESTS_CA_BUNDLE = "";
      env.SSL_CERT_FILE = "";
    }
    const child = spawn("python3", [path.join(AGENT_DIR, file), ...args], {
      env,
      cwd: AGENT_DIR,
    });
    const push = (stream, chunk) => {
      onChunk(stream, stripAnsi(chunk.toString("utf8")));
    };
    child.stdout.on("data", (c) => push("stdout", c));
    child.stderr.on("data", (c) => push("stderr", c));
    child.on("error", (err) => {
      onChunk("stderr", `Failed to start agent: ${err.message}\n`);
      resolve(2);
    });
    child.on("close", (code) => resolve(code === null ? 2 : code));
  });
}

const HTPASSWD_FILE = process.env.HTPASSWD_FILE || "/etc/demo-ui/htpasswd";
const DEMO_UI_USER = process.env.DEMO_UI_USER || "";
const DEMO_UI_PASSWORD = process.env.DEMO_UI_PASSWORD || "";

function loadHtpasswdEntries(filePath) {
  try {
    const raw = fs.readFileSync(filePath, "utf8");
    const entries = new Map();
    for (const line of raw.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith("#")) {
        continue;
      }
      const idx = trimmed.indexOf(":");
      if (idx <= 0) {
        continue;
      }
      entries.set(trimmed.slice(0, idx), trimmed.slice(idx + 1));
    }
    return entries;
  } catch (err) {
    if (err.code !== "ENOENT") {
      console.warn(`htpasswd read failed (${filePath}): ${err.message}`);
    }
    return null;
  }
}

function verifyPassword(password, hash) {
  if (!hash) {
    return false;
  }
  // htpasswd -B writes $2y$; bcryptjs expects $2a$ / $2b$
  const normalized = hash.replace(/^\$2y\$/, "$2b$");
  if (normalized.startsWith("$2a$") || normalized.startsWith("$2b$")) {
    try {
      return bcrypt.compareSync(password, normalized);
    } catch (_err) {
      return false;
    }
  }
  // Plain fallback for lab-only files (discouraged)
  if (!normalized.startsWith("$")) {
    const a = Buffer.from(password);
    const b = Buffer.from(normalized);
    return a.length === b.length && require("crypto").timingSafeEqual(a, b);
  }
  console.warn("Unsupported htpasswd hash algorithm (use htpasswd -B / bcrypt)");
  return false;
}

function requireUiAuth(req, res, next) {
  const creds = basicAuth(req);
  const entries = loadHtpasswdEntries(HTPASSWD_FILE);

  let ok = false;
  if (creds && entries && entries.has(creds.name)) {
    ok = verifyPassword(creds.pass || "", entries.get(creds.name));
  } else if (creds && DEMO_UI_USER && DEMO_UI_PASSWORD
      && creds.name === DEMO_UI_USER) {
    const a = Buffer.from(creds.pass || "");
    const b = Buffer.from(DEMO_UI_PASSWORD);
    ok = a.length === b.length && require("crypto").timingSafeEqual(a, b);
  }

  if (ok) {
    next();
    return;
  }

  res.set("WWW-Authenticate", 'Basic realm="Agent Security Demo"');
  res.status(401).send("Authentication required");
}

const app = express();
app.disable("x-powered-by");
app.use(express.json({ limit: "32kb" }));

app.get("/health", (_req, res) => {
  res.json({ status: "healthy" });
});

// Everything except probes requires htpasswd (or DEMO_UI_USER/PASSWORD fallback).
app.use(requireUiAuth);

app.get("/api/config", (_req, res) => {
  const cfg = configFromEnv();
  res.json({
    ...cfg,
    agentDirPresent: fs.existsSync(AGENT_DIR),
    agents: Object.keys(AGENT_FILES),
    scenarios: [
      { id: "1", name: "no-auth", label: "1 — No authentication" },
      { id: "2", name: "with-auth", label: "2 — Authenticated" },
      { id: "3", name: "scope-violation", label: "3 — Scope violation" },
      { id: "all", name: "all", label: "All scenarios" },
    ],
  });
});

app.get("/api/run", async (req, res) => {
  const agentType = String(req.query.agent || "mcp");
  const scenario = String(req.query.scenario || "all");
  if (!AGENT_FILES[agentType]) {
    res.status(400).json({ error: "agent must be simple, llm, or mcp" });
    return;
  }
  let numbers;
  try {
    numbers = scenarioNumbers(scenario);
  } catch (err) {
    res.status(400).json({ error: err.message });
    return;
  }

  const cfg = configFromEnv();
  const ignoreTls = parseIgnoreTls(req.query.ignoreTls, cfg);
  if (!cfg.clusterDomain && !cfg.targetSecured && agentType !== "mcp") {
    res.status(503).json({ error: "Set CLUSTER_DOMAIN or target URL environment variables" });
    return;
  }
  if (agentType === "mcp" && !cfg.mcpSecured && !cfg.clusterDomain) {
    res.status(503).json({ error: "Set CLUSTER_DOMAIN or MCP_* URL environment variables" });
    return;
  }
  if (!fs.existsSync(path.join(AGENT_DIR, AGENT_FILES[agentType]))) {
    res.status(503).json({ error: `Agent not found under ${AGENT_DIR}` });
    return;
  }

  // Capture the Express autoinstrumentation span for this /api/run.
  // Retry once after a tick — some operator versions attach context slightly late.
  let trace = activeTraceInfo();
  if (!trace.traceId) {
    await new Promise((r) => setImmediate(r));
    trace = activeTraceInfo();
  }
  if (trace.traceId) {
    console.log(`demo-ui /api/run traceId=${trace.traceId}`);
  } else {
    console.warn("demo-ui /api/run: no active trace context (check inject-nodejs + API path)");
  }

  res.setHeader("Content-Type", "text/event-stream; charset=utf-8");
  res.setHeader("Cache-Control", "no-cache, no-transform");
  res.setHeader("Connection", "keep-alive");
  // Expose to browser fetch() so the UI can read it before SSE parsing.
  res.setHeader("Access-Control-Expose-Headers", "X-Trace-Id");
  if (trace.traceId) {
    res.setHeader("X-Trace-Id", trace.traceId);
  }
  res.flushHeaders?.();

  let worst = 0;
  let cancelled = false;
  req.on("close", () => { cancelled = true; });

  // Keep the OpenShift router from idle-closing the SSE stream while the
  // agent waits on slow CPU inference (no agent stdout during ask_llm).
  const heartbeat = setInterval(() => {
    if (!cancelled && !res.writableEnded) {
      sendSse(res, "status", { state: "running", heartbeat: true, traceId: trace.traceId });
    }
  }, 15000);
  const stopHeartbeat = () => clearInterval(heartbeat);
  req.on("close", stopHeartbeat);
  res.on("close", stopHeartbeat);

  // Dedicated event so the UI always has a place to bind the copy field.
  sendSse(res, "trace", {
    traceId: trace.traceId,
    traceparent: trace.traceparent,
    available: Boolean(trace.traceId),
  });
  sendSse(res, "status", {
    state: "running",
    agentType,
    scenario,
    ignoreTls,
    traceId: trace.traceId,
  });

  try {
    for (const number of numbers) {
      if (cancelled) {
        break;
      }
      const name = SCENARIOS[number];
      const file = AGENT_FILES[agentType];
      const args = buildAgentArgs(agentType, name, cfg, ignoreTls);
      sendSse(res, "scenario", {
        number,
        name,
        agentType,
        ignoreTls,
        command: `python3 ${file} ${args.map((a) => (a.includes("secret") ? "***" : a)).join(" ")}`,
      });
      const code = await runAgent(file, args, (stream, text) => {
        if (!cancelled) {
          sendSse(res, "log", { stream, text });
        }
      }, ignoreTls, trace);
      if (code === 1) {
        worst = 1;
      } else if (code !== 0 && worst === 0) {
        worst = 2;
      }
      sendSse(res, "scenario-done", { number, name, code });
    }

    const label = worst === 0 ? "demonstrated" : worst === 1 ? "contradicted" : "inconclusive";
    sendSse(res, "done", {
      exitCode: worst,
      label,
      traceId: trace.traceId,
    });
  } finally {
    stopHeartbeat();
  }
  res.end();
});

app.use("/vendor/patternfly", express.static(PF, {
  maxAge: "1d",
  index: false,
  fallthrough: false,
}));
app.use(express.static(PUBLIC, { index: "index.html", maxAge: 0 }));

app.use((err, _req, res, _next) => {
  console.error(err);
  if (!res.headersSent) {
    res.status(500).json({ error: "Internal error" });
  }
});

app.listen(PORT, "0.0.0.0", () => {
  console.log(`Demo UI listening on :${PORT}`);
  console.log(`Agents directory: ${AGENT_DIR}`);
});
