"""Hermes speech providers. Only the Tinfoil model plugin can open the verified client."""

from __future__ import annotations

import io
import os
import stat
import wave
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from agent.transcription_provider import TranscriptionProvider
from agent.tts_provider import TTSProvider

SIGN_INS = {"tinfoil": "Tinfoil (API key)", "tinfoil-oauth": "Tinfoil (browser sign-in)"}
TRANSCRIPTION_MODELS = ("voxtral-small-24b", "whisper-large-v3-turbo")
DEFAULT_VOICES = {"voxtral-tts": "neutral_female", "qwen3-tts": "serena"}
WAV = "wav"
PRIVATE_AUDIO_MODE = stat.S_IRUSR | stat.S_IWUSR


class VoiceError(RuntimeError):
    pass


def _profile(name: str) -> Any:
    from providers import get_provider_profile

    profile = get_provider_profile(name)
    if not callable(getattr(profile, "voice_client", None)):
        raise VoiceError(f"Install and enable tinfoilsh/hermes-provider 0.4.0 or later for {name}.")
    return profile


@contextmanager
def _audio(name: str):
    import openai

    try:
        with _profile(name).voice_client() as client:
            if not getattr(client, "_tinfoil_guarded", False):
                raise VoiceError("Tinfoil voice requires the verified Tinfoil client.")
            yield client.audio
    except VoiceError:
        raise
    except openai.APIStatusError as err:
        raise VoiceError(f"Tinfoil voice failed (HTTP {err.status_code}). Check your sign-in and model.") from None
    except (wave.Error, EOFError):
        raise VoiceError("Tinfoil returned invalid WAV audio.") from None
    except Exception:
        # Hermes logs speech errors. Keep response bodies, file paths and credentials out of its logs.
        raise VoiceError(f"Tinfoil voice failed. Check your sign-in and run `hermes auth status {name}`.") from None


class _Voice:
    def __init__(self, provider: str) -> None:
        self._name = provider

    @property
    def name(self) -> str:
        return self._name

    @property
    def display_name(self) -> str:
        return SIGN_INS[self.name]

    def is_available(self) -> bool:
        from agent.secret_scope import get_secret
        from hermes_cli.auth import read_credential_pool

        try:
            profile = _profile(self.name)
            return any(get_secret(key) for key in profile.env_vars) or bool(read_credential_pool(self.name))
        except Exception:
            return False


class Transcription(_Voice, TranscriptionProvider):
    def list_models(self) -> list[dict[str, str]]:
        return [{"id": model} for model in TRANSCRIPTION_MODELS]

    def transcribe(
        self, file_path: str, *, model: str | None = None, language: str | None = None, **extra: Any
    ) -> dict[str, Any]:
        model = model or self.default_model()
        try:
            if model not in TRANSCRIPTION_MODELS:
                raise VoiceError(f"Choose a Tinfoil transcription model: {', '.join(TRANSCRIPTION_MODELS)}.")
            hints = {"language": language, "prompt": extra.get("prompt")}
            with _audio(self.name) as audio, Path(file_path).open("rb") as recording:
                result = audio.transcriptions.create(
                    file=recording, model=model, **{key: value for key, value in hints.items() if value}
                )
                if not isinstance(result.text, str):
                    raise VoiceError("Tinfoil returned an invalid transcription.")
                return {"success": True, "transcript": result.text, "provider": self.name}
        except VoiceError as err:
            return {"success": False, "transcript": "", "provider": self.name, "error": str(err)}


class Speech(_Voice, TTSProvider):
    def list_models(self) -> list[dict[str, str]]:
        return [{"id": model} for model in DEFAULT_VOICES]

    def synthesize(
        self, text: str, output_path: str, *, model: str | None = None, voice: str | None = None, **extra: Any
    ) -> str:
        model = model or self.default_model()
        if model not in DEFAULT_VOICES:
            raise VoiceError(f"Choose a Tinfoil speech model: {', '.join(DEFAULT_VOICES)}.")
        with _audio(self.name) as audio:
            data = audio.speech.create(
                model=model, voice=voice or DEFAULT_VOICES[model], input=text, response_format=WAV
            ).read()
            with wave.open(io.BytesIO(data)) as recording:
                if not recording.readframes(1):
                    raise VoiceError("Tinfoil returned empty speech.")
        path = Path(output_path).with_suffix(f".{WAV}")
        try:
            with open(path, "xb", opener=lambda name, flags: os.open(name, flags, PRIVATE_AUDIO_MODE)) as output:
                output.write(data)
        except OSError:
            raise VoiceError("Cannot save Tinfoil speech. Choose a new, writable WAV path.") from None
        return str(path)


def register(ctx: Any) -> None:
    for name in SIGN_INS:
        ctx.register_transcription_provider(Transcription(name))
        ctx.register_tts_provider(Speech(name))
