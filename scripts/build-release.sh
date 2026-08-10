#!/usr/bin/env bash
# build-release.sh — assemble a distribution tarball for MemOS OSS.
#
# Produces: dist/memos-oss-<version>.tar.gz containing:
#   - plugins/hermes/
#   - plugins/openclaw/
#   - server/overlay/
#   - docs/DEPLOYMENT.md
#   - README.md, LICENSE, CHANGELOG.md
#
# Usage: bash build-release.sh [version]

set -euo pipefail

VERSION="${1:-0.1.0}"
DIST_DIR="dist"
PKG_NAME="memos-oss-${VERSION}"
STAGE="$(mktemp -d)"

log() { printf "\033[1;36m[build]\033[0m %s\n" "$*"; }
die() { printf "\033[1;31m[build]\033[0m %s\n" "$*" >&2; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/.."

log "building $PKG_NAME"

# Stage files
mkdir -p "$STAGE/$PKG_NAME"
cp -R plugins/ "$STAGE/$PKG_NAME/"
cp -R server/ "$STAGE/$PKG_NAME/"
cp -R docs/ "$STAGE/$PKG_NAME/"
cp README.md LICENSE CHANGELOG.md "$STAGE/$PKG_NAME/" 2>/dev/null || true

# Write version file
echo "$VERSION" > "$STAGE/$PKG_NAME/VERSION"

# Create tarball
mkdir -p "$DIST_DIR"
tar -czf "$DIST_DIR/${PKG_NAME}.tar.gz" -C "$STAGE" "$PKG_NAME"

# Cleanup
rm -rf "$STAGE"

log "built: $DIST_DIR/${PKG_NAME}.tar.gz"
log "size: $(du -h "$DIST_DIR/${PKG_NAME}.tar.gz" | cut -f1)"
log ""
log "install with:"
log "  tar xzf ${PKG_NAME}.tar.gz"
log "  cd ${PKG_NAME}"
log "  cat docs/DEPLOYMENT.md"
