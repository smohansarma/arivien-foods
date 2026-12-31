#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
rev=3e47b3f3f899d83d7217b23462f973f27c70c89c
image=arivien-edge:3e47b3f
if docker image inspect "$image" >/dev/null 2>&1; then exit 0; fi
# Never send the project root (including .local) to the builder.
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
git init -q "$tmp/repo"
git -C "$tmp/repo" fetch --depth=1 https://github.com/AarambhDevHub/aarambh-edge.git "$rev"
mkdir "$tmp/src"
git -C "$tmp/repo" archive "$rev" | tar -x -C "$tmp/src"
cp Dockerfile "$tmp/src/"
docker build -t "$image" "$tmp/src"
