/**
 * Protocol selection: MemOS Cloud vs a self-hosted (OSS) MemOS server.
 *
 * The two hook sites in `index.js` touch exactly five protocol-dependent
 * functions. Rather than branching on `serverFlavor` at each of them, both
 * protocols are expressed as one shape and picked once per invocation:
 *
 *   buildSearchPayload(cfg, prompt, ctx)   -> object
 *   searchMemory(cfg, payload)             -> Promise<response>
 *   formatRecallHookResult(result, opts)   -> {prependContext, appendSystemContext}
 *   buildAddMessagePayload(cfg, msgs, ctx) -> object
 *   addMessage(cfg, payload)               -> Promise<response>
 *
 * The OSS implementation is self-contained in `memos-oss-api.js`. The cloud
 * one is *not*: `buildSearchPayload` and `buildAddMessagePayload` are defined
 * in `index.js` and close over helpers there (`resolveConversationId`,
 * `getEffectiveAgentId`, `MEMOS_SOURCE`). Importing them here would make
 * `index.js -> protocol.js -> index.js` circular, so the caller passes its
 * cloud protocol in instead. Moving those two builders down into the lib would
 * remove the asymmetry, but it is churn on the path that currently works, and
 * this seam is meant to leave the cloud behaviour untouched.
 *
 * `"cloud"` is the default: an unset or unrecognised `serverFlavor` keeps the
 * previous behaviour rather than silently retargeting a configured deployment.
 */

import {
  buildOssAddPayload,
  buildOssSearchPayload,
  formatOssRecallHookResult,
  ossAddMessage,
  ossSearchMemory,
} from "./memos-oss-api.js";

export const CLOUD_FLAVOR = "cloud";
export const OSS_FLAVOR = "oss";

export const ossProtocol = Object.freeze({
  flavor: OSS_FLAVOR,
  buildSearchPayload: buildOssSearchPayload,
  searchMemory: ossSearchMemory,
  formatRecallHookResult: formatOssRecallHookResult,
  buildAddMessagePayload: buildOssAddPayload,
  addMessage: ossAddMessage,
});

/** Normalise a configured flavour. Unknown values fall back to cloud. */
export function normalizeFlavor(value) {
  return String(value ?? "").trim().toLowerCase() === OSS_FLAVOR ? OSS_FLAVOR : CLOUD_FLAVOR;
}

/**
 * Pick the protocol implementation for this (possibly agent-scoped) config.
 *
 * @param cfg            resolved plugin config; only `serverFlavor` is read
 * @param cloudProtocol  the caller's cloud implementation, returned as-is when
 *                       the flavour is not `"oss"`
 */
export function selectProtocol(cfg, cloudProtocol) {
  return normalizeFlavor(cfg?.serverFlavor) === OSS_FLAVOR ? ossProtocol : cloudProtocol;
}
