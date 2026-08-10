# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- GitHub Actions CI for plugin tests
- OpenClaw plugin install.sh
- `publish_user_context` tool for Hermes plugin
- E2E test suite for Hermes plugin (9/9 passing)

## [0.1.0] - 2026-08-10

### Added
- **Hermes plugin** (`plugins/hermes/`) — Python `MemoryProvider` that talks to
  a self-hosted MemOS server over the scoped `/agent/*` API. Stdlib-only HTTP
  client, no external dependencies. Tools: `memos_search`, `memos_remember`,
  `memos_skill_list`, `memos_publish_user_context`.

- **OpenClaw plugin** (`plugins/openclaw/`) — Node.js lifecycle plugin for
  OpenClaw gateway. Supports both `cloud` and `oss` server flavors. Capture
  (add) and recall (search) hooks via `/agent/*` endpoints.

- **Server overlay** (`server/overlay/`) — API extensions for MemTensor/MemOS:
  - `agent_router.py` — scoped `/agent/*` routes with per-principal cube access
  - `agent_scope.py` — middleware that resolves API key → principal → cube grant
  - `server_api_ext.py` — FastAPI app with auth, rate limiting, security headers

- Forked from [MemTensor/MemOS](https://github.com/MemTensor/MemOS) v2.0.27.
- Apache 2.0 license (inherited from upstream).
