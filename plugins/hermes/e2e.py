#!/usr/bin/env python3
"""Hermes MemOS sandbox E2E test — standalone, no gateway."""
import os, sys, json, time
sys.path.insert(0, os.environ.get("PLUGIN_DIR", "/opt/memos-server-hermes-plugin"))
from memos_server_provider import MemosServerProvider

provider = MemosServerProvider()
print("is_available:", provider.is_available())

provider.initialize("hermes-sandbox-e2e-session")
print("scope:", json.dumps(provider._scope, ensure_ascii=False))

# Write: simulate one turn
provider.sync_turn(
    user_content="[HERMES-SANDBOX-CONTAINER] Live E2E turn one. Synthetic. Delete after test.",
    assistant_content="Acknowledged. This is a synthetic test response.",
    session_id="hermes-sandbox-e2e-session",
)
provider.on_session_end([])
print("write_flushed")

# Wait for indexing
time.sleep(3)

# Recall
provider.queue_prefetch("Hermes sandbox container live E2E turn one")
text = provider.prefetch("Hermes sandbox container live E2E turn one")
print("recall_found:", bool(text.strip()))

# Scope tamper via client directly
from memos_server_provider.client import AgentApiClient
client = provider.client
try:
    resp = client.search({"query":"x","readable_cube_ids":["agent:dedus"],"top_k":1})
    print("tampere_status:", resp.get("code", "?"))
except Exception as e:
    print("tampere_status:", type(e).__name__)

print("E2E_COMPLETE")
