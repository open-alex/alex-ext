set -eu
cd "$(dirname "$0")"
. ./tools/test-env.sh
go version
python3 -V
go vet ./...
go test -count=1 -v ./...
go build -trimpath -o "$base/sample" .
python3 -I -B driver/check.py "$base/sample"
