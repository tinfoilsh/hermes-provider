#!/usr/bin/env bash
# usage: assert-guarded.sh <plugin source>
# <plugin source> is what `hermes plugins install` takes: a Git URL or owner/repo.
# Installs the plugin into a fresh Hermes home, sends one prompt each with an API key and a
# Tinfoil Max token that Tinfoil rejects, and passes only if both rejections came back
# through the verified client.
set -euo pipefail

source=$1
home=$(mktemp -d)
export HOME=$home HERMES_HOME=$home/.hermes
export TINFOIL_API_KEY=${TINFOIL_API_KEY:-tk_not_a_real_key}
# Set up front: Hermes's gateway keeps running between prompts with the environment it started with.
export TINFOIL_OAUTH_ACCESS_TOKEN=${TINFOIL_OAUTH_ACCESS_TOKEN:-tk_not_a_real_key}
cd "$home"

hermes --version | head -1
hermes plugins install "$source" --yes-deps --enable </dev/null

out=$(timeout 300 hermes -z "Reply with the single word pong" --provider tinfoil -m gpt-oss-120b </dev/null 2>&1 || true)
log=$HERMES_HOME/logs/agent.log
fail() {
  echo "::error::$1"
  echo "--- hermes output"; echo "$out"
  echo "--- agent.log"; tail -n 60 "$log" 2>/dev/null || true
  exit 1
}

# The plugin points Hermes at a host that never resolves; only its verified transport maps
# that to Tinfoil. So Tinfoil's own rejection of the key proves the request went through it.
grep -q "tinfoil client created from provider profile.*base_url=https://enclave.tinfoil.invalid/v1" "$log" ||
  fail "Hermes did not build its client from the Tinfoil plugin"
grep -q "Incorrect API key" <<<"$out" ||
  fail "the request did not reach Tinfoil through the verified client"

status=$(hermes auth status tinfoil </dev/null 2>&1 || true)
grep -q "Tinfoil: verified" <<<"$status" || { out=$status; fail "hermes auth status tinfoil did not report a verified enclave"; }
echo "$status"

# The Tinfoil Max profile must use the same verified client.
out=$(timeout 300 hermes -z "Reply with the single word pong" --provider tinfoil-oauth -m gpt-oss-120b </dev/null 2>&1 || true)
grep -q "tinfoil-oauth client created from provider profile.*base_url=https://enclave.tinfoil.invalid/v1" "$log" ||
  fail "Hermes did not build its Tinfoil subscription client from the plugin"
grep -q "Incorrect API key" <<<"$out" ||
  fail "the subscription request did not reach Tinfoil through the verified client"

echo "Tinfoil rejected the fake key and token through the verified client."
