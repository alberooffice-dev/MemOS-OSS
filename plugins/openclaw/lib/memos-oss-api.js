/**
 * Native protocol for a self-hosted (OSS) MemOS server.
 *
 * `memos-cloud-api.js` targets MemOS Cloud at
 * `https://memos.memtensor.cn/api/openmem/v1` — `/search/memory` and
 * `/add/message`, with cloud vocabulary (`conversation_id`,
 * `knowledgebase_ids`, `memory_limit_number`). Those routes do not exist on the
 * OSS server, which serves `/agent/search` and `/agent/add` and speaks
 * `session_id` / `readable_cube_ids` / `top_k`.
 *
 * The important difference is not the spelling. On the cloud protocol the
 * client asserts `user_id` and the knowledge bases it wants; on `/agent/*` the
 * server derives both from the API key, so a payload here deliberately omits
 * `user_id` and `writable_cube_ids` and lets the server decide. That is the
 * whole point of the OSS deployment: an agent cannot address a cube it was not
 * granted, regardless of what it puts in the body.
 *
 * Everything above this layer in `index.js` — hook registration, prompt
 * cleanup, per-agent overrides, throttling, capture strategy — is
 * protocol-independent and unchanged.
 */

import { setTimeout as delay } from "node:timers/promises";

import { resolveAgentConfig, stripOpenClawInjectedPrefix } from "./memos-cloud-api.js";

export const OSS_DEFAULT_BASE_URL = "http://localhost:8001";

/** Search modes accepted by `APISearchRequest.mode` (memos.types.general_types.SearchMode). */
const SEARCH_MODES = new Set(["fast", "fine", "mixture"]);

function truncate(value, maxChars) {
  if (typeof value !== "string") return "";
  const text = value.trim();
  if (!Number.isFinite(maxChars) || maxChars <= 0) return text;
  return text.length > maxChars ? `${text.slice(0, maxChars)}…` : text;
}

function resolveSessionId(cfg, ctx) {
  const raw = cfg.conversationId || ctx?.sessionKey || "";
  if (!raw) return "";
  const prefix = cfg.conversationIdPrefix || "";
  const suffix = cfg.conversationIdSuffix || "";
  return `${prefix}${raw}${suffix}`;
}

// ─── Payload builders ───────────────────────────────────────────────────────

/**
 * Build an `/agent/search` body (server-side `APISearchRequest`).
 *
 * Omissions are deliberate:
 *   - `user_id`            — `scope_search_request` overwrites it from the key.
 *   - `readable_cube_ids`  — unset means "the principal's full read grant",
 *                            normally [agent:self, user:owner, shared:skills],
 *                            which is what an agent wants every turn.
 */
export function buildOssSearchPayload(cfg, prompt, ctx) {
  const agentCfg = resolveAgentConfig(cfg, ctx?.agentId);
  const clean = stripOpenClawInjectedPrefix(prompt || "");
  const query =
    Number.isFinite(agentCfg.maxQueryChars) && agentCfg.maxQueryChars > 0
      ? clean.slice(0, agentCfg.maxQueryChars)
      : clean;

  const mode = SEARCH_MODES.has(agentCfg.searchMode) ? agentCfg.searchMode : "fast";

  const payload = {
    query,
    top_k: Number.isFinite(agentCfg.topK) ? agentCfg.topK : 10,
    mode,
    include_skill_memory: agentCfg.includeSkillMemory !== false,
  };

  if (Number.isFinite(agentCfg.relativity)) payload.relativity = agentCfg.relativity;
  if (agentCfg.includePreference !== undefined) {
    payload.include_preference = Boolean(agentCfg.includePreference);
  }

  const sessionId = resolveSessionId(agentCfg, ctx);
  if (sessionId) payload.session_id = sessionId;

  if (Array.isArray(agentCfg.readableCubeIds) && agentCfg.readableCubeIds.length > 0) {
    payload.readable_cube_ids = agentCfg.readableCubeIds;
  }

  // Constrain the shared cube to skills while the agent's own cubes stay
  // unfiltered. `resolve_filter_for_cube` dispatches per cube; cubes absent
  // from the map get no filter. Top-level and/or may not coexist with per-cube
  // keys server-side, so this is emitted only in the per-cube form.
  if (agentCfg.sharedSkillCube) {
    payload.filter = { [agentCfg.sharedSkillCube]: { memory_type: "SkillMemory" } };
  }

  return payload;
}

/**
 * Build an `/agent/add` body (server-side `APIADDRequest`).
 *
 * `writable_cube_ids` is omitted so the server resolves exactly one target via
 * `default_write_cube()`. Naming several would be actively harmful:
 * `CompositeCubeView.add_memories` fans a write out to *every* cube it is
 * handed, duplicating each memory.
 */
export function buildOssAddPayload(cfg, messages, ctx) {
  const agentCfg = resolveAgentConfig(cfg, ctx?.agentId);

  const clean = (messages || [])
    .filter((m) => m && typeof m.content === "string" && m.content.trim())
    .map((m) => ({
      role: m.role,
      content: truncate(
        m.role === "user" ? stripOpenClawInjectedPrefix(m.content) : m.content,
        agentCfg.maxMessageChars,
      ),
    }))
    .filter((m) => m.content);

  const payload = {
    messages: clean,
    async_mode: agentCfg.asyncMode === false ? "sync" : "async",
  };

  const sessionId = resolveSessionId(agentCfg, ctx);
  if (sessionId) payload.session_id = sessionId;

  return payload;
}

// ─── Transport ──────────────────────────────────────────────────────────────

/**
 * Request helper for `/agent/*`.
 *
 * Separate from `callApi` in `memos-cloud-api.js` because that one is
 * POST-only and `/agent/whoami` is a GET. Retry/timeout shape is kept
 * identical so operators see the same behaviour on both flavours.
 *
 * The `Token ` prefix is intentional: the OSS `verify_api_key` strips a
 * `bearer ` or `token ` prefix case-insensitively, so this matches the cloud
 * client's header and needs no special case.
 */
export async function ossRequest(
  { baseUrl, apiKey, timeoutMs = 5000, retries = 1 },
  path,
  body = undefined,
  method = "POST",
) {
  if (!apiKey) {
    throw new Error("Missing MEMOS API key");
  }

  const url = `${(baseUrl || OSS_DEFAULT_BASE_URL).replace(/\/+$/, "")}${path}`;
  const init = {
    method,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Token ${apiKey}`,
    },
  };
  if (body !== undefined) init.body = JSON.stringify(body);

  let lastError;
  for (let attempt = 0; attempt <= retries; attempt += 1) {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(url, { ...init, signal: controller.signal });
      if (!res.ok) {
        // 401/403 mean the key or the cube grant is wrong. Retrying cannot fix
        // that and only delays the surfacing of a misconfiguration.
        const err = new Error(`HTTP ${res.status}`);
        err.status = res.status;
        if (res.status === 401 || res.status === 403) throw Object.assign(err, { fatal: true });
        throw err;
      }
      return await res.json();
    } catch (err) {
      lastError = err;
      if (err?.fatal || attempt >= retries) break;
      await delay(100 * (attempt + 1));
    } finally {
      clearTimeout(timeoutId);
    }
  }

  throw lastError;
}

export async function ossSearchMemory(cfg, payload) {
  return ossRequest(cfg, "/agent/search", payload);
}

export async function ossAddMessage(cfg, payload) {
  return ossRequest(cfg, "/agent/add", payload);
}

/** Resolved cube scope for this API key. Useful for startup diagnostics. */
export async function ossWhoami(cfg) {
  return ossRequest(cfg, "/agent/whoami", undefined, "GET");
}

// ─── Response formatting ────────────────────────────────────────────────────

/**
 * Flatten one OSS memory bucket.
 *
 * OSS buckets nest one level deeper than the cloud's flat `*_detail_list`:
 * `text_mem: [{memories: [{memory, metadata}]}]`. Some deployments return a
 * bare item instead of a wrapper, so both are accepted.
 */
function flattenBucket(bucket) {
  const out = [];
  for (const entry of Array.isArray(bucket) ? bucket : []) {
    if (!entry || typeof entry !== "object") continue;
    const items = Array.isArray(entry.memories) ? entry.memories : [entry];
    for (const item of items) {
      if (item && typeof item === "object" && typeof item.memory === "string") out.push(item);
    }
  }
  return out;
}

/**
 * Render an OSS search response as an injectable context block.
 *
 * Returns the same `{prependContext, appendSystemContext}` shape the
 * `before_agent_start` hook already consumes, so the call site is unchanged.
 */
export function formatOssRecallHookResult(result, options = {}) {
  const data = result?.data ?? result ?? null;
  if (!data || typeof data !== "object") {
    return { prependContext: "", appendSystemContext: "" };
  }

  const maxItemChars = options.maxItemChars;
  const lines = [];

  const facts = flattenBucket(data.text_mem);
  if (facts.length > 0) {
    lines.push("Facts:");
    for (const item of facts) {
      const text = truncate(item.memory, maxItemChars);
      if (text) lines.push(`- ${text}`);
    }
  }

  const prefs = flattenBucket(data.pref_mem);
  if (prefs.length > 0) {
    lines.push("Preferences:");
    for (const item of prefs) {
      const text = truncate(item.memory, maxItemChars);
      if (text) lines.push(`- ${text}`);
    }
  }

  const note = typeof data.pref_note === "string" ? data.pref_note.trim() : "";
  if (note) lines.push(`Preference note: ${note}`);

  const skills = flattenBucket(data.skill_mem);
  if (skills.length > 0) {
    lines.push("Shared skills:");
    for (const item of skills) {
      const name = item.metadata?.key || item.metadata?.name || "skill";
      const text = truncate(item.memory, maxItemChars);
      if (text) lines.push(`- [${name}] ${text}`);
    }
  }

  if (lines.length === 0) {
    return { prependContext: "", appendSystemContext: "" };
  }

  const block = options.wrapTagBlocks
    ? `<memories>\n${lines.join("\n")}\n</memories>`
    : lines.join("\n");

  return { prependContext: "", appendSystemContext: block };
}
