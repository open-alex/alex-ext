package compat

import (
	"context"
	"encoding/json"
	"errors"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/jsonrpc"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

type object = map[string]any

type fixture struct {
	binary, root string
}

// One real process per call, with one grant and no inherited provider settings.
// Only the synthetic stream and ledger persist between calls.
func (f fixture) call(t *testing.T, grant, fault, name string, args object) (*mcp.CallToolResult, error) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 12*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, f.binary)
	cmd.Dir = t.TempDir()
	cmd.Env = []string{"HOME=" + cmd.Dir, "TMPDIR=" + cmd.Dir}
	if grant != "" {
		cmd.Args = append(cmd.Args, "--data-root", f.root)
		cmd.Env = append(cmd.Env, "LAB_GRANT="+grant)
	}
	if fault != "" {
		cmd.Env = append(cmd.Env, "LAB_FAULT="+fault)
	}
	client := mcp.NewClient(&mcp.Implementation{Name: "Alex", Version: "1"}, nil)
	session, err := client.Connect(ctx, &mcp.CommandTransport{Command: cmd}, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer func() {
		if err := session.Close(); err != nil {
			t.Error(err)
		}
	}()
	init := session.InitializeResult()
	if init == nil || init.ProtocolVersion != "2025-06-18" || init.ServerInfo == nil ||
		init.ServerInfo.Name != "sample" || init.ServerInfo.Version != "1.0.0" ||
		init.Capabilities == nil || init.Capabilities.Tools == nil {
		t.Fatalf("initialize: %+v", init)
	}
	if name == "manifest" {
		var names []string
		for tool, err := range session.Tools(ctx, nil) {
			if err != nil {
				t.Fatal(err)
			}
			names = append(names, tool.Name)
		}
		slices.Sort(names)
		if !slices.Equal(names, []string{"action_apply", "action_lookup", "events_next", "manifest"}) {
			t.Fatalf("tools: %v", names)
		}
		t.Logf("MCP %s, tools %v", init.ProtocolVersion, names)
	}
	return session.CallTool(ctx, &mcp.CallToolParams{Name: name, Arguments: args})
}

func text(t *testing.T, result *mcp.CallToolResult, err error, wantError bool) string {
	t.Helper()
	if err != nil || result == nil || result.IsError != wantError || len(result.Content) != 1 {
		t.Fatalf("tool result: %+v, err: %v", result, err)
	}
	block, ok := result.Content[0].(*mcp.TextContent)
	if !ok {
		t.Fatalf("expected text, got %T", result.Content[0])
	}
	return block.Text
}

// Compare complete objects, including empty reasons, null events and extra fields.
func checkJSON(t *testing.T, raw string, want object) {
	t.Helper()
	var got object
	if err := json.Unmarshal([]byte(raw), &got); err != nil || !reflect.DeepEqual(got, want) {
		t.Fatalf("got %s, want %v, err: %v", raw, want, err)
	}
}

func TestDefaultClient(t *testing.T) {
	f := fixture{filepath.Join(t.TempDir(), "sample"), t.TempDir()}
	build := exec.CommandContext(t.Context(), "go", "build", "-trimpath", "-buildvcs=false", "-mod=readonly", "-o", f.binary, ".")
	build.Dir = ".."
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build sample: %v\n%s", err, out)
	}
	event := object{"source": "sample", "id": "e1", "time": "2026-01-01T00:00:00Z",
		"conversation": "dm-one", "correlation": "r1", "kind": "request", "origin": "live",
		"data": object{"text": "please review r1"}}
	stream, err := json.Marshal([]object{event})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(f.root, "stream.json"), stream, 0600); err != nil {
		t.Fatal(err)
	}

	check := func(grant, fault, name string, args, want object) {
		t.Helper()
		result, err := f.call(t, grant, fault, name, args)
		raw := text(t, result, err, false)
		checkJSON(t, raw, want)
		t.Logf("%s grant=%q fault=%q: %s", name, grant, fault, raw)
	}
	check("", "", "manifest", object{}, object{"protocol": "0.1", "name": "sample", "version": "1.0.0",
		"source": "sample", "capabilities": []any{"events.read", "message.send", "request.apply", "receipt.read"}})
	page := object{"protocol": "0.1", "cursor": ""}
	check("events.read", "", "events_next", page, object{"protocol": "0.1", "next": "1", "event": event})
	check("events.read", "", "events_next", object{"protocol": "0.1", "cursor": "1"},
		object{"protocol": "0.1", "next": "1", "event": nil})

	action := object{"protocol": "0.1", "key": "r1.apply", "capability": "request.apply",
		"correlation": "r1", "input": object{"request": "r1"}}
	query := object{"protocol": "0.1", "key": "r1.apply"}
	for _, tc := range []struct {
		grant, name string
		args        object
	}{
		{"events.read", "events_next", page},
		{"request.apply", "action_apply", action},
		{"receipt.read", "action_lookup", query},
	} {
		bad := maps.Clone(tc.args)
		bad["protocol"] = "0.2"
		_, err := f.call(t, tc.grant, "", tc.name, bad)
		var rpcErr *jsonrpc.Error
		if !errors.As(err, &rpcErr) || rpcErr.Code != jsonrpc.CodeInvalidParams {
			t.Fatalf("%s accepted bad contract or wrong error: %v", tc.name, err)
		}
		t.Logf("%s protocol=0.2: %d", tc.name, rpcErr.Code)
	}

	for _, grant := range []string{"", "events.read", "message.send", "receipt.read"} {
		result, err := f.call(t, grant, "", "action_apply", action)
		if msg := text(t, result, err, true); msg != "provider error" {
			t.Fatalf("unexpected denial: %q", msg)
		}
		t.Logf("action_apply grant=%q: isError=true, provider error", grant)
	}
	check("request.apply", "reject", "action_apply", action, object{"protocol": "0.1", "key": "r1.apply",
		"status": "failed", "output": object{}, "reason": "rejected"})
	check("receipt.read", "", "action_lookup", query, object{"protocol": "0.1", "key": "r1.apply",
		"status": "unknown", "output": object{}, "reason": "not_found"})
	ledger := filepath.Join(f.root, "ledger")
	if _, err := os.Stat(ledger); !os.IsNotExist(err) {
		t.Fatalf("expected no ledger before authorized write, stat: %v", err)
	}

	success := object{"protocol": "0.1", "key": "r1.apply", "status": "succeeded",
		"output": object{"receipt": "r1.apply", "request": "r1"}, "reason": ""}
	record := filepath.Join(ledger, "r1.apply.json")
	var original os.FileInfo
	for range 2 {
		check("request.apply", "", "action_apply", action, success)
		check("receipt.read", "", "action_lookup", query, success)
		entries, err := os.ReadDir(ledger)
		if err != nil || len(entries) != 1 || entries[0].Name() != "r1.apply.json" {
			t.Fatalf("ledger: %v, %v", entries, err)
		}
		info, err := os.Stat(record)
		if err != nil {
			t.Fatal(err)
		}
		if original != nil && (!os.SameFile(original, info) || !original.ModTime().Equal(info.ModTime())) {
			t.Fatal("replay replaced or rewrote the original effect")
		}
		original = info
		raw, err := os.ReadFile(record)
		if err != nil {
			t.Fatal(err)
		}
		checkJSON(t, string(raw), action)
	}
	t.Log("replay: one unchanged ledger record")
	other := fixture{binary: f.binary, root: t.TempDir()}
	result, err := other.call(t, "receipt.read", "", "action_lookup", query)
	checkJSON(t, text(t, result, err, false), object{"protocol": "0.1", "key": "r1.apply",
		"status": "unknown", "output": object{}, "reason": "not_found"})
	t.Log("separate root: same key not found")
}
