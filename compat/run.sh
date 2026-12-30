set -eu
cd "$(dirname "$0")"
. ../tools/test-env.sh
go version
go list -m github.com/modelcontextprotocol/go-sdk
go vet ./...
go test -count=1 -v ./...
