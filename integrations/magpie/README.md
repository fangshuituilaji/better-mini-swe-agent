# Magpie (`yetone/magpie`) Native Integration

This directory contains the Go adapter for registering **Better Mini SWE Agent** (`mini`) as a first-class native agent in `yetone/magpie`.

## Files
- [`bettermini.go`](./bettermini.go): Implements binary detection (`mini --version`), remote install commands (`install.sh` / `install.ps1` / `uv`), surgical `Connect`, and clean `Disconnect` against `~/.better-mini-swe-agent/settings.json`.

## Steps to Submit Upstream PR to `yetone/magpie`
1. Fork `https://github.com/yetone/magpie` and clone it locally.
2. Copy `bettermini.go` into `internal/agent/bettermini.go` (aligning receiver methods with the exact `Agent` interface signature in `internal/agent/agent.go`).
3. Register `&BetterMiniAgent{}` in `internal/agent/agents.go` and add its install card metadata to the "Install Other Agents" catalog.
4. Run `go test ./internal/agent/...` and open a PR referencing [`integrations/SCHEMA.md`](../SCHEMA.md).

## Built-in Read-Only Auto-Discovery (v2.4.6+)

`mini` also automatically discovers an existing local Magpie installation in read-only mode (via `$MAGPIE_CONFIG_DIR`, `~/.config/magpie`, `~/Library/Application Support/magpie`, or `%APPDATA%\magpie` on Windows):

- **Gateway mode (`magpie`)**: Reads `gateway.json` for the live address and probes `/v1/models` for real-time model IDs and context windows (falling back to `providers.json` + `plugin-providers.json` when offline).
- **Direct mode (`magpie:<id>`)**: Exposes upstream providers from `providers.json` directly without duplicating plaintext API keys into `~/.better-mini-swe-agent/settings.json`.
- Inspect detected config and models anytime with `mini-extra provider magpie` or `/models` in the TUI.
