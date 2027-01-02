#!/bin/bash
# SPDX-License-Identifier: MIT
# Run the actual wrapper under system Bash, from outside a checkout whose path has spaces.
set -euo pipefail
dev_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
work="$(mktemp -d "${TMPDIR:-/tmp}/readiness.XXXXXXXX")"
trap 'rm -rf -- "$work"' EXIT
root="$work/sample repository"
mkdir -p "$root/dev/bin" "$root/dev/ai_readiness"
cp "$dev_dir/bin/ai-readiness" "$root/dev/bin/"
cp "$dev_dir/ai_readiness/"{file_length,forbidden_name}.py "$root/dev/ai_readiness/"
printf '%s\n' 'print("gate ran")' > "$root/dev/ai_readiness/gate.py"
awk 'BEGIN { for (i=0; i<1000; ++i) print "x = 1" }' > "$root/long.py"
git -C "$root" init --quiet
git -C "$root" add -- long.py
status=0
(cd "$work" && /bin/bash "$root/dev/bin/ai-readiness") > "$work/out" 2> "$work/err" || status=$?
if [[ $status != 1 || $(<"$work/out") != 'gate ran' ]] || ! grep -Fq 'long.py:1000 [file-length]' "$work/err"; then
    cat "$work/out" "$work/err" >&2
    echo 'Default root must run both checks and return the file length failure.' >&2
    exit 1
fi
