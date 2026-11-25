#!/usr/bin/env bash
# usage: install-hermes.sh <tag|latest>
# Installs Hermes from its lockfile, as its own installer does, and puts it on PATH.
set -euo pipefail

ref=$1
if [ "$ref" = latest ]; then
  ref=$(gh release view -R NousResearch/hermes-agent --json tagName -q .tagName)
fi
src=$RUNNER_TEMP/hermes-src
git clone -q --depth 1 --branch "$ref" https://github.com/NousResearch/hermes-agent.git "$src"
(cd "$src" && UV_PROJECT_ENVIRONMENT="$RUNNER_TEMP/hermes" uv sync --frozen -q -p 3.14)
echo "$RUNNER_TEMP/hermes/bin" >>"$GITHUB_PATH"
echo "hermes $ref" | tee -a "$GITHUB_STEP_SUMMARY"
