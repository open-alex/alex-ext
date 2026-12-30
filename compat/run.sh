set -eu
cd "$(dirname "$0")"
export GOPROXY=off GOTOOLCHAIN=local GOWORK=off GOSUMDB=off GOTELEMETRY=off GOENV=off
export CGO_ENABLED=0 GOFLAGS="-mod=readonly -buildvcs=false"
unset GOEXPERIMENT
# Retain only the location of the pre-populated module cache across HOME changes.
GOMODCACHE=$(go env GOMODCACHE)
export GOMODCACHE
base=$(mktemp -d "${TMPDIR:-$(python3 -I -B -c 'import tempfile; print(tempfile.gettempdir())')}/mcp-compat.XXXXXXXX")
base=$(cd "$base" && pwd -P)
export HOME="$base" TMPDIR="$base" GOTMPDIR="$base" GOPATH="$base/gopath" GOCACHE="$base/cache"
(cd .. && python3 -I -B tools/sdk.py check)
go version
go list -m github.com/modelcontextprotocol/go-sdk
go vet ./...
go test -count=1 -v ./...
