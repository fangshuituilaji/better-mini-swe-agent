# Magpie (`yetone/magpie`) Native Integration

This directory contains the Go adapter for registering **Better Mini SWE Agent** (`mini`) as a first-class native agent in `yetone/magpie`.

## Files
- [`bettermini.go`](./bettermini.go): Implements binary detection (`mini --version`), remote install commands (`install.sh` / `install.ps1` / `uv`), surgical `Connect`, and clean `Disconnect` against `~/.better-mini-swe-agent/settings.json`.

## Steps to Submit Upstream PR to `yetone/magpie`
1. Fork `https://github.com/yetone/magpie` and clone it locally.
2. Copy `bettermini.go` into `internal/agent/bettermini.go` (aligning receiver methods with the exact `Agent` interface signature in `internal/agent/agent.go`).
3. Register `&BetterMiniAgent{}` in `internal/agent/agents.go` and add its install card metadata to the "Install Other Agents" catalog.
4. Run `go test ./internal/agent/...` and open a PR referencing [`integrations/SCHEMA.md`](../SCHEMA.md).
