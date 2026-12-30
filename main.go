// Command sample serves a synthetic stream and an on-disk simulator over MCP.
package main

import (
	"flag"
	"os"
	"path/filepath"

	sdk "github.com/open-alex/alex-sdk"
)

// Discovery needs neither state nor a grant. Never default to the session cwd.
func validRoot(root, grant string) bool {
	if root == "" {
		return grant == ""
	}
	if !filepath.IsAbs(root) {
		return false
	}
	info, err := os.Stat(root)
	return err == nil && info.IsDir()
}

func main() {
	root := flag.String("data-root", "", "existing absolute directory for synthetic provider data")
	flag.Parse()
	grant := os.Getenv("LAB_GRANT")
	if flag.NArg() != 0 || !validRoot(*root, grant) {
		os.Exit(2)
	}
	p := sample{root: *root, grant: grant, fault: os.Getenv("LAB_FAULT")}
	if err := sdk.Serve(os.Stdin, os.Stdout, p); err != nil {
		os.Exit(1)
	}
}
