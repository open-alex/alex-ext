set -eu
cd "$(dirname "$0")"
scratch=${TMPDIR:-$(python3 -I -B -c 'import tempfile; print(tempfile.gettempdir())')}
work=$(mktemp -d "$scratch/wake.XXXXXXXX")
work=$(cd "$work" && pwd -P)
export HOME="$work" TMPDIR="$work" GOTMPDIR="$work" GOPATH="$work/gopath" GOCACHE="$work/cache"
export GOTELEMETRY=off GOTOOLCHAIN=local GOENV=off GOWORK=off GOPROXY=off GOSUMDB=off
export CGO_ENABLED=0 GOFLAGS="-mod=readonly -buildvcs=false"
unset GOEXPERIMENT GOMODCACHE
(cd .. && python3 -I -B tools/sdk.py check >&2 && go build -trimpath -o "$work/sample" .)
python3 -I -B check.py "$work/sample"
