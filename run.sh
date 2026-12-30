# Offline on Unix. Build state stays outside the source tree.
set -eu
cd "$(dirname "$0")"
scratch=${TMPDIR:-$(python3 -I -B -c 'import tempfile; print(tempfile.gettempdir())')}
base=$(mktemp -d "$scratch/contract-lab.XXXXXXXX")
base=$(cd "$base" && pwd -P)
export HOME="$base" TMPDIR="$base" GOPATH="$base/gopath" GOCACHE="$base/cache"
export GOTELEMETRY=off GOTOOLCHAIN=local GOENV=off GOWORK=off GOPROXY=off GOSUMDB=off
export CGO_ENABLED=0 GOFLAGS="-mod=readonly -buildvcs=false"
unset GOEXPERIMENT GOMODCACHE
python3 -I -B tools/sdk.py check
go version
python3 -V
go vet ./...
go test -count=1 -v ./...
go build -trimpath -o "$base/sample" .
python3 -I -B driver/check.py "$base/sample"
