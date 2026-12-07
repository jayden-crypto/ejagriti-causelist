#!/usr/bin/env bash
# Build dist/lambda.zip for the python3.12 Lambda runtime.
# Dependencies are installed as Linux wheels (pydantic-core is compiled),
# so the zip works on Lambda even when built on a Mac.
#   ARCH=arm64 (default, cheaper Graviton) or ARCH=x86_64
set -euo pipefail
cd "$(dirname "$0")/.."

ARCH="${ARCH:-arm64}"
case "$ARCH" in
  arm64)  PLATFORM=aarch64-manylinux2014 ;;
  x86_64) PLATFORM=x86_64-manylinux2014 ;;
  *) echo "ARCH must be arm64 or x86_64" >&2; exit 1 ;;
esac

rm -rf build/pkg dist/lambda.zip
mkdir -p build/pkg dist

uv export --frozen --no-dev --no-hashes --no-emit-project --quiet -o build/requirements.txt
uv pip install --quiet --target build/pkg \
  --python-version 3.12 --python-platform "$PLATFORM" --only-binary=:all: \
  -r build/requirements.txt

cp -R src/ejagriti build/pkg/
cp lambda_function.py build/pkg/
find build/pkg -name '__pycache__' -type d -prune -exec rm -rf {} +

(cd build/pkg && zip -qr9 ../../dist/lambda.zip .)
echo "built dist/lambda.zip ($(du -h dist/lambda.zip | cut -f1)) for python3.12 / $ARCH"
