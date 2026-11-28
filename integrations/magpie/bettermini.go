package agent

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// BetterMiniAgent adapts better-mini-swe-agent (`mini`) for yetone/magpie.
// Copy this file into `internal/agent/bettermini.go` in your magpie fork/PR
// and register `&BetterMiniAgent{}` in `internal/agent/agents.go`.
type BetterMiniAgent struct{}

func (a *BetterMiniAgent) ID() string          { return "better-mini-swe-agent" }
func (a *BetterMiniAgent) DisplayName() string { return "Better Mini SWE Agent" }
func (a *BetterMiniAgent) Binaries() []string  { return []string{"mini", "better-mini-swe-agent"} }

func (a *BetterMiniAgent) InstallCommands() map[string]string {
	return map[string]string{
		"unix":    "curl -fsSL https://raw.githubusercontent.com/fangshuituilaji/better-mini-swe-agent/main/install.sh | bash",
		"windows": "irm https://raw.githubusercontent.com/fangshuituilaji/better-mini-swe-agent/main/install.ps1 | iex",
		"uv":      "uv tool install git+https://github.com/fangshuituilaji/better-mini-swe-agent.git",
	}
}

func (a *BetterMiniAgent) ConfigPath() (string, error) {
	if override := os.Getenv("BETTER_MINI_SETTINGS_PATH"); override != "" {
		return override, nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".better-mini-swe-agent", "settings.json"), nil
}

// Detect checks whether `mini` is installed and reports better-mini-swe-agent.
func (a *BetterMiniAgent) Detect() (bool, string) {
	for _, bin := range a.Binaries() {
		path, err := exec.LookPath(bin)
		if err != nil {
			continue
		}
		out, err := exec.Command(path, "--version").CombinedOutput()
		ver := strings.TrimSpace(string(out))
		if err == nil && strings.Contains(ver, "better-mini-swe-agent") {
			return true, ver
		}
	}
	return false, ""
}

// Connect surgically routes better-mini-swe-agent through Magpie's local gateway.
func (a *BetterMiniAgent) Connect(gatewayBaseURL, apiKey, defaultModel string) error {
	cfgPath, err := a.ConfigPath()
	if err != nil {
		return err
	}
	doc, err := readSettingsJSON(cfgPath)
	if err != nil {
		return err
	}

	if prev, ok := doc["active_provider"].(string); ok && prev != "" && prev != "magpie" {
		doc["_magpie_prev_provider"] = prev
	}
	providers, _ := doc["providers"].(map[string]any)
	if providers == nil {
		providers = map[string]any{}
	}
	if defaultModel == "" {
		defaultModel = "auto"
	}
	providers["magpie"] = map[string]any{
		"name":          "Magpie 本地网关",
		"protocol":      "openai",
		"base_url":      strings.TrimRight(gatewayBaseURL, "/") + "/v1",
		"api_key":       apiKey,
		"api_key_env":   "MAGPIE_API_KEY",
		"model":         defaultModel,
		"models":        []string{defaultModel},
		"extra_headers": map[string]any{},
	}
	doc["schema_version"] = 1
	doc["providers"] = providers
	doc["active_provider"] = "magpie"
	return writeSettingsJSON(cfgPath, doc)
}

// Disconnect restores the previous active_provider and removes the magpie entry.
func (a *BetterMiniAgent) Disconnect() error {
	cfgPath, err := a.ConfigPath()
	if err != nil {
		return err
	}
	if _, err := os.Stat(cfgPath); os.IsNotExist(err) {
		return nil
	}
	doc, err := readSettingsJSON(cfgPath)
	if err != nil {
		return err
	}
	if providers, ok := doc["providers"].(map[string]any); ok {
		delete(providers, "magpie")
	}
	if prev, ok := doc["_magpie_prev_provider"].(string); ok {
		doc["active_provider"] = prev
	} else if cur, _ := doc["active_provider"].(string); cur == "magpie" {
		doc["active_provider"] = ""
	}
	delete(doc, "_magpie_prev_provider")
	return writeSettingsJSON(cfgPath, doc)
}

func readSettingsJSON(path string) (map[string]any, error) {
	data, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		return map[string]any{"schema_version": 1, "providers": map[string]any{}}, nil
	}
	if err != nil {
		return nil, err
	}
	var doc map[string]any
	if err := json.Unmarshal(data, &doc); err != nil {
		return nil, err
	}
	if doc == nil {
		doc = map[string]any{}
	}
	return doc, nil
}

func writeSettingsJSON(path string, doc map[string]any) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	data, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, append(data, '\n'), 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}
