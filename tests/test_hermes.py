import asyncio
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import wave
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from tinfoil import AttestationError

ROOT = Path(__file__).resolve().parents[1]
API_KEY = "test-api-key"
BROWSER_TOKEN = "test-browser-token"
ROUTER = "https://router.example.invalid/"
CHAT = "gpt-oss-120b"
SENTINEL = "https://enclave.tinfoil.invalid/v1"


def silence():
    data = io.BytesIO()
    with wave.open(data, "wb") as recording:
        recording.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        recording.writeframes(bytes(3200))
    return data.getvalue()


class HermesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.enterClassContext(
            patch.dict(
                os.environ,
                HOME=str(cls.home),
                HERMES_HOME=str(cls.home),
                TINFOIL_API_KEY=API_KEY,
                TINFOIL_OAUTH_ACCESS_TOKEN=BROWSER_TOKEN,
            )
        )
        for name, src in (("tinfoil", ROOT), ("tinfoil-voice", ROOT / "voice")):
            target = cls.home / "plugins" / name
            target.mkdir(parents=True)
            for file in (*src.glob("*.py"), src / "plugin.yaml"):
                shutil.copy(file, target)
        (cls.home / "config.yaml").write_text(
            "plugins:\n  enabled: [tinfoil, tinfoil-voice]\n"
            "stt:\n  provider: tinfoil\n  tinfoil:\n    model: whisper-large-v3-turbo\n"
            "tts:\n  provider: tinfoil-oauth\n  model: qwen3-tts\n  voice: ryan\n"
        )
        from agent import transcription_registry, tts_registry
        from hermes_cli.plugins import _ensure_plugins_discovered
        from providers import get_provider_profile

        _ensure_plugins_discovered()
        cls.profile = get_provider_profile("tinfoil")
        cls.guard = sys.modules[cls.profile.voice_client.__module__].GUARD
        cls.stt = transcription_registry.get_provider("tinfoil")
        cls.tts = tts_registry.get_provider("tinfoil-oauth")
        cls.recording = cls.home / "sample.wav"
        cls.recording.write_bytes(silence())

    def setUp(self):
        self.requests = []
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory())) / "reply.mp3"
        transport = self.enterContext(httpx.Client(transport=httpx.MockTransport(self.respond)))
        self.router = SimpleNamespace(base_url=ROUTER, http_client=transport, ensure_verified=lambda: None)
        self.enterContext(patch.object(self.guard, "_router", self.router))
        self.enterContext(patch.object(self.guard, "_failure", None))
        self.profile.invalidate_catalog_cache()

    def respond(self, request):
        self.requests.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": CHAT, "type": "chat"}]})
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(
                200, stream=httpx.ByteStream(b'{"choices":[]}'), headers={"Content-Type": "application/json"}
            )
        if request.url.path == "/v1/audio/transcriptions":
            return httpx.Response(200, json={"text": "hello"})
        return httpx.Response(200, content=silence(), headers={"Content-Type": "audio/wav"})

    def test_manual_install_refuses_older_hermes_before_registration(self):
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override
        from providers import get_provider_profile, plugin_load_error

        older = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(self.home / "plugins" / "tinfoil", older / "plugins" / "tinfoil")
        self.addCleanup(reset_hermes_home_override, set_hermes_home_override(older))
        with patch("hermes_cli.plugins_manifest.running_hermes_version", return_value="1.1.1"):
            self.assertIsNone(get_provider_profile("tinfoil"))
            self.assertIsNone(get_provider_profile("tinfoil-oauth"))
            self.assertIn("requires hermes >=1.1.2", plugin_load_error("tinfoil"))

    def test_setup_replaces_saved_endpoint_without_overriding_hermes(self):
        from hermes_cli import model_setup_flows
        from hermes_cli.config import load_config, save_config

        config = load_config()
        config["model"] = {"provider": "tinfoil", "base_url": "https://other.example.invalid/v1"}
        save_config(config)
        prompt = model_setup_flows._prompt_base_url_override

        def select(models, **kwargs):
            self.assertIs(model_setup_flows._prompt_base_url_override, prompt)
            self.assertEqual(kwargs["confirm_base_url"], SENTINEL)
            self.assertIn(CHAT, models)
            return CHAT

        with (
            patch("hermes_cli.main_provider_setup._ask", return_value="k"),
            patch("hermes_cli.auth._prompt_model_selection", select),
            redirect_stdout(io.StringIO()),
        ):
            self.profile.model_setup_flow(config, CHAT, None)
        saved = load_config()["model"]
        self.assertEqual(saved["base_url"], SENTINEL)
        self.assertEqual(saved["default"], CHAT)
        self.assertEqual([str(req.url) for req in self.requests], [ROUTER + "v1/models"])

    def test_hermes_builds_a_guarded_auxiliary_client_without_global_hooks(self):
        from agent import auxiliary_client

        async def request(client):
            async_client, model = auxiliary_client._to_async_client(client, CHAT, is_vision=True)
            async with async_client:
                await async_client.chat.completions.create(model=model, messages=[{"role": "user", "content": "test"}])

        convert = auxiliary_client._to_async_client
        self.profile.fetch_models(api_key=API_KEY)
        with self.profile.create_client(api_key=API_KEY) as client:
            self.assertIs(auxiliary_client._to_async_client, convert)
            asyncio.run(request(client))
        self.assertEqual(str(self.requests[-1].url), ROUTER + "v1/chat/completions")
        self.assertEqual(self.requests[-1].headers["authorization"], f"Bearer {API_KEY}")

    def test_hermes_routes_recordings_and_replies_with_separate_sign_ins(self):
        from speech.transcription.transcriber import transcribe_audio
        from tools.tts_tool import text_to_speech_tool

        transcript = transcribe_audio(str(self.recording))
        self.assertEqual(transcript["transcript"], "hello", transcript)
        result = json.loads(text_to_speech_tool("hello", output_path=str(self.output)))
        self.assertTrue(result["success"], result)
        delivered = Path(result["file_path"])
        self.assertEqual(delivered.read_bytes(), silence())
        self.assertEqual(list(self.output.parent.iterdir()), [delivered])
        if os.name == "posix":
            self.assertEqual(delivered.stat().st_mode & 0o077, 0)
        upload, speech = self.requests
        self.assertEqual(str(upload.url), ROUTER + "v1/audio/transcriptions")
        self.assertEqual(upload.headers["authorization"], f"Bearer {API_KEY}")
        self.assertIn(b"whisper-large-v3-turbo", upload.content)
        self.assertIn(silence(), upload.content)
        self.assertEqual(str(speech.url), ROUTER + "v1/audio/speech")
        self.assertEqual(speech.headers["authorization"], f"Bearer {BROWSER_TOKEN}")
        self.assertEqual(
            json.loads(speech.content),
            {"model": "qwen3-tts", "voice": "ryan", "response_format": "wav", "input": "hello"},
        )

    def test_voxtral_defaults_and_hints(self):
        self.assertTrue(self.stt.transcribe(str(self.recording), language="fr", prompt="Paris")["success"])
        path = self.tts.synthesize("bonjour", str(self.output))
        self.assertEqual(Path(path).suffix, ".wav")
        self.assertEqual(Path(path).read_bytes(), silence())
        upload, speech = self.requests
        for value in (b"voxtral-small-24b", b"fr", b"Paris"):
            self.assertIn(value, upload.content)
        self.assertEqual(json.loads(speech.content)["model"], "voxtral-tts")
        self.assertEqual(json.loads(speech.content)["voice"], "neutral_female")

    def test_failed_verification_blocks_both_directions(self):
        with patch.object(self.router, "ensure_verified", side_effect=AttestationError("rejected")):
            self.assertFalse(self.stt.transcribe(str(self.recording))["success"])
            with self.assertRaisesRegex(RuntimeError, "auth status"):
                self.tts.synthesize("hello", str(self.output))
        self.assertEqual(self.requests, [])
        self.assertFalse(self.output.with_suffix(".wav").exists())

    def test_wav_output_never_overwrites_a_neighboring_file(self):
        existing = self.output.with_suffix(".wav")
        existing.write_bytes(b"original")
        with self.assertRaisesRegex(RuntimeError, "writable WAV path"):
            self.tts.synthesize("hello", str(self.output))
        self.assertEqual(existing.read_bytes(), b"original")

    def test_missing_chat_plugin_or_browser_sign_in_never_uses_api_key(self):
        with patch("providers.get_provider_profile", return_value=None):
            self.assertFalse(self.stt.is_available())
            with self.assertRaisesRegex(RuntimeError, "Install"):
                self.tts.synthesize("hello", str(self.output))
        with patch("agent.credential_pool.load_pool") as pool:
            pool.return_value.select.return_value = None
            with self.assertRaisesRegex(RuntimeError, "tinfoil-oauth"):
                self.tts.synthesize("hello", str(self.output))
        self.assertEqual(self.requests, [])

    def test_error_responses_do_not_reach_logs_or_output_files(self):
        private = "private response content"
        for response in (
            httpx.Response(400, json={"error": {"message": private}}),
            httpx.Response(200, content=private.encode()),
        ):
            with (
                self.subTest(status=response.status_code),
                patch.object(self.router.http_client, "send", return_value=response),
            ):
                with self.assertRaises(RuntimeError) as error:
                    self.tts.synthesize("hello", str(self.output))
                self.assertIn("HTTP 400" if response.is_error else "WAV", str(error.exception))
                self.assertNotIn(private, str(error.exception))
                self.assertFalse(self.output.with_suffix(".wav").exists())
