# Tinfoil provider for Hermes Agent

Use [Tinfoil](https://tinfoil.sh)'s verifiably-private open models from
[Hermes Agent](https://github.com/NousResearch/hermes-agent). Inference runs
inside hardware secure enclaves that even Tinfoil cannot read into.

[![Documentation](https://img.shields.io/badge/docs-tinfoil.sh-blue)](https://tinfoil.sh/coding-agents)

## Setup

Supports Hermes Agent 0.23.0 and later.

1. Install the plugin:

   ```bash
   hermes plugins install tinfoilsh/hermes-provider
   ```

   Hermes asks before installing the plugin's one dependency, the
   [`tinfoil` SDK](https://github.com/tinfoilsh/tinfoil-python), and then
   whether to enable the plugin. Say yes to both.

2. Pick Tinfoil and sign in:

   ```bash
   hermes model
   ```

   Choose **Tinfoil**, then one of:

   - **Tinfoil**: paste your API key from the
     [Tinfoil Dashboard](https://dash.tinfoil.sh), then pick a model. For
     headless use, set `TINFOIL_API_KEY` instead.
   - **Sign in with Tinfoil**: choose **API credits** to pay per token or
     use your Pro or Ultra subscription in the browser. You can set a spend
     limit and expiration for the new API key. To sign in without the picker,
     run `hermes auth add tinfoil-oauth`. To change billing, run
     `hermes auth logout tinfoil-oauth` first.

3. Start Hermes, or run one prompt directly:

   ```bash
   hermes -z "explain this repo" --provider tinfoil -m gpt-oss-120b
   ```

   With browser sign-in, use `--provider tinfoil-oauth`.

## Voice (optional)

On Hermes 1.1.2 or later, install the voice plugin alongside the model plugin
(0.4.0 or later). It uses the same verified router and sign-in without a local
proxy. It transcribes recordings and returns spoken replies as WAV audio.
Messaging platforms receive audio attachments. Live WebSocket transcription
is unsupported.

```bash
hermes plugins install tinfoilsh/hermes-provider/voice --enable
hermes plugins list
```

**Check that `tinfoil-voice` loaded before enabling spoken replies.** If it
is missing or disabled, Hermes can send text to Edge TTS when it encounters
an unknown provider name. Turn off spoken replies before disabling the
plugin. A failed Tinfoil verification inside the plugin stops the request.

For API-key sign-in, set these sections in `~/.hermes/config.yaml`:

```yaml
stt:
  provider: tinfoil
  streaming: false
  tinfoil:
    model: voxtral-small-24b
tts:
  provider: tinfoil
  model: voxtral-tts
  voice: neutral_female
  tinfoil:
    max_text_length: 2000
```

For browser sign-in, replace `tinfoil` with `tinfoil-oauth` in both provider
values and both section names. Remove any `tts.use_gateway` or
`tts.streaming.provider` overrides that would route speech elsewhere.
You can also use `whisper-large-v3-turbo` for transcription or `qwen3-tts`
with `voice: serena` for speech. See [voices and input limits](https://docs.tinfoil.sh/guides/processing-audio).

## How verification works

Before the first request, the plugin uses the `tinfoil` SDK to verify
Tinfoil's inference router: it checks the enclave's attestation, confirms the
running code against the release signed in Sigstore, and pins the TLS
connection to the key the attestation vouches for. Every request then goes over
that pinned connection, so only the verified enclave can read it.

Signing in to Tinfoil and renewing that sign-in talk to `api.tinfoil.sh`
directly, as any sign-in does. Requests made with it go over the same
verified connection as API-key requests.

The plugin fails closed. If verification does not succeed, Hermes shows why and
nothing is sent, including your API key, your prompts and your code. After a
failure the plugin waits 30 seconds before verifying again. A refused request is
never retried and never handed to a fallback provider.

The same verified connection serves the model list and Hermes's side jobs
(titles, context compression, vision), so they stay inside the enclave too.

## Seeing the verification state

```bash
hermes auth status tinfoil
```

verifies now and prints what was proved:

```
Tinfoil: verified
  router       router-0.tinfoil.sh
  code         tinfoilsh/confidential-model-router@v0.0.179
  digest       63ccf36e517f064725749c9feaf5c0521f4a4e8603398db9d7877f357757dfbc
  TLS key      901136ba338c1a4f64673c7582ed1ad08cc5d51fdf9fecffdb2299d629439926
  verified at  2026-11-25T21:52:27+00:00
  valid until  2026-11-30T21:25:41+00:00
```

## Privacy notes

- Privacy applies only while a Tinfoil model is active. If you switch to another
  provider with `/model`, that provider receives the whole conversation. The
  same goes for anything you route elsewhere yourself: an `auxiliary:` or
  `fallback_providers:` entry naming another provider gets what Hermes sends it.
- If Hermes can't use the Tinfoil provider, it sends your request to your
  `fallback_providers:` instead. That happens when the plugin fails to load,
  for example because its `tinfoil` dependency is missing, and when you have no
  usable sign-in for it (no API key, or an ended Tinfoil sign-in). Without
  any fallback provider, the request fails. After installing or upgrading,
  check that `hermes auth status tinfoil` reports a verified enclave.
- The plugin runs inside the Hermes process. With `plugins.isolation: host`,
  Hermes refuses to load it, which has the same effect as a failed load.
- Don't set `model.base_url` for the Tinfoil provider. Requests ignore it and go
  only to the verified router, but Hermes's model metadata lookups would send
  your API key to that address without verification. The plugin logs a warning
  if one is set.
- Hermes plugins run inside Hermes with your full permissions and see your
  conversations. Only install plugins you trust.

## Settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `TINFOIL_API_KEY` | _(none)_ | Your `tk_…` key, for headless workflows. Not needed if you set it with `hermes model`. |
| `TINFOIL_OAUTH_ACCESS_TOKEN` | _(none)_ | An access token for the `tinfoil-oauth` provider. Not needed if you sign in with `hermes model` or `hermes auth add tinfoil-oauth`. |

## License

Apache-2.0
