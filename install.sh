#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${BETTER_MINI_REPO:-https://github.com/fangshuituilaji/better-mini-swe-agent.git}"
REF="${BETTER_MINI_REF:-main}"
PKG_NAME="better-mini-swe-agent"

info() {
  printf '[better-mini-swe-agent] %s\n' "$*"
}

find_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  for candidate in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
    if [ -x "$candidate" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

if ! UV_BIN="$(find_uv)"; then
  info "uv not found; installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  if ! UV_BIN="$(find_uv)"; then
    printf 'Error: failed to locate uv after installation.\n' >&2
    exit 1
  fi
fi

info "Installing ${PKG_NAME} from ${REPO_URL} (${REF})..."
"$UV_BIN" tool install --force --upgrade --python ">=3.10" --from "git+${REPO_URL}@${REF}" "$PKG_NAME"
"$UV_BIN" tool update-shell >/dev/null 2>&1 || true

export PATH="$HOME/.local/bin:$PATH"
if command -v mini >/dev/null 2>&1; then
  info "Installed: $(MSWEA_SILENT_STARTUP=1 mini --version)"
else
  info "Installed ${PKG_NAME}. Ensure \$HOME/.local/bin is in your PATH."
fi

cat <<'EOF'

Quick start:
  mini                       # Launch Better Mini SWE Agent TUI
  mini-extra provider list   # View built-in presets & local gateways
  mini-extra provider add    # Configure a provider or custom endpoint
  /provider                  # Switch or add providers inside the TUI
EOF
