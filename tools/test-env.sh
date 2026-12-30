# Sourced by the three runners. Keep downloaded modules across isolated runs.
export GOTELEMETRY=off GOTOOLCHAIN=local GOENV=off GOWORK=off
export CGO_ENABLED=0 GOFLAGS="-mod=readonly -buildvcs=false"
unset GOEXPERIMENT
GOMODCACHE=$(go env GOMODCACHE)
export GOMODCACHE

scratch=${TMPDIR:-$(python3 -I -B -c 'import tempfile; print(tempfile.gettempdir())')}
base=$(mktemp -d "$scratch/alex-ext.XXXXXXXX")
base=$(cd "$base" && pwd -P)
trap 'rm -rf "$base"' EXIT
export HOME="$base" TMPDIR="$base" GOTMPDIR="$base" GOPATH="$base/gopath" GOCACHE="$base/cache"
