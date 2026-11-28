# Better Mini SWE Agent · External Manager Integration Schema

This document defines the stable contract for external agent managers (**Magpie**, **CC Switch**, etc.) to detect, install, configure, and disconnect `better-mini-swe-agent`.

## 1. Binary & Version Detection

| Item | Value |
| --- | --- |
| Package Name | `better-mini-swe-agent` |
| Primary CLI Binary | `mini` (aliases: `better-mini-swe-agent`, `mini-swe-agent`) |
| Extra Utilities Binary | `mini-extra` (alias: `mini-e`) |
| Version Probe | `mini --version` → `better-mini-swe-agent <semver>` |
| Path Probe | `mini-extra provider path` → absolute path to `settings.json` |

## 2. Remote Install Commands

- **macOS / Linux (`install.sh`)**:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/fangshuituilaji/better-mini-swe-agent/main/install.sh | bash
  ```
- **Windows PowerShell (`install.ps1`)**:
  ```powershell
  irm https://raw.githubusercontent.com/fangshuituilaji/better-mini-swe-agent/main/install.ps1 | iex
  ```
- **Cross-platform (`uv`)**:
  ```bash
  uv tool install git+https://github.com/fangshuituilaji/better-mini-swe-agent.git
  ```

## 3. Configuration File Location

| Platform | Default Path | Env Override |
| --- | --- | --- |
| macOS / Linux / WSL | `~/.better-mini-swe-agent/settings.json` | `BETTER_MINI_SETTINGS_PATH` / `MSWEA_SETTINGS_PATH` |
| Windows | `%USERPROFILE%\.better-mini-swe-agent\settings.json` | `BETTER_MINI_SETTINGS_PATH` / `MSWEA_SETTINGS_PATH` |

## 4. `settings.json` Schema (`schema_version = 1`)

```json
{
  "schema_version": 1,
  "active_provider": "magpie",
  "providers": {
    "magpie": {
      "name": "Magpie 本地网关",
      "protocol": "openai",
      "base_url": "http://127.0.0.1:3425/v1",
      "api_key": "magpie",
      "api_key_env": "MAGPIE_API_KEY",
      "model": "claude-sonnet-4-5",
      "models": ["claude-sonnet-4-5", "gpt-5.4"],
      "extra_headers": {}
    }
  }
}
```

### Supported `protocol` values
- `"openai"`: OpenAI & OpenAI-compatible gateways/relays (`base_url` should end with `/v1` when required by the upstream).
- `"anthropic"`: Anthropic Messages API.
- `"gemini"`: Google Gemini API.
- `"openrouter"`: OpenRouter API.
- `"litellm"`: Pass-through LiteLLM model string without prefix rewriting.

## 5. Surgical Write & Disconnect Rules

`better-mini-swe-agent` preserves unknown top-level and per-provider JSON keys on save (`ConfigDict(extra="allow")`). External managers MUST:
1. Read `settings.json` as a generic JSON object (or create `{ "schema_version": 1, "providers": {} }` if missing).
2. Preserve all existing user providers under `providers` and any unrelated keys.
3. On **Connect / Enable**: store the previous `active_provider` in a manager-owned key (e.g. `_magpie_prev_provider`), write `providers.<manager_id>`, and set `active_provider` to `<manager_id>`.
4. On **Disconnect / Disable**: restore `active_provider` from `_<manager>_prev_provider` (if still present or non-empty) and remove `providers.<manager_id>` and `_<manager>_prev_provider`.
