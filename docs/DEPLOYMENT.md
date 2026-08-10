# MemOS OSS — Deployment Guide for External Agents

> **Complete setup guide for any Hermes or OpenClaw agent to use MemOS shared memory.**

---

## Overview

MemOS OSS provides shared, persistent memory for AI agents. Multiple agents
(Hermes, OpenClaw, or any compatible runtime) share one memory server with
per-agent cube isolation and a shared user-context layer.

```
┌─────────────┐  ┌─────────────┐  ┌─────────────────┐
│   Hermes    │  │  OpenClaw   │  │   Other Agent   │
│   Agent     │  │   Agent     │  │                 │
└──────┬──────┘  └──────┬──────┘  └────────┬────────┘
       │                │                  │
       ▼                ▼                  ▼
  ┌─────────────────────────────────────────────┐
  │           MemOS Server (MemTensor)           │
  │    + Agent Overlay (scoped /agent/* API)    │
  │    + Neo4j + Qdrant + LLM + Embedder        │
  └─────────────────────────────────────────────┘
```

**Key concepts:**

- **Principal**: Agent identity, resolved from API key
- **Cube**: Memory container (`agent:<name>`, `user:<owner>`, `shared:skills`)
- **Scope**: Read/write grants per principal
- **User context**: Shared cube for deliberate publications

---

## Part 1: Server Setup

### Prerequisites

- Linux server (Ubuntu 22.04+ recommended)
- Python 3.11+
- Docker (for Neo4j and Qdrant)
- LLM API access (OpenAI-compatible endpoint)

### 1.1 Clone Repository

```bash
git clone https://github.com/alberooffice-dev/MemOS-OSS.git /opt/memos-oss
cd /opt/memos-oss
```

### 1.2 Install MemOS

```bash
# Create conda environment
conda create -n memos python=3.11 -y
conda activate memos

# Install MemOS from pip (our overlay is applied on top)
pip install "MemoryOS>=2.0.27"

# Apply our overlay patches
SITE=$(python -c "import memos; print(memos.__path__[0])")
cp server/overlay/api/routers/agent_router.py $SITE/api/routers/
cp server/overlay/api/middleware/agent_scope.py $SITE/api/middleware/
cp server/overlay/api/server_api_ext.py $SITE/api/
```

### 1.3 Start Infrastructure (Neo4j + Qdrant)

```bash
cd docker
docker compose up -d
```

Verify:
```bash
docker ps | grep -E "neo4j|qdrant"
# neo4j-memos: Up
# qdrant-memos: Up
```

### 1.4 Configure Environment

Create `/opt/memos/.env`:

```bash
# LLM (chat + rerank + internal)
OPENAI_API_BASE=https://api.openai.com/v1
OPENAI_API_KEY=sk-...

# Reranker (search-time scoring)
MEMRADER_MODEL=gpt-4o-mini
MEMRADER_API_BASE=https://api.openai.com/v1

# Internal LLM (reorganize, extraction)
MOS_INTERNAL_LLM_MODEL=gpt-4o-mini
MOS_INTERNAL_LLM_API_BASE=https://api.openai.com/v1

# Embedder
MOS_EMBEDDER_MODEL=text-embedding-3-small
MOS_EMBEDDER_BACKEND=universal_api
MOS_EMBEDDER_API_BASE=https://api.openai.com/v1
MOS_EMBEDDER_API_KEY=sk-...
EMBEDDING_DIMENSION=1536

# Chat model
MOS_CHAT_MODEL=gpt-4o-mini

# Agent tokens (SHA-256 digests, NOT raw tokens)
MEMOS_AGENT_TOKENS={"my-agent": "<sha256-of-raw-token>"}
MEMOS_AGENT_SCOPES={"my-agent": {"user_id": "owner", "read": ["agent:my-agent", "user:owner", "shared:skills"], "write": ["agent:my-agent"], "user_context": "user:owner"}}
```

### 1.5 Generate Agent Token

```python
import hashlib, secrets

raw_token = "krlk_" + secrets.token_hex(32)
digest = hashlib.sha256(raw_token.encode()).hexdigest()

print(f"Give this to the agent: {raw_token}")
print(f"Put this in MEMOS_AGENT_TOKENS: {digest}")
```

### 1.6 Create systemd Service

```bash
cat > /etc/systemd/system/memos.service << 'EOF'
[Unit]
Description=MemOS API Server
After=network.target docker.target
Wants=docker.target

[Service]
Type=simple
WorkingDirectory=/opt/memos
EnvironmentFile=/opt/memos/.env
ExecStart=/opt/miniconda/envs/memos/bin/python -m dotenv run -- \
  /opt/miniconda/envs/memos/bin/uvicorn memos.api.server_api_ext:app \
  --host 127.0.0.1 --port 8000
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now memos.service
```

### 1.7 Verify Server

```bash
curl -s http://127.0.0.1:8000/health
# {"status":"healthy","version":"2.0.3-krolik",...}

curl -s -X GET http://127.0.0.1:8000/agent/whoami \
  -H "Authorization: Bearer <your-raw-token>"
# {"principal":"my-agent","user_id":"owner",...}
```

### 1.8 Reverse Proxy (HTTPS)

For production, put Caddy/Nginx in front:

**Caddyfile:**
```
memos.example.com {
    handle /agent/* {
        reverse_proxy 127.0.0.1:8000
    }
    handle /health {
        reverse_proxy 127.0.0.1:8000
    }
}
```

---

## Part 2: Agent Plugin Setup

### 2A: Hermes Agent

#### Install Plugin

```bash
git clone https://github.com/alberooffice-dev/MemOS-OSS.git /tmp/memos-oss
cd /tmp/memos-oss/plugins/hermes
HERMES_HOME=~/.hermes bash install.sh
```

#### Configure Credentials

Add to `~/.hermes/.env`:

```bash
MEMOS_SERVER_URL=https://memos.example.com
MEMOS_API_KEY=krlk_<your-raw-token>
```

#### Enable Provider

In `~/.hermes/config.yaml`:

```yaml
memory:
  provider: memos-server
```

#### Restart Hermes

```bash
systemctl restart hermes-gateway
```

#### Verify

```bash
export $(grep MEMOS ~/.hermes/.env | xargs)
curl -s -X GET "$MEMOS_SERVER_URL/agent/whoami" \
  -H "Authorization: Bearer $MEMOS_API_KEY"
```

#### Available Tools

The plugin exposes 4 tools to the agent:

| Tool | Description |
|------|-------------|
| `memos_search` | Search memories across granted cubes |
| `memos_remember` | Store a fact in agent's own cube |
| `memos_skill_list` | List skills in shared cube |
| `memos_publish_user_context` | Publish a claim to shared user cube |

#### Configuration (Environment Variables)

| Variable | Default | Description |
|----------|---------|-------------|
| `MEMOS_SERVER_URL` | required | Server URL |
| `MEMOS_API_KEY` | required | Agent's raw API token |
| `MEMOS_TIMEOUT_MS` | `8000` | Request timeout |
| `MEMOS_RECALL_TOP_K` | `8` | Number of memories to recall |
| `MEMOS_RECALL_MODE` | `fast` | Search mode: `fast` / `fine` |
| `MEMOS_FLUSH_EVERY_MESSAGES` | `12` | Buffer flush interval |

---

### 2B: OpenClaw Agent

#### Install Plugin

```bash
git clone https://github.com/alberooffice-dev/MemOS-OSS.git /tmp/memos-oss
cd /tmp/memos-oss/plugins/openclaw
OPENCLAW_HOME=~/.openclaw \
MEMOS_API_KEY=krlk_<your-raw-token> \
MEMOS_SERVER_URL=https://memos.example.com \
bash install.sh
```

#### Verify in openclaw.json

```json
{
  "plugins": {
    "entries": {
      "memos-cloud-openclaw-plugin": {
        "enabled": true,
        "hooks": {"allowConversationAccess": true},
        "config": {
          "serverFlavor": "oss",
          "baseUrl": "https://memos.example.com",
          "apiKey": "krlk_<your-raw-token>",
          "topK": 8,
          "searchMode": "fast",
          "timeoutMs": 8000
        }
      }
    }
  }
}
```

#### Restart OpenClaw

```bash
systemctl restart openclaw-gateway
```

The plugin hooks into the lifecycle automatically:
- **Before agent starts**: recalls relevant memories, injects as context
- **After each turn**: captures conversation to agent's cube

---

## Part 3: Verification

### 3.1 End-to-End Test (Hermes Plugin)

```bash
cd /tmp/memos-oss/plugins/hermes
MEMOS_SERVER_URL=https://memos.example.com \
MEMOS_API_KEY=krlk_<your-raw-token> \
PLUGIN_DIR=./memos_server_provider \
python3 e2e.py
```

Expected output:
```
=== Hermes MemOS Plugin E2E ===

  ✅ provider_import
  ✅ is_available
  ✅ initialize
  ✅ whoami_resolved
  ℹ️  write flushed
  ✅ recall_found
  ✅ tool_search
  ✅ tool_remember
  ✅ tool_publish
  ✅ scope_tamper

========================================
Passed: 9/9
✅ ALL TESTS PASSED
```

### 3.2 Manual API Test

```bash
# Health
curl -s https://memos.example.com/health

# Whoami
curl -s -X GET https://memos.example.com/agent/whoami \
  -H "Authorization: Bearer $MEMOS_API_KEY"

# Add memory
curl -s -X POST https://memos.example.com/agent/add \
  -H "Authorization: Bearer $MEMOS_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Test memory"}]}'

# Search
curl -s -X POST https://memos.example.com/agent/search \
  -H "Authorization: Bearer $MEMOS_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query":"test","top_k":5}'

# Publish to shared context
curl -s -X POST https://memos.example.com/agent/publish_user_context \
  -H "Authorization: Bearer $MEMOS_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "type": "decision",
    "content": ["Deployed MemOS OSS v0.1.0"],
    "source": "user-explicit",
    "confidence": "confirmed",
    "validity": "permanent"
  }'
```

---

## Part 4: Multi-Agent Setup

Multiple agents share the same server with different principals:

```json
// Server .env
MEMOS_AGENT_TOKENS={
  "hermes-prod": "<digest1>",
  "dedus-openclaw": "<digest2>",
  "assistant-3": "<digest3>"
}

MEMOS_AGENT_SCOPES={
  "hermes-prod": {
    "user_id": "alexey",
    "read": ["agent:hermes-prod", "user:alexey", "shared:skills"],
    "write": ["agent:hermes-prod"],
    "user_context": "user:alexey"
  },
  "dedus-openclaw": {
    "user_id": "alexey",
    "read": ["agent:dedus", "user:alexey", "shared:skills"],
    "write": ["agent:dedus"],
    "user_context": "user:alexey"
  }
}
```

Each agent:
- Writes to its own cube (`agent:<name>`)
- Reads from own + shared cubes
- Can publish to `user:<owner>` via `publish_user_context`

---

## Troubleshooting

### Plugin not loading

```bash
# Check env vars are set
grep MEMOS ~/.hermes/.env

# Check plugin files
ls ~/.hermes/plugins/memory/memos_server/

# Test import
python3 -c "from memos_server_provider import MemosServerProvider; print('OK')"
```

### 401 Unauthorized

- **Cause**: Wrong API key
- **Fix**: Verify raw token (not digest) is in agent config

### 403 Forbidden

- **Cause**: Principal not in scope, or cube not granted
- **Fix**: Check `MEMOS_AGENT_SCOPES` in server `.env`

### Timeout on search/add

- **Cause**: LLM endpoint slow or down
- **Fix**: Increase `MEMOS_TIMEOUT_MS` to 15000

### Empty search results

- **Cause**: Agent's cube is empty, or embedding mismatch
- **Fix**: Add a test memory first, wait 3s for indexing, then search

---

## License

Apache 2.0 — inherited from [MemTensor/MemOS](https://github.com/MemTensor/MemOS).
