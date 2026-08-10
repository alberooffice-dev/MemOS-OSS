#!/usr/bin/env python3
"""Hermes MemOS plugin end-to-end test — runs against a live MemOS server.

Usage:
    MEMOS_SERVER_URL=http://127.0.0.1:8000 \
    MEMOS_API_KEY=krlk_<...> \
    PLUGIN_DIR=./memos_server_provider \
    python3 e2e.py
"""
import os
import sys
import json
import time

sys.path.insert(0, os.environ.get("PLUGIN_DIR", os.path.dirname(__file__)))
from memos_server_provider import MemosServerProvider  # noqa: E402

passed = []
failed = []


def check(name, condition, detail=""):
    if condition:
        passed.append(name)
        print(f"  ✅ {name}")
    else:
        failed.append(f"{name}: {detail}")
        print(f"  ❌ {name} — {detail}")


print("=== Hermes MemOS Plugin E2E ===\n")

# 1. Provider availability
provider = MemosServerProvider()
check("provider_import", provider is not None)
check("is_available", provider.is_available(), "MEMOS_SERVER_URL or MEMOS_API_KEY not set")

if not provider.is_available():
    print("\n⚠️  Provider not configured. Set MEMOS_SERVER_URL and MEMOS_API_KEY.")
    sys.exit(1)

# 2. Initialize
provider.initialize("e2e-test-session")
check("initialize", provider._session_id == "e2e-test-session")

# 3. whoami via client
whoami = provider.client.whoami()
check("whoami_resolved", whoami.get("principal"), f"got: {whoami}")

# 4. Write (sync_turn)
provider.sync_turn(
    user_content="E2E TEST: Hermes plugin write path. wormsoft/agent/medium fallback chain.",
    assistant_content="Acknowledged. This is a synthetic E2E test response.",
    session_id="e2e-test-session",
)
provider.on_session_end([])
print("  ℹ️  write flushed")

# 5. Wait for indexing
time.sleep(3)

# 6. Recall
provider.queue_prefetch("Hermes plugin write path fallback chain")
text = provider.prefetch("Hermes plugin write path fallback chain")
check("recall_found", bool(text.strip()), "no memories recalled")
if text.strip():
    print(f"  ℹ️  recall: {text.strip()[:80]}...")

# 7. Tool: memos_search
res = provider.handle_tool_call("memos_search", {"query": "E2E TEST"})
check("tool_search", "E2E" in res or "memory" in res.lower(), f"got: {res[:80]}")

# 8. Tool: memos_remember
res = provider.handle_tool_call("memos_remember", {"content": "E2E tool test memory"})
check("tool_remember", "stored" in res.lower(), f"got: {res}")

# 9. Tool: memos_publish_user_context
res = provider.handle_tool_call(
    "memos_publish_user_context",
    {
        "type": "decision",
        "content": ["E2E: publish_user_context works with new schema."],
        "source": "user-explicit",
        "confidence": "confirmed",
        "validity": "permanent",
    },
)
check("tool_publish", "published" in res.lower(), f"got: {res}")

# 10. Scope tamper test
try:
    provider.client.search({"query": "x", "readable_cube_ids": ["agent:dedus"], "top_k": 1})
    check("scope_tamper", False, "should have been blocked")
except Exception as e:
    check("scope_tamper", True, f"blocked: {type(e).__name__}")

# Summary
print(f"\n{'='*40}")
print(f"Passed: {len(passed)}/{len(passed)+len(failed)}")
if failed:
    print("Failed:")
    for f in failed:
        print(f"  ❌ {f}")
    sys.exit(1)
else:
    print("✅ ALL TESTS PASSED")
