#!/usr/bin/env bash
# install.sh — copy the provider into a Hermes plugin directory.
#
# Deliberately does nothing else. It does not install dependencies (there are
# none), does not start or contact a server, and does not modify a running
# Hermes process — the host's plugin manager picks the directory up on its next
# start. Verifying the connection is a separate, explicit step (see below).
#
# Usage:
#   HERMES_HOME=~/.hermes ./install.sh
#
# Then configure the agent's credentials, e.g. in the host's environment:
#   MEMOS_SERVER_URL=https://memos.internal
#   MEMOS_API_KEY=krlk_<64 hex>        # this agent's own key, not a shared one
#
# And confirm the server resolved the grant you expect before debugging recall:
#   curl -sH "Authorization: Bearer $MEMOS_API_KEY" "$MEMOS_SERVER_URL/agent/whoami"

set -euo pipefail

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
DEST="$HERMES_HOME/plugins/memory/memos_server"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log() { printf "\033[1;36m[install:memos-server]\033[0m %s\n" "$*"; }
die() { printf "\033[1;31m[install:memos-server]\033[0m %s\n" "$*" >&2; exit 1; }

[[ -d "$HERMES_HOME" ]] || die "HERMES_HOME does not exist: $HERMES_HOME"

log "installing into $DEST"
mkdir -p "$DEST"
cp -R "$SRC/memos_server_provider" "$DEST/"
cp "$SRC/plugin.yaml" "$DEST/plugin.yaml"

# Drop stale bytecode from a previous version; a mismatched __pycache__ is a
# confusing way to run old code.
find "$DEST" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true

log "installed. Set MEMOS_SERVER_URL and MEMOS_API_KEY, then restart Hermes."
log "The provider stays inactive until both are set (is_available() -> False)."
