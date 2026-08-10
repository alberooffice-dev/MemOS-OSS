#!/usr/bin/env bash
# install.sh — install the MemOS OSS plugin into a local OpenClaw gateway.
#
# Copies the plugin into the OpenClaw npm projects directory and registers it
# in openclaw.json. Does not restart the gateway — OpenClaw hot-reloads config.
#
# Usage:
#   OPENCLAW_HOME=~/.openclaw ./install.sh
#
# Then configure credentials:
#   MEMOS_API_KEY=krlk_<64 hex>     # agent's own token
#   MEMOS_SERVER_URL=http://127.0.0.1:8000  # or https://memos.internal
#
# And verify:
#   curl -sH "Authorization: Bearer $MEMOS_API_KEY" "$MEMOS_SERVER_URL/agent/whoami"

set -euo pipefail

OPENCLAW_HOME="${OPENCLAW_HOME:-$HOME/.openclaw}"
CONFIG="$OPENCLAW_HOME/openclaw.json"
PLUGIN_ID="memos-cloud-openclaw-plugin"
DEST="$OPENCLAW_HOME/npm/projects/memtensor-${PLUGIN_ID}-local/node_modules/@memtensor/${PLUGIN_ID}"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log() { printf "\033[1;36m[install:memos-openclaw]\033[0m %s\n" "$*"; }
die() { printf "\033[1;31m[install:memos-openclaw]\033[0m %s\n" "$*" >&2; exit 1; }

[[ -d "$OPENCLAW_HOME" ]] || die "OPENCLAW_HOME does not exist: $OPENCLAW_HOME"

log "installing into $DEST"
mkdir -p "$DEST"
cp -R "$SRC/index.js" "$SRC/lib" "$SRC/test" "$DEST/"
cp "$SRC/package.json" "$SRC/openclaw.plugin.json" "$SRC/moltbot.plugin.json" "$SRC/clawdbot.plugin.json" "$DEST/" 2>/dev/null || true

# Register in openclaw.json if not present
if python3 -c "
import json, sys
d = json.load(open('$CONFIG'))
entries = d.get('plugins', {}).get('entries', {})
sys.exit(0 if '$PLUGIN_ID' in entries else 1)
" 2>/dev/null; then
  log "already registered in openclaw.json"
else
  log "registering in openclaw.json"
  python3 -c "
import json
with open('$CONFIG', 'r') as f:
    d = json.load(f)
entries = d.setdefault('plugins', {}).setdefault('entries', {})
entries['$PLUGIN_ID'] = {
    'enabled': True,
    'hooks': {'allowConversationAccess': True},
    'config': {
        'serverFlavor': 'oss',
        'baseUrl': '${MEMOS_SERVER_URL:-http://127.0.0.1:8000}',
        'apiKey': '${MEMOS_API_KEY:-PLACEHOLDER}',
        'topK': 8,
        'searchMode': 'fast',
        'timeoutMs': 8000
    }
}
with open('$CONFIG', 'w') as f:
    json.dump(d, f, indent=2, ensure_ascii=False)
"
fi

log "installed. Set MEMOS_API_KEY in openclaw.json config.apiKey."
log "OpenClaw will hot-reload the config automatically."
