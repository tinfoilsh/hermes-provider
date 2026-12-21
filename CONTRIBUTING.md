# Contributing

For normal installation, follow the [setup instructions](README.md#setup). The
checkout workflow below is for developing the plugin.

## Running from a checkout

Use a throwaway Hermes home so your real one is untouched:

```bash
export HERMES_HOME=$HOME/hermes-plugin-test
hermes plugins install file:///path/to/hermes-provider --yes-deps --enable
hermes -z "reply with exactly: PONG" --provider tinfoil -m gpt-oss-120b
```

`hermes plugins install` clones the checkout's committed HEAD, so commit before
installing, and pass `--force` to reinstall after a change. For a faster loop,
copy the directory to `$HERMES_HOME/plugins/model-providers/tinfoil/` and
install the `tinfoil` package into Hermes's environment yourself.

Hermes runs agent turns in a background gateway process that exits once idle.
It imports the plugin from a copy under `$HERMES_HOME/runtime/`, so a gateway
that is still running keeps the old code. Wait for it to exit, or stop it,
before testing a change.

Lint and format:

```bash
uvx ruff check .
uvx ruff format .
```

## How it fits together

`provider.py` registers the `tinfoil` profile. Its `create_client` hands Hermes
an `openai.OpenAI` client whose base URL is the sentinel
`https://enclave.tinfoil.invalid/v1` and whose transport is
`GuardedTransport` in `guard.py`. The transport verifies Tinfoil's router with
the SDK's `RouterHTTPClient`, rewrites the sentinel to the verified router and
sends through the SDK's pinned `httpx` client. That client refuses any other
origin.

`Guard` holds the one router client for the process. Verification runs one
attempt at a time, and after a failure every request is refused for 30 seconds
so Hermes's retries do not hammer attestation. An attestation error during a
request marks the state failed the same way.

The model list, `hermes auth status tinfoil` and the async auxiliary client use
the same guard.

## Things that will bite you

- **Hermes builds plain clients from the base URL in several places.** It does
  so when `create_client` raises (before 1.0, which added `strict_client`),
  when it rebuilds an async auxiliary client from a sync one, in its model
  metadata lookups and prompt-cache warmer, and in `hermes doctor`. The
  sentinel is what keeps all of them from reaching Tinfoil without
  verification: they fail at DNS. Seeing lookups of `enclave.tinfoil.invalid`
  fail in the logs is expected. Never give the profile a real base URL, and
  never let `create_client` raise.
- **`openai` 2.x wraps unknown exceptions.** An exception from the transport
  becomes a retried `APIConnectionError("Connection error.")` unless it is an
  `openai.OpenAIError`. That is why refusals raise `TinfoilRefused`, and why
  `classify_api_error` marks them non-retryable with no fallback provider.
- **`RouterHTTPClient()` verifies in its constructor**, so constructing it
  belongs inside the `try` that turns SDK errors into refusals.
- **Depend on `tinfoil`, not `tinfoil[openai]`.** Hermes pins `openai`
  exactly, and the extra requires a newer major. The plugin only needs the
  HTTP client.
- **The async auxiliary hook replaces `agent.auxiliary_client._to_async_client`.**
  If a Hermes release renames it, async side jobs (vision, trajectory
  compression) fail closed at the sentinel rather than leak. The install test
  does not cover them; check by hand after a Hermes upgrade.
- **`hermes model` reuses Hermes's private setup flow.** `setup_flow` calls
  `_model_flow_api_key_provider` with `_prompt_base_url_override` swapped
  out. The install test does not run it; after a Hermes upgrade, run
  `hermes model`, pick Tinfoil, and check that no base URL is asked for.
- **Tinfoil Max is a second profile, `tinfoil-oauth` in `max.py`, not a second
  credential on `tinfoil`.** Hermes rotates between the credentials in one provider's
  pool, so an ended Max sign-in would silently move to the API key and its
  billing. Don't rename it to `tinfoil-max`: the proxy-based Max plugin
  registers that name, and the last plugin to register a name wins. Its
  `registry_auth_type="api_key"` and `env_vars` keep an empty pool from
  resolving to another provider, and its env var must never be
  `TINFOIL_API_KEY`, which would seed an API key into the Max pool.
  `__init__.py` registers it only if Hermes's PKCE helper imports, so a Hermes
  that moves that module keeps the API-key provider.
- **The plugin runs only in process.** A live client cannot cross the plugin
  host boundary, so with `plugins.isolation: host` Hermes 1.0 and later refuse
  to load the plugin and treat `tinfoil` as an unknown provider. Hermes 0.23
  loads it in process anyway.
- **The client only re-verifies the router it first discovered.** On a
  network failure the guard drops it, so the next request discovers a router
  again. It is not closed, because other requests may still be streaming
  from it.

## Checking the guard by hand

Before a release, confirm in a throwaway home that:

1. A prompt with a valid key answers, and `hermes auth status tinfoil` reports
   a verified enclave.
2. With `create_client` changed to return `None`, the prompt fails and nothing
   but `enclave.tinfoil.invalid` is looked up for Tinfoil.
3. With the network off (`unshare -rn`), the prompt is refused with "Couldn't
   reach Tinfoil to verify the enclave".

`.github/workflows/install.yml` repeats the first check on every pull request
against the newest Hermes and the oldest one `plugin.yaml` supports.

## Releasing

Users install from the default branch with
`hermes plugins install tinfoilsh/hermes-provider`, so merging to `main` is
the release. Bump `version` in `plugin.yaml` and `pyproject.toml` together, and
raise `requires_hermes` when the plugin starts relying on a newer Hermes hook.
