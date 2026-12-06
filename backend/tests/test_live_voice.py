import asyncio
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.genai import types

from app.api.v1.endpoints import live_voice


@pytest.mark.asyncio
async def test_live_voice_prefers_the_original_upload_filename(monkeypatch):
    session = Mock()
    session.run.return_value = [{"id": "upload-id", "name": "SOP-001.txt"}]
    retrieve = AsyncMock(return_value={"documents": [{
        "doc_id": "upload-id",
        "doc_name": "upload-id.txt",
        "chunks": [{"chunk_id": "chunk-1", "text": "Target is 450 psi."}],
    }]})
    monkeypatch.setattr(live_voice.neo4j_service, "get_session", lambda: nullcontext(session))
    monkeypatch.setattr(live_voice, "RAGService", lambda _: SimpleNamespace(retrieve_hybrid_context=retrieve))

    sources = await live_voice.search_documents("P-101A discharge target")

    assert sources[0]["document_name"] == "SOP-001.txt"
    assert session.run.call_args.kwargs["ids"] == ["upload-id"]


def test_live_voice_passes_microphone_audio_and_returns_grounded_turn(monkeypatch):
    microphone = b"\x00\x01" * 640
    reply = b"\x01\x02" * 480
    source = {
        "document_id": "DOC-001",
        "document_name": "SOP-001.txt",
        "chunk_id": "chunk-1",
        "snippet": "Discharge pressure target for P-101A is 450 psi.",
    }
    search = AsyncMock(return_value=[source])
    monkeypatch.setattr(live_voice, "search_documents", search)
    monkeypatch.setattr(live_voice.settings, "GOOGLE_CLOUD_PROJECT", "example-project")

    class ModelSession:
        def __init__(self):
            self.audio_received = asyncio.Event()
            self.reply_sent = False
            self.history_loaded = False

        async def send_client_content(self, *, turns, turn_complete):
            assert turn_complete is True
            assert [(turn.role, turn.parts[0].text) for turn in turns] == [
                ("user", "I'm looking at pump P-101A."),
                ("model", "I'm ready for your question about P-101A."),
            ]
            self.history_loaded = True

        async def send_realtime_input(self, *, audio):
            assert self.history_loaded
            assert audio.data == microphone
            assert audio.mime_type == "audio/pcm;rate=16000"
            self.audio_received.set()

        async def send_tool_response(self, *, function_responses):
            response, = function_responses
            assert response.id == "lookup-1"
            assert response.response == {"passages": [source]}

        async def receive(self):
            if self.reply_sent:
                yield types.LiveServerMessage(go_away=types.LiveServerGoAway(time_left="10s"))
                return
            await self.audio_received.wait()
            yield types.LiveServerMessage(tool_call=types.LiveServerToolCall(
                function_calls=[types.FunctionCall(
                    id="lookup-1",
                    name="search_maintenance_documents",
                    args={"query": "Discharge pressure for P-101A"},
                )],
            ))
            yield types.LiveServerMessage(server_content=types.LiveServerContent(
                model_turn=types.Content(parts=[types.Part.from_bytes(
                    data=reply, mime_type="audio/pcm;rate=24000"
                )]),
                input_transcription=types.Transcription(text="Discharge pressure for P-101A?"),
                output_transcription=types.Transcription(text="SOP-001 gives a target of 450 psi."),
            ))
            yield types.LiveServerMessage(server_content=types.LiveServerContent(
                output_transcription=types.Transcription(text="Unrelated text without audio."),
                turn_complete=True,
            ))
            self.reply_sent = True

    class CaptionSession:
        def __init__(self):
            self.audio_received = asyncio.Event()
            self.activity_ended = asyncio.Event()

        async def send_realtime_input(self, *, audio=None, activity_start=None, activity_end=None):
            if audio is not None:
                assert audio.data == reply
                assert audio.mime_type == "audio/pcm;rate=24000"
                self.audio_received.set()
            if activity_end is not None:
                self.activity_ended.set()

        async def receive(self):
            await self.audio_received.wait()
            yield types.LiveServerMessage(server_content=types.LiveServerContent(
                interim_input_transcription=types.Transcription(text="SOP-001 gives"),
            ))
            await self.activity_ended.wait()
            yield types.LiveServerMessage(server_content=types.LiveServerContent(
                input_transcription=types.Transcription(text="SOP-001 gives a target of 450 psi."),
            ))

    @asynccontextmanager
    async def connect(*, model, config):
        if model == live_voice.settings.GEMINI_LIVE_MODEL:
            assert config.response_modalities == [types.Modality.AUDIO]
            assert config.output_audio_transcription is None
            assert config.history_config.initial_history_in_client_content
            yield ModelSession()
        else:
            assert model == "gemini-3.5-transcribe-live"
            assert config.response_modalities == [types.Modality.TEXT]
            yield CaptionSession()

    @asynccontextmanager
    async def client_context():
        yield SimpleNamespace(live=SimpleNamespace(connect=connect))

    monkeypatch.setattr(live_voice.genai, "Client", lambda **_: SimpleNamespace(aio=client_context()))
    app = FastAPI()
    app.include_router(live_voice.router)
    with TestClient(app) as client, client.websocket_connect("/live-voice?history=1") as socket:
        socket.send_json([
            {"role": "user", "content": "I'm looking at pump P-101A."},
            {"role": "assistant", "content": "I'm ready for your question about P-101A."},
        ])
        assert socket.receive_json() == {"type": "ready"}
        socket.send_bytes(microphone)
        assert socket.receive_json() == {"type": "searching"}
        assert socket.receive_json() == {
            "type": "transcript",
            "question": "Discharge pressure for P-101A?",
        }
        assert socket.receive_bytes() == reply
        assert socket.receive_json() == {
            "type": "caption",
            "text": "SOP-001 gives",
        }
        assert socket.receive_json() == {
            "type": "caption",
            "text": "SOP-001 gives a target of 450 psi.",
        }
        assert socket.receive_json() == {
            "type": "turn",
            "question": "Discharge pressure for P-101A?",
            "answer": "SOP-001 gives a target of 450 psi.",
            "sources": [source],
            "captionUnavailable": False,
        }
        assert socket.receive_json() == {"type": "ended"}
        assert socket.receive()["code"] == 1000
    search.assert_awaited_once_with("Discharge pressure for P-101A")


def test_live_voice_ends_after_idle_even_with_silent_microphone_frames(monkeypatch):
    monkeypatch.setattr(live_voice.settings, "GOOGLE_CLOUD_PROJECT", "example-project")
    monkeypatch.setattr(live_voice, "IDLE_SECONDS", 0.1)

    class SilentSession:
        async def send_realtime_input(self, *, audio):
            assert not any(audio.data)

        async def receive(self):
            await asyncio.Future()
            yield

    @asynccontextmanager
    async def connect(**_):
        yield SilentSession()

    @asynccontextmanager
    async def client_context():
        yield SimpleNamespace(live=SimpleNamespace(connect=connect))

    monkeypatch.setattr(live_voice.genai, "Client", lambda **_: SimpleNamespace(aio=client_context()))
    app = FastAPI()
    app.include_router(live_voice.router)
    with TestClient(app) as client, client.websocket_connect("/live-voice") as socket:
        assert socket.receive_json() == {"type": "ready"}
        socket.send_bytes(bytes(1280))
        assert socket.receive_json() == {"type": "ended", "reason": "idle"}
        assert socket.receive()["code"] == 1000


@pytest.mark.asyncio
async def test_live_voice_pauses_idle_deadline_while_user_is_speaking():
    async def receive():
        for activity in (types.VoiceActivityType.ACTIVITY_START, types.VoiceActivityType.ACTIVITY_END):
            yield types.LiveServerMessage(voice_activity=types.VoiceActivity(voice_activity_type=activity))
        yield types.LiveServerMessage(go_away=types.LiveServerGoAway())

    idle = Mock()
    socket = SimpleNamespace(send_json=AsyncMock())

    await live_voice.forward_model(socket, SimpleNamespace(receive=receive), idle)

    paused, resumed = idle.reschedule.call_args_list
    assert paused.args == (None,)
    assert resumed.args[0] > asyncio.get_running_loop().time()
