#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ]; then
    echo 'Use a native Apple Silicon Mac terminal.' >&2
    exit 1
fi
if [ -x "$root/.venv/bin/python" ]; then
    python=$root/.venv/bin/python
elif command -v python3.12 >/dev/null 2>&1; then
    python=$(command -v python3.12)
else
    uv=$(command -v uv || true)
    if [ -z "$uv" ]; then
        bin=$HOME/Library/Application\ Support/wow-audio-fishing/uv
        uv=$bin/uv
        if [ ! -x "$uv" ]; then
            tmp=$(mktemp -d "${TMPDIR:-/tmp}/wow-fishing-uv.XXXXXX")
            trap 'rm -rf -- "$tmp"' EXIT
            curl -fsSL 'https://github.com/astral-sh/uv/releases/latest/download/uv-aarch64-apple-darwin.tar.gz' -o "$tmp/uv.tar.gz"
            tar -xzf "$tmp/uv.tar.gz" -C "$tmp" uv-aarch64-apple-darwin/uv
            mkdir -p -- "$bin"
            install -m 755 "$tmp/uv-aarch64-apple-darwin/uv" "$uv"
        fi
    fi
    "$uv" python install cpython-3.12-macos-aarch64-none
    python=$("$uv" python find --managed-python cpython-3.12-macos-aarch64-none)
fi
"$python" -B "$root/scripts/install.py" "$@"
