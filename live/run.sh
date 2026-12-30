set -eu
cd "$(dirname "$0")/.."
. ./tools/test-env.sh
go build -trimpath -o "$base/sample" .
python3 -I -B live/check.py "$base/sample"
