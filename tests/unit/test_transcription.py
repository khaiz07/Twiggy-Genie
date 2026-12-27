from __future__ import annotations

import asyncio
import logging
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.app.api.deps import get_current_principal
from backend.app.core.errors import AppError, LlmNotConfiguredError, UpstreamLlmError, ValidationDomainError
from backend.app.core.principal import Principal
from backend.app.db import get_db
from backend.app.main import app
from backend.app.services import transcription_service
from backend.app.services.transcription_service import (
    MAX_AUDIO_BYTES,
    MIN_AUDIO_BYTES,
    RATE_LIMIT_BURST_MAX,
    RATE_LIMIT_MINUTE_MAX,
    normalize_audio_mime_type,
    reset_transcription_rate_limits,
    transcribe_audio,
    validate_audio_bytes,
)


def _principal(user_id: uuid.UUID | None = None) -> Principal:
    return Principal(
        user_id=user_id or uuid.uuid4(),
        token_id=uuid.uuid4(),
        token_type="user",
        email="voice-test@example.com",
        full_name="Voice Tester",
        city="Bengaluru",
        address="Indiranagar, Bengaluru",
        lat=12.9715,
        lng=77.5877,
        diet="veg",
        allergens=(),
        default_budget=500,
        profile_version=1,
        is_eval_user=False,
    )


def _settings(*, api_key: str = "test-secret-key-DO-NOT-LOG", model: str = "gemini-3.5-flash-lite") -> SimpleNamespace:
    return SimpleNamespace(gemini_api_key=api_key, gemini_model=model)


def _fake_client(coro_fn):
    return SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=coro_fn)))


def _audio(size: int = 2048) -> bytes:
    return b"\x00" * size


@pytest.fixture(autouse=True)
def _clean_limits_and_overrides():
    reset_transcription_rate_limits()
    yield
    reset_transcription_rate_limits()
    app.dependency_overrides.clear()


class TestMimeAndSizeValidation:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("audio/webm;codecs=opus", "audio/webm"),
            ("audio/webm; codecs=opus", "audio/webm"),
            ("AUDIO/OGG;codecs=opus", "audio/ogg"),
            ("audio/x-wav", "audio/wav"),
            ("audio/wave", "audio/wav"),
            ("audio/x-m4a", "audio/m4a"),
            ("audio/x-aac", "audio/aac"),
            ("audio/mp3", "audio/mpeg"),
            ("audio/mpga", "audio/mpeg"),
            ("audio/mp4", "audio/mp4"),
            ("audio/flac", "audio/flac"),
            ("audio/opus", "audio/opus"),
        ],
    )
    def test_normalize_mime_aliases_and_codecs(self, raw: str, expected: str) -> None:
        assert normalize_audio_mime_type(raw) == expected

    @pytest.mark.parametrize("raw", [None, "", "application/json", "multipart/form-data", "text/plain", "video/mp4"])
    def test_reject_missing_or_unsupported_mime(self, raw: str | None) -> None:
        with pytest.raises(AppError) as exc_info:
            normalize_audio_mime_type(raw)
        assert exc_info.value.status_code == 415
        assert exc_info.value.code == "UNSUPPORTED_MEDIA_TYPE"

    def test_validate_audio_bytes_bounds(self) -> None:
        with pytest.raises(ValidationDomainError):
            validate_audio_bytes(b"")
        with pytest.raises(ValidationDomainError):
            validate_audio_bytes(_audio(MIN_AUDIO_BYTES - 1))
        validate_audio_bytes(_audio(MIN_AUDIO_BYTES))
        validate_audio_bytes(_audio(MAX_AUDIO_BYTES))
        with pytest.raises(AppError) as exc_info:
            validate_audio_bytes(_audio(MAX_AUDIO_BYTES + 1))
        assert exc_info.value.status_code == 413
        assert exc_info.value.code == "PAYLOAD_TOO_LARGE"


class TestTranscribeAudioService:
    def test_valid_transcription_and_whitespace_cleanup(self) -> None:
        captured: dict = {}

        async def _generate_content(**kwargs):
            captured.update(kwargs)
            return SimpleNamespace(text="  Show   me\nmasala dosa  ")

        with patch.object(transcription_service, "get_settings", return_value=_settings()):
            text, mime = asyncio.run(
                transcribe_audio(
                    user_id=uuid.uuid4(),
                    audio_bytes=_audio(2048),
                    raw_content_type="audio/webm;codecs=opus",
                    request_id="req-ok-1",
                    gemini_client_factory=lambda _key: _fake_client(_generate_content),
                )
            )
        assert text == "Show me masala dosa"
        assert mime == "audio/webm"
        assert captured["model"] == "gemini-3.5-flash-lite"
        assert captured["config"].temperature == 0.0
        assert captured["config"].max_output_tokens == 512

    def test_no_speech_sentinel_returns_empty_string(self) -> None:
        async def _generate_content(**_kwargs):
            return SimpleNamespace(text="[NO_SPEECH]")

        with patch.object(transcription_service, "get_settings", return_value=_settings()):
            text, mime = asyncio.run(
                transcribe_audio(
                    user_id=uuid.uuid4(),
                    audio_bytes=_audio(2048),
                    raw_content_type="audio/wav",
                    request_id="req-nospeech",
                    gemini_client_factory=lambda _key: _fake_client(_generate_content),
                )
            )
        assert text == ""
        assert mime == "audio/wav"

    def test_candidate_parts_fallback_when_text_missing(self) -> None:
        async def _generate_content(**_kwargs):
            part = SimpleNamespace(text="Idli vada please")
            cand = SimpleNamespace(content=SimpleNamespace(parts=[part]))
            return SimpleNamespace(text=None, candidates=[cand])

        with patch.object(transcription_service, "get_settings", return_value=_settings()):
            text, _mime = asyncio.run(
                transcribe_audio(
                    user_id=uuid.uuid4(),
                    audio_bytes=_audio(2048),
                    raw_content_type="audio/ogg;codecs=opus",
                    request_id="req-fallback",
                    gemini_client_factory=lambda _key: _fake_client(_generate_content),
                )
            )
        assert text == "Idli vada please"

    @pytest.mark.parametrize(("api_key", "model"), [("", "gemini-3.5-flash-lite"), ("key", "   ")])
    def test_missing_gemini_config_returns_503(self, api_key: str, model: str) -> None:
        with patch.object(transcription_service, "get_settings", return_value=_settings(api_key=api_key, model=model)):
            with pytest.raises(LlmNotConfiguredError) as exc_info:
                asyncio.run(
                    transcribe_audio(
                        user_id=uuid.uuid4(),
                        audio_bytes=_audio(2048),
                        raw_content_type="audio/wav",
                        request_id="req-nocfg",
                    )
                )
        assert exc_info.value.status_code == 503
        assert exc_info.value.code == "LLM_NOT_CONFIGURED"

    def test_timeout_returns_504_and_releases_slot(self) -> None:
        uid = uuid.uuid4()

        async def _slow(**_kwargs):
            await asyncio.sleep(5)

        with (
            patch.object(transcription_service, "get_settings", return_value=_settings()),
            patch.object(transcription_service, "TRANSCRIPTION_TIMEOUT_SECONDS", 0.05),
        ):
            with pytest.raises(AppError) as exc_info:
                asyncio.run(
                    transcribe_audio(
                        user_id=uid,
                        audio_bytes=_audio(2048),
                        raw_content_type="audio/wav",
                        request_id="req-timeout",
                        gemini_client_factory=lambda _key: _fake_client(_slow),
                    )
                )
        assert exc_info.value.status_code == 504
        assert exc_info.value.code == "LLM_TIMEOUT"
        assert uid not in transcription_service._in_flight_users

    def test_upstream_429_no_retry_and_no_secret_leak(self, caplog: pytest.LogCaptureFixture) -> None:
        calls = 0
        uid = uuid.uuid4()

        class FakeRateLimitErr(Exception):
            code = 429

        async def _rate_limited(**_kwargs):
            nonlocal calls
            calls += 1
            raise FakeRateLimitErr("quota exceeded for test-secret-key-DO-NOT-LOG")

        with (
            caplog.at_level(logging.WARNING),
            patch.object(transcription_service, "get_settings", return_value=_settings()),
        ):
            with pytest.raises(AppError) as exc_info:
                asyncio.run(
                    transcribe_audio(
                        user_id=uid,
                        audio_bytes=_audio(2048),
                        raw_content_type="audio/wav",
                        request_id="req-429",
                        gemini_client_factory=lambda _key: _fake_client(_rate_limited),
                    )
                )
        assert calls == 1
        assert exc_info.value.status_code == 429
        assert exc_info.value.code == "RATE_LIMITED"
        assert exc_info.value.headers.get("Retry-After") == "10"
        assert "test-secret-key-DO-NOT-LOG" not in exc_info.value.message
        assert "test-secret-key-DO-NOT-LOG" not in caplog.text
        assert "error_type=FakeRateLimitErr" in caplog.text
        assert "http_status=429" in caplog.text
        assert uid not in transcription_service._in_flight_users

    def test_upstream_generic_error_redacts_secret_and_message(self, caplog: pytest.LogCaptureFixture) -> None:
        uid = uuid.uuid4()

        class FakeProviderError(Exception):
            status_code = 500

        async def _boom(**_kwargs):
            raise FakeProviderError("Bearer super-secret-token failed with test-secret-key-DO-NOT-LOG")

        with (
            caplog.at_level(logging.WARNING),
            patch.object(transcription_service, "get_settings", return_value=_settings()),
        ):
            with pytest.raises(UpstreamLlmError) as exc_info:
                asyncio.run(
                    transcribe_audio(
                        user_id=uid,
                        audio_bytes=_audio(2048),
                        raw_content_type="audio/wav",
                        request_id="req-500",
                        gemini_client_factory=lambda _key: _fake_client(_boom),
                    )
                )
        assert exc_info.value.status_code == 502
        assert "super-secret-token" not in exc_info.value.message
        assert "test-secret-key-DO-NOT-LOG" not in exc_info.value.message
        assert "super-secret-token" not in caplog.text
        assert "test-secret-key-DO-NOT-LOG" not in caplog.text
        assert "error_type=FakeProviderError" in caplog.text
        assert "http_status=500" in caplog.text
        assert uid not in transcription_service._in_flight_users

    def test_concurrency_lock_blocks_same_user_but_allows_other_user(self) -> None:
        uid_a = uuid.uuid4()
        uid_b = uuid.uuid4()

        async def _scenario() -> None:
            started = asyncio.Event()
            release = asyncio.Event()

            async def _slow_a(**_kwargs):
                started.set()
                await release.wait()
                return SimpleNamespace(text="user a")

            async def _fast_b(**_kwargs):
                return SimpleNamespace(text="user b")

            with patch.object(transcription_service, "get_settings", return_value=_settings()):
                task_a = asyncio.create_task(
                    transcribe_audio(
                        user_id=uid_a,
                        audio_bytes=_audio(2048),
                        raw_content_type="audio/wav",
                        request_id="req-a1",
                        gemini_client_factory=lambda _key: _fake_client(_slow_a),
                    )
                )
                await started.wait()

                with pytest.raises(AppError) as exc_info:
                    await transcribe_audio(
                        user_id=uid_a,
                        audio_bytes=_audio(2048),
                        raw_content_type="audio/wav",
                        request_id="req-a2",
                        gemini_client_factory=lambda _key: _fake_client(_fast_b),
                    )
                assert exc_info.value.status_code == 429
                assert exc_info.value.code == "RATE_LIMITED"

                text_b, _ = await transcribe_audio(
                    user_id=uid_b,
                    audio_bytes=_audio(2048),
                    raw_content_type="audio/wav",
                    request_id="req-b1",
                    gemini_client_factory=lambda _key: _fake_client(_fast_b),
                )
                assert text_b == "user b"

                release.set()
                text_a, _ = await task_a
                assert text_a == "user a"

        asyncio.run(_scenario())
        assert uid_a not in transcription_service._in_flight_users
        assert uid_b not in transcription_service._in_flight_users

    def test_burst_rate_limit(self) -> None:
        uid = uuid.uuid4()

        async def _ok(**_kwargs):
            return SimpleNamespace(text="hi")

        with (
            patch.object(transcription_service, "get_settings", return_value=_settings()),
            patch.object(transcription_service.time, "monotonic", return_value=100.0),
        ):
            for i in range(RATE_LIMIT_BURST_MAX):
                text, _ = asyncio.run(
                    transcribe_audio(
                        user_id=uid,
                        audio_bytes=_audio(2048),
                        raw_content_type="audio/wav",
                        request_id=f"req-burst-{i}",
                        gemini_client_factory=lambda _key: _fake_client(_ok),
                    )
                )
                assert text == "hi"

            with pytest.raises(AppError) as exc_info:
                asyncio.run(
                    transcribe_audio(
                        user_id=uid,
                        audio_bytes=_audio(2048),
                        raw_content_type="audio/wav",
                        request_id="req-burst-over",
                        gemini_client_factory=lambda _key: _fake_client(_ok),
                    )
                )
        assert exc_info.value.status_code == 429
        assert exc_info.value.code == "RATE_LIMITED"

    def test_minute_rate_limit(self) -> None:
        uid = uuid.uuid4()
        now_box = [100.0]

        async def _ok(**_kwargs):
            return SimpleNamespace(text="ok")

        def _fake_mono() -> float:
            return now_box[0]

        # Pre-seed history spaced outside the burst window but inside the 60s window.
        transcription_service._user_request_times[uid] = __import__("collections").deque(
            now_box[0] - 50.0 + i * 3.0 for i in range(RATE_LIMIT_MINUTE_MAX)
        )

        with (
            patch.object(transcription_service, "get_settings", return_value=_settings()),
            patch.object(transcription_service.time, "monotonic", side_effect=_fake_mono),
        ):
            with pytest.raises(AppError) as exc_info:
                asyncio.run(
                    transcribe_audio(
                        user_id=uid,
                        audio_bytes=_audio(2048),
                        raw_content_type="audio/wav",
                        request_id="req-min-over",
                        gemini_client_factory=lambda _key: _fake_client(_ok),
                    )
                )
        assert exc_info.value.status_code == 429
        assert exc_info.value.code == "RATE_LIMITED"


class TestTranscribeRoute:
    def test_unauthenticated_returns_401(self) -> None:
        client = TestClient(app)
        resp = client.post("/api/chat/transcribe", content=_audio(2048), headers={"Content-Type": "audio/webm"})
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "AUTH_REQUIRED"

    def test_closes_db_before_transcription_and_returns_response(self) -> None:
        principal = _principal()
        fake_db = MagicMock()
        events: list[str] = []

        def _close() -> None:
            events.append("db_closed")

        fake_db.close.side_effect = _close

        async def _fake_transcribe(**kwargs):
            events.append("transcribed")
            assert kwargs["user_id"] == principal.user_id
            assert kwargs["raw_content_type"] == "audio/webm;codecs=opus"
            return "Find South Indian food", "audio/webm"

        app.dependency_overrides[get_current_principal] = lambda: principal
        app.dependency_overrides[get_db] = lambda: fake_db

        with patch("backend.app.api.routes.chat.transcribe_audio", side_effect=_fake_transcribe):
            client = TestClient(app)
            resp = client.post(
                "/api/chat/transcribe",
                content=_audio(2048),
                headers={"Content-Type": "audio/webm;codecs=opus"},
            )

        assert resp.status_code == 200
        assert resp.json() == {
            "text": "Find South Indian food",
            "mime_type": "audio/webm",
            "max_duration_seconds": 30,
        }
        assert events == ["db_closed", "transcribed"]

    def test_oversized_content_length_rejected_413(self) -> None:
        principal = _principal()
        fake_db = MagicMock()
        app.dependency_overrides[get_current_principal] = lambda: principal
        app.dependency_overrides[get_db] = lambda: fake_db

        client = TestClient(app)
        resp = client.post(
            "/api/chat/transcribe",
            content=b"x" * 16,
            headers={
                "Content-Type": "audio/webm",
                "Content-Length": str(MAX_AUDIO_BYTES + 1),
            },
        )
        assert resp.status_code == 413
        assert resp.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
        fake_db.close.assert_called_once()

    def test_oversized_streamed_body_rejected_413(self) -> None:
        principal = _principal()
        fake_db = MagicMock()
        app.dependency_overrides[get_current_principal] = lambda: principal
        app.dependency_overrides[get_db] = lambda: fake_db

        client = TestClient(app)
        resp = client.post(
            "/api/chat/transcribe",
            content=_audio(MAX_AUDIO_BYTES + 1),
            headers={"Content-Type": "audio/webm"},
        )
        assert resp.status_code == 413
        assert resp.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
        fake_db.close.assert_called_once()

    def test_empty_audio_returns_422(self) -> None:
        principal = _principal()
        fake_db = MagicMock()
        app.dependency_overrides[get_current_principal] = lambda: principal
        app.dependency_overrides[get_db] = lambda: fake_db

        client = TestClient(app)
        resp = client.post(
            "/api/chat/transcribe",
            content=b"",
            headers={"Content-Type": "audio/webm"},
        )
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"

    def test_unsupported_mime_returns_415(self) -> None:
        principal = _principal()
        fake_db = MagicMock()
        app.dependency_overrides[get_current_principal] = lambda: principal
        app.dependency_overrides[get_db] = lambda: fake_db

        client = TestClient(app)
        resp = client.post(
            "/api/chat/transcribe",
            content=_audio(2048),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 415
        assert resp.json()["error"]["code"] == "UNSUPPORTED_MEDIA_TYPE"
