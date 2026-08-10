/**
 * Isolated tests for OSS mode. No network: `globalThis.fetch` is replaced.
 *
 * These prove the client's *intent* — that the payload we build matches what
 * `APISearchRequest` / `APIADDRequest` declare, and that the OSS response
 * shape renders. They cannot prove the server accepts it; contract drift would
 * pass here and fail in production. See IMPLEMENTATION_PLAN.md §3.3.
 */

import test from "node:test";
import assert from "node:assert/strict";

import {
  buildOssAddPayload,
  buildOssSearchPayload,
  formatOssRecallHookResult,
  ossRequest,
  ossSearchMemory,
  ossWhoami,
} from "../lib/memos-oss-api.js";
import { CLOUD_FLAVOR, OSS_FLAVOR, normalizeFlavor, selectProtocol } from "../lib/protocol.js";
import { buildConfig } from "../lib/memos-cloud-api.js";

const KEY = `krlk_${"a".repeat(64)}`;

function ossCfg(extra = {}) {
  return { baseUrl: "http://memos.test:8001", apiKey: KEY, topK: 10, ...extra };
}

/** Install a fake fetch; returns the recorded calls and a restore function. */
function stubFetch(handler) {
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init, body: init?.body ? JSON.parse(init.body) : undefined });
    return handler(url, init, calls.length);
  };
  return { calls, restore: () => { globalThis.fetch = original; } };
}

const ok = (payload) => ({ ok: true, status: 200, json: async () => payload });

// ─── Search payload mapping ─────────────────────────────────────────────────

test("search payload uses OSS field names, not cloud ones", () => {
  const p = buildOssSearchPayload(ossCfg({ searchMode: "fine", relativity: 0.4 }), "why is CI red", {
    sessionKey: "sess-9",
  });

  assert.equal(p.query, "why is CI red");
  assert.equal(p.top_k, 10);
  assert.equal(p.mode, "fine");
  assert.equal(p.relativity, 0.4);
  assert.equal(p.session_id, "sess-9");

  for (const cloudOnly of ["conversation_id", "knowledgebase_ids", "memory_limit_number", "source"]) {
    assert.ok(!(cloudOnly in p), `${cloudOnly} is cloud vocabulary and must not be sent`);
  }
});

test("user_id is never asserted by the client", () => {
  const p = buildOssSearchPayload(ossCfg({ userId: "i-am-admin" }), "q", {});
  assert.ok(!("user_id" in p), "the server overwrites user_id from the API key");
});

test("readable_cube_ids is omitted so the server applies the full read grant", () => {
  const p = buildOssSearchPayload(ossCfg(), "q", {});
  assert.ok(!("readable_cube_ids" in p));
});

test("readable_cube_ids is sent only when explicitly configured", () => {
  const p = buildOssSearchPayload(ossCfg({ readableCubeIds: ["shared:skills"] }), "q", {});
  assert.deepEqual(p.readable_cube_ids, ["shared:skills"]);
});

test("an unknown search mode falls back to fast rather than 422ing", () => {
  assert.equal(buildOssSearchPayload(ossCfg({ searchMode: "turbo" }), "q", {}).mode, "fast");
});

test("shared skill cube is constrained with a per-cube filter", () => {
  const p = buildOssSearchPayload(ossCfg({ sharedSkillCube: "shared:skills" }), "q", {});
  assert.deepEqual(p.filter, { "shared:skills": { memory_type: "SkillMemory" } });
  assert.ok(!("and" in p.filter) && !("or" in p.filter),
    "server rejects top-level and/or mixed with per-cube keys");
});

test("no filter is emitted when no shared cube is configured", () => {
  assert.ok(!("filter" in buildOssSearchPayload(ossCfg(), "q", {})));
});

test("query is truncated to maxQueryChars", () => {
  const p = buildOssSearchPayload(ossCfg({ maxQueryChars: 5 }), "abcdefghij", {});
  assert.equal(p.query, "abcde");
});

test("per-agent overrides apply to OSS knobs", () => {
  const cfg = ossCfg({ _agentOverrides: { research: { topK: 3, searchMode: "mixture" } } });
  const p = buildOssSearchPayload(cfg, "q", { agentId: "research" });
  assert.equal(p.top_k, 3);
  assert.equal(p.mode, "mixture");
});

// ─── Add payload mapping ────────────────────────────────────────────────────

test("add payload omits writable_cube_ids so exactly one cube is written", () => {
  const p = buildOssAddPayload(ossCfg(), [{ role: "user", content: "hi" }], {});
  assert.ok(!("writable_cube_ids" in p),
    "CompositeCubeView fans a write out to every cube it is handed");
  assert.ok(!("user_id" in p));
  assert.equal(p.async_mode, "async");
});

test("add payload maps session id and honours sync mode", () => {
  const p = buildOssAddPayload(ossCfg({ asyncMode: false }), [{ role: "user", content: "hi" }], {
    sessionKey: "s1",
  });
  assert.equal(p.session_id, "s1");
  assert.equal(p.async_mode, "sync");
});

test("blank and non-string messages are dropped", () => {
  const p = buildOssAddPayload(ossCfg(), [
    { role: "user", content: "  " },
    { role: "assistant", content: null },
    { role: "user", content: "real" },
  ], {});
  assert.deepEqual(p.messages, [{ role: "user", content: "real" }]);
});

test("message content is truncated to maxMessageChars", () => {
  const p = buildOssAddPayload(ossCfg({ maxMessageChars: 4 }), [
    { role: "assistant", content: "abcdefgh" },
  ], {});
  assert.ok(p.messages[0].content.startsWith("abcd"));
  assert.ok(p.messages[0].content.length <= 5, "truncation adds at most an ellipsis");
});

// ─── Transport ──────────────────────────────────────────────────────────────

test("search posts to /agent/search with a Token auth header", async () => {
  const { calls, restore } = stubFetch(() => ok({ code: 200, data: {} }));
  try {
    await ossSearchMemory(ossCfg(), { query: "q" });
    assert.equal(calls[0].url, "http://memos.test:8001/agent/search");
    assert.equal(calls[0].init.method, "POST");
    assert.equal(calls[0].init.headers.Authorization, `Token ${KEY}`);
  } finally {
    restore();
  }
});

test("whoami is a GET with no body", async () => {
  const { calls, restore } = stubFetch(() => ok({ principal: "hermes-main" }));
  try {
    const res = await ossWhoami(ossCfg());
    assert.equal(calls[0].init.method, "GET");
    assert.equal(calls[0].init.body, undefined);
    assert.equal(res.principal, "hermes-main");
  } finally {
    restore();
  }
});

test("a trailing slash on baseUrl does not produce a double slash", async () => {
  const { calls, restore } = stubFetch(() => ok({}));
  try {
    await ossSearchMemory(ossCfg({ baseUrl: "http://memos.test:8001/" }), {});
    assert.equal(calls[0].url, "http://memos.test:8001/agent/search");
  } finally {
    restore();
  }
});

test("a missing API key fails before any request is made", async () => {
  const { calls, restore } = stubFetch(() => ok({}));
  try {
    await assert.rejects(() => ossSearchMemory({ baseUrl: "http://x" }, {}), /Missing MEMOS API key/);
    assert.equal(calls.length, 0);
  } finally {
    restore();
  }
});

test("a 500 is retried", async () => {
  const { calls, restore } = stubFetch((_u, _i, n) =>
    n === 1 ? { ok: false, status: 500 } : ok({ code: 200 }));
  try {
    await ossRequest(ossCfg(), "/agent/search", {});
    assert.equal(calls.length, 2);
  } finally {
    restore();
  }
});

test("403 is not retried — a bad cube grant will not fix itself", async () => {
  const { calls, restore } = stubFetch(() => ({ ok: false, status: 403 }));
  try {
    await assert.rejects(() => ossRequest(ossCfg(), "/agent/search", {}), /HTTP 403/);
    assert.equal(calls.length, 1, "retrying a scope denial only delays the diagnosis");
  } finally {
    restore();
  }
});

// ─── Response formatting ────────────────────────────────────────────────────

const OSS_RESPONSE = {
  data: {
    text_mem: [{ memories: [{ memory: "alice prefers ruff" }] }],
    pref_mem: [{ memories: [{ memory: "terse answers" }] }],
    skill_mem: [{ memories: [{ memory: "run make openapi", metadata: { key: "openapi" } }] }],
    pref_note: "keep it short",
  },
};

test("formats nested OSS buckets into a context block", () => {
  const { appendSystemContext } = formatOssRecallHookResult(OSS_RESPONSE, { wrapTagBlocks: true });
  assert.match(appendSystemContext, /^<memories>/);
  assert.match(appendSystemContext, /alice prefers ruff/);
  assert.match(appendSystemContext, /terse answers/);
  assert.match(appendSystemContext, /\[openapi\] run make openapi/);
  assert.match(appendSystemContext, /keep it short/);
});

test("accepts a bare item that is not wrapped in `memories`", () => {
  const out = formatOssRecallHookResult({ data: { text_mem: [{ memory: "flat item" }] } });
  assert.match(out.appendSystemContext, /flat item/);
});

test("an empty result yields no block rather than an empty <memories>", () => {
  for (const empty of [{}, { data: {} }, { data: { text_mem: [] } }, null, "nonsense"]) {
    const out = formatOssRecallHookResult(empty, { wrapTagBlocks: true });
    assert.equal(out.appendSystemContext, "", `${JSON.stringify(empty)} should render nothing`);
  }
});

test("malformed bucket entries are skipped, not thrown on", () => {
  const out = formatOssRecallHookResult({
    data: { text_mem: [null, { memories: [{ nope: 1 }, { memory: "kept" }] }] },
  });
  assert.match(out.appendSystemContext, /kept/);
});

// ─── Protocol selection ─────────────────────────────────────────────────────

const FAKE_CLOUD = Object.freeze({ flavor: "cloud", marker: "cloud-impl" });

test("cloud is the default for unset and unknown flavours", () => {
  for (const v of [undefined, "", "CLOUD", "nonsense", null]) {
    assert.equal(normalizeFlavor(v), CLOUD_FLAVOR, `${JSON.stringify(v)} must resolve to cloud`);
    assert.equal(selectProtocol({ serverFlavor: v }, FAKE_CLOUD).marker, "cloud-impl");
  }
});

test("oss is selected case-insensitively", () => {
  for (const v of ["oss", "OSS", " oss "]) {
    assert.equal(normalizeFlavor(v), OSS_FLAVOR);
    assert.equal(selectProtocol({ serverFlavor: v }, FAKE_CLOUD).flavor, OSS_FLAVOR);
  }
});

test("selecting oss swaps all five protocol members", () => {
  const p = selectProtocol({ serverFlavor: "oss" }, FAKE_CLOUD);
  for (const fn of ["buildSearchPayload", "searchMemory", "formatRecallHookResult",
                    "buildAddMessagePayload", "addMessage"]) {
    assert.equal(typeof p[fn], "function", `${fn} missing from the OSS protocol`);
  }
});

// ─── Config defaults ────────────────────────────────────────────────────────

test("buildConfig defaults to cloud so upgrades do not retarget a deployment", () => {
  const cfg = buildConfig({});
  assert.equal(cfg.serverFlavor, "cloud");
  assert.match(cfg.baseUrl, /memtensor\.cn/);
});

test("oss mode without an explicit baseUrl does not fall back to the cloud host", () => {
  const cfg = buildConfig({ serverFlavor: "oss" });
  assert.equal(cfg.serverFlavor, "oss");
  assert.doesNotMatch(cfg.baseUrl, /memtensor\.cn/,
    "an OSS install must never silently send memories to MemOS Cloud");
});

test("an explicit baseUrl is honoured in oss mode", () => {
  assert.equal(
    buildConfig({ serverFlavor: "oss", baseUrl: "https://memos.internal" }).baseUrl,
    "https://memos.internal",
  );
});
