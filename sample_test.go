package main

import (
	"os"
	"path/filepath"
	"reflect"
	"sync"
	"testing"

	sdk "github.com/open-alex/alex-sdk"
)

func request() sdk.Action {
	return sdk.Action{Protocol: sdk.Version, Key: "r1.apply", Correlation: "r1", Capability: "request.apply", Input: map[string]string{"request": "r1"}}
}

func TestGrantAndTarget(t *testing.T) {
	p := sample{root: t.TempDir(), grant: "message.send"}
	if _, err := p.Apply(request()); err != denied {
		t.Fatal("send grant applied request")
	}
	if _, err := p.Next(""); err != denied {
		t.Fatal("send grant read events")
	}
	if _, err := p.Lookup("r1.apply"); err != denied {
		t.Fatal("send grant read ledger")
	}
	a := sdk.Action{Protocol: sdk.Version, Key: "r1.send", Correlation: "r1", Capability: "message.send", Input: map[string]string{"target": "other-room", "text": "r1"}}
	if r, err := p.Apply(a); err != nil || r.Status != "failed" {
		t.Fatal(r, err)
	}
	a.Key = "../r1.send"
	if _, err := p.Apply(a); err == nil {
		t.Fatal("unsafe key")
	}
	p.grant = "request.apply"
	a.Key = "r1.send"
	a.Input["target"] = "room-one"
	if _, err := p.Apply(a); err != denied {
		t.Fatal("apply grant sent message")
	}
	if _, err := os.Stat(filepath.Join(p.root, "ledger")); !os.IsNotExist(err) {
		t.Fatal("unexpected write")
	}
}

func TestConcurrentReplayAndConflict(t *testing.T) {
	p := sample{root: t.TempDir(), grant: "message.send"}
	a := sdk.Action{Protocol: sdk.Version, Key: "r1.mention", Correlation: "r1", Capability: "message.send", Input: map[string]string{"target": "room-one", "mention": "person-one", "text": "missing_evidence"}}
	want := success(a)
	var wg sync.WaitGroup
	for range 12 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if r, err := p.Apply(a); err != nil || !reflect.DeepEqual(r, want) {
				t.Error(r, err)
			}
		}()
	}
	wg.Wait()
	a.Input["text"] = "condition_failed"
	if r, err := p.Apply(a); err != nil || r.Status != "failed" || r.Reason != "key_conflict" {
		t.Fatal(r, err)
	}
	p.grant = "receipt.read"
	if r, err := p.Lookup(a.Key); err != nil || !reflect.DeepEqual(r, want) {
		t.Fatal(r, err)
	}
	records, err := os.ReadDir(filepath.Join(p.root, "ledger"))
	if err != nil || len(records) != 1 || records[0].Name() != "r1.mention.json" {
		t.Fatal(records, err)
	}
}

func TestUnknownAndRejected(t *testing.T) {
	p := sample{root: t.TempDir(), grant: "request.apply", fault: "reject"}
	a := request()
	if r, err := p.Apply(a); err != nil || r.Status != "failed" || r.Reason != "rejected" {
		t.Fatal(r, err)
	}
	p.grant = "receipt.read"
	if r, err := p.Lookup(a.Key); err != nil || r.Status != "unknown" || r.Reason != "not_found" {
		t.Fatal(r, err)
	}
	dir := filepath.Join(p.root, "ledger")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "r1.apply.json")
	if err := os.WriteFile(path, []byte("{"), 0600); err != nil {
		t.Fatal(err)
	}
	p.grant, p.fault = "request.apply", ""
	if r, err := p.Apply(a); err != nil || r.Status != "unknown" {
		t.Fatal(r, err)
	}
	if raw, err := os.ReadFile(path); err != nil || string(raw) != "{" {
		t.Fatal("replaced corrupt record")
	}
}

func TestCursor(t *testing.T) {
	p := sample{root: t.TempDir(), grant: "events.read"}
	if err := os.WriteFile(filepath.Join(p.root, "stream.json"), []byte(`[{"id":"first"},{"id":"next"}]`), 0600); err != nil {
		t.Fatal(err)
	}
	page, err := p.Next("")
	if err != nil || page.Event == nil || page.Event.ID != "first" || page.Next != "1" {
		t.Fatal(page, err)
	}
	for range 2 {
		again, err := p.Next(page.Next)
		if err != nil || again.Event == nil || again.Event.ID != "next" || again.Next != "2" {
			t.Fatal(again, err)
		}
	}
	if end, err := p.Next("2"); err != nil || end.Event != nil || end.Next != "2" {
		t.Fatal(end, err)
	}
	for _, bad := range []string{"-1", "3", "01", "0", "bad"} {
		if _, err := p.Next(bad); err == nil {
			t.Fatalf("cursor accepted: %q", bad)
		}
	}
}

func TestProviderRoot(t *testing.T) {
	root, other := t.TempDir(), t.TempDir()
	file := filepath.Join(root, "stream.json")
	if err := os.WriteFile(file, []byte("[]"), 0600); err != nil {
		t.Fatal(err)
	}
	if !validRoot("", "") || !validRoot(root, "request.apply") {
		t.Fatal("discovery or configured provider rejected")
	}
	for _, path := range []string{"", ".", "provider", file, filepath.Join(root, "missing")} {
		if validRoot(path, "request.apply") {
			t.Fatal("invalid data root accepted", path)
		}
	}
	p := sample{root: root, grant: "request.apply"}
	a := request()
	a.Input["data-root"] = other
	if r, err := p.Apply(a); err != nil || r.Status != "failed" || r.Reason != "invalid_input" {
		t.Fatal(r, err)
	}
	for _, dir := range []string{root, other} {
		if _, err := os.Stat(filepath.Join(dir, "ledger")); !os.IsNotExist(err) {
			t.Fatal("unexpected write", err)
		}
	}
}
