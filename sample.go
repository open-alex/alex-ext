package main

import (
	"encoding/json"
	"errors"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"

	sdk "github.com/open-alex/alex-sdk"
)

// The test host starts a fresh process with one grant. This is an
// example of cooperative checks, not a sandbox for third-party code.
type sample struct {
	root, grant, fault string
}

var denied = errors.New("missing grant")

func (sample) Manifest() sdk.Manifest {
	return sdk.Manifest{Protocol: sdk.Version, Name: "sample", Version: "1.0.0", Source: "sample",
		Capabilities: []string{"events.read", "message.send", "request.apply", "receipt.read"}}
}

func (p sample) Next(cursor string) (sdk.Page, error) {
	page := sdk.Page{Protocol: sdk.Version, Next: cursor}
	if p.grant != "events.read" {
		return page, denied
	}
	raw, err := os.ReadFile(filepath.Join(p.root, "stream.json"))
	var events []sdk.Event
	if err != nil || json.Unmarshal(raw, &events) != nil || events == nil {
		return page, errors.New("invalid stream")
	}
	i := 0
	if cursor != "" {
		i, err = strconv.Atoi(cursor)
		if err != nil || i <= 0 || i > len(events) || strconv.Itoa(i) != cursor {
			return page, errors.New("invalid cursor")
		}
	}
	if i < len(events) {
		page.Event = &events[i]
		page.Next = strconv.Itoa(i + 1)
	}
	return page, nil
}

// Lowercase keys prevent aliases on case-insensitive filesystems.
var validKey = regexp.MustCompile(`^[a-z0-9_-]{1,64}\.(send|mention|apply)$`)

func valid(a sdk.Action) bool {
	if a.Protocol != sdk.Version || !validKey.MatchString(a.Key) {
		return false
	}
	id, step, _ := strings.Cut(a.Key, ".")
	if id != a.Correlation {
		return false
	}
	in := a.Input
	switch step {
	case "send":
		return a.Capability == "message.send" && len(in) == 2 && in["target"] == "room-one" && in["text"] == id
	case "mention":
		return a.Capability == "message.send" && len(in) == 3 && in["target"] == "room-one" && in["mention"] == "person-one" &&
			(in["text"] == "missing_evidence" || in["text"] == "condition_failed")
	case "apply":
		return a.Capability == "request.apply" && len(in) == 1 && in["request"] == id
	}
	return false
}

func receipt(key, status, reason string) sdk.Receipt {
	return sdk.Receipt{Protocol: sdk.Version, Key: key, Status: status, Output: map[string]string{}, Reason: reason}
}

func success(a sdk.Action) sdk.Receipt {
	r := receipt(a.Key, "succeeded", "")
	r.Output = maps.Clone(a.Input)
	r.Output["receipt"] = a.Key
	return r
}

func (p sample) Apply(a sdk.Action) (sdk.Receipt, error) {
	if p.grant != a.Capability || (p.grant != "message.send" && p.grant != "request.apply") {
		return sdk.Receipt{}, denied
	}
	if !validKey.MatchString(a.Key) {
		return sdk.Receipt{}, errors.New("invalid key")
	}
	old, err := p.read(a.Key)
	switch {
	case err == nil:
		if !valid(a) || !maps.Equal(old.Input, a.Input) {
			return receipt(a.Key, "failed", "key_conflict"), nil
		}
		return success(old), nil
	case !errors.Is(err, os.ErrNotExist):
		return receipt(a.Key, "unknown", "unavailable"), nil
	case !valid(a):
		return receipt(a.Key, "failed", "invalid_input"), nil
	case p.fault == "reject" && a.Capability == "request.apply":
		return receipt(a.Key, "failed", "rejected"), nil
	}
	err = p.commit(a)
	if errors.Is(err, os.ErrExist) {
		// Another writer won. Recover from the immutable record, never replace it.
		stored, readErr := p.read(a.Key)
		if readErr != nil {
			return receipt(a.Key, "unknown", "unavailable"), nil
		}
		if !maps.Equal(stored.Input, a.Input) {
			return receipt(a.Key, "failed", "key_conflict"), nil
		}
		return success(stored), nil
	}
	if err != nil {
		return receipt(a.Key, "unknown", "unavailable"), nil
	}
	if (p.fault == "lose_apply" && strings.HasSuffix(a.Key, ".apply")) ||
		(p.fault == "lose_send" && strings.HasSuffix(a.Key, ".send")) {
		os.Exit(73) // Fault injection: the effect exists, the response does not.
	}
	return success(a), nil
}

func (p sample) Lookup(key string) (sdk.Receipt, error) {
	if p.grant != "receipt.read" {
		return sdk.Receipt{}, denied
	}
	if !validKey.MatchString(key) {
		return sdk.Receipt{}, errors.New("invalid key")
	}
	apply := strings.HasSuffix(key, ".apply")
	if p.fault == "blind" && apply {
		return receipt(key, "unknown", "unavailable"), nil
	}
	a, err := p.read(key)
	if errors.Is(err, os.ErrNotExist) {
		return receipt(key, "unknown", "not_found"), nil
	}
	if err != nil {
		return receipt(key, "unknown", "unavailable"), nil
	}
	r := success(a)
	if p.fault == "mismatch" && apply {
		r.Output["request"] = "wrong"
	}
	return r, nil
}

func (p sample) read(key string) (sdk.Action, error) {
	raw, err := os.ReadFile(filepath.Join(p.root, "ledger", key+".json"))
	var a sdk.Action
	if err != nil {
		return a, err
	}
	if json.Unmarshal(raw, &a) != nil || a.Key != key || !valid(a) {
		return sdk.Action{}, errors.New("invalid ledger entry")
	}
	return a, nil
}

// Publishing the completed file by hard link is atomic and cannot replace
// an existing effect. The lab uses a trusted local filesystem supporting links.
func (p sample) commit(a sdk.Action) error {
	dir := filepath.Join(p.root, "ledger")
	if err := os.MkdirAll(dir, 0700); err != nil {
		return err
	}
	f, err := os.CreateTemp(dir, ".pending-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	err = json.NewEncoder(f).Encode(a)
	if err == nil {
		err = f.Sync()
	}
	closeErr := f.Close()
	if err != nil {
		return err
	}
	if closeErr != nil {
		return closeErr
	}
	return os.Link(f.Name(), filepath.Join(dir, a.Key+".json"))
}
