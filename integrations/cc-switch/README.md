# CC Switch (`farion1231/cc-switch`) Native Integration

This directory provides the declarative app manifest and configuration mapping for adding **Better Mini SWE Agent** (`mini`) as a native app in `farion1231/cc-switch`.

## Files
- [`adapter.json`](./adapter.json): Defines binary detection (`mini --version`), cross-platform `settings.json` paths (macOS / Linux / Windows), install commands, and the JSON patch template for both Direct and Routing modes.

## Steps to Submit Upstream PR to `farion1231/cc-switch`
1. Fork `https://github.com/farion1231/cc-switch`.
2. Add `better-mini-swe-agent` to the Rust `AppType` enum and provider writer (mirroring OpenCode's JSON coexist-mode writer, targeting `~/.better-mini-swe-agent/settings.json` as specified in [`adapter.json`](./adapter.json) and [`SCHEMA.md`](../SCHEMA.md)).
3. Add the app entry to the frontend sidebar & icon registry.
4. Verify switching providers updates `active_provider` and `providers.<id>` without removing user-defined providers, then open a PR.
