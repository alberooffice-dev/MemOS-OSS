# MemOS Server + Agent Plugins

> **Fork of [MemTensor/MemOS](https://github.com/MemTensor/MemOS) v2.0.27** with multi-agent extensions.

Self-hosted memory server + pluggable agent adapters for **Hermes**, **OpenClaw**, and any compatible agent runtime.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                     MemOS Server                                │
│         (MemTensor/MemOS v2.0.27 + our overlays)              │
│                                                                 │
│   • Core: graph DB (Neo4j) + vector store (Qdrant)           │
│   • API: /agent/* — scoped per-principal                        │
│   • Overlay: agent_router, agent_scope, server_api_ext         │
└──────────────────────────────┬────────────────────────────────┘
                               │
         ┌───────────────────────┼───────────────────────┐
         │                       │                       │
    ┌────▼────┐            ┌─────▼─────┐           ┌────▼────┐
    │ Hermes  │            │ OpenClaw  │           │ Other   │
    │ Plugin  │            │ Plugin    │           │ Agent   │
    │(Python) │            │ (Node.js) │           │ Plugin  │
    └────┬────┘            └─────┬─────┘           └────┬────┘
         │                       │                       │
    ┌────▼────┐            ┌─────▼─────┐           ┌────▼────┐
    │ Hermes  │            │  Dedus    │           │  Your   │
    │ Agent   │            │ (OpenClaw)│           │  Agent  │
    └─────────┘            └───────────┘           └─────────┘
```

**Principals**: Each agent gets a token → SHA-256 digest → `agent:<name>` cube. Shared context lives in `user:<owner>` cube. Explicit publish only — no auto-capture.

---

## Quick Start

### 1. Server (MemOS + our overlays)

```bash
git clone https://github.com/alberooffice-dev/MemOS-OSS.git
cd MemOS-OSS
# Follow upstream install: docker/ or deploy/helm/
# Then apply overlays:
cp server/overlay/api/routers/agent_router.py src/memos/api/routers/
cp server/overlay/api/middleware/agent_scope.py src/memos/api/middleware/
cp server/overlay/api/server_api_ext.py src/memos/api/
```

### 2. Agent Plugin

**Hermes:**
```bash
cp -r plugins/hermes ~/.hermes/plugins/memory/memos_server
# Set in ~/.hermes/config.yaml:
# memory:
#   provider: memos-server
# And env: MEMOS_SERVER_URL, MEMOS_API_KEY
```

**OpenClaw:**
```bash
# Copy plugin dir to OpenClaw plugins path
# Enable in openclaw.json
```

---

## Repository Structure

```
MemOS-OSS/
├── src/               ← upstream MemTensor/MemOS (v2.0.27)
├── apps/              ← upstream plugins & examples
├── docs/              ← upstream docs
├── plugins/
│   ├── hermes/        ← Python MemoryProvider (our code)
│   └── openclaw/      ← JS plugin (our code)
├── server/
│   └── overlay/       ← API patches for scoped /agent/* routes
├── docker/            ← upstream Docker/compose
└── deploy/helm/       ← upstream K8s charts
```

---

## License

Apache 2.0 — inherited from upstream MemTensor/MemOS. Our additions under same license.

## Upstream

- Original: [MemTensor/MemOS](https://github.com/MemTensor/MemOS)
- Sync: `git fetch upstream && git merge upstream/main`
- Our additions: `plugins/`, `server/overlay/`
