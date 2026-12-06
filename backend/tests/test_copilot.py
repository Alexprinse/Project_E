import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import copilot


@pytest.fixture
def transcription_client():
    app = FastAPI()
    app.include_router(copilot.router, prefix="/api/v1/copilot")
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize(
    ("upload_type", "provider_type"),
    [
        ("audio/webm;codecs=opus", "audio/webm"),
        ("audio/mp4", "audio/m4a"),
        ("application/octet-stream", "audio/webm"),
    ],
)
def test_transcription_accepts_browser_recordings(
    transcription_client, monkeypatch, upload_type, provider_type
):
    transcribe = AsyncMock(return_value="Check pump P-101.")
    monkeypatch.setattr(copilot.ExtractionService, "transcribe_audio", transcribe)

    response = transcription_client.post(
        "/api/v1/copilot/transcribe", files={"file": ("recording", b"audio", upload_type)}
    )

    assert response.status_code == 200
    assert response.json() == {"text": "Check pump P-101."}
    transcribe.assert_awaited_once_with(b"audio", provider_type)


@pytest.mark.parametrize(
    ("content", "mime_type", "status_code"),
    [(b"", "audio/webm", 400), (b"large", "audio/webm", 413), (b"image", "image/png", 415)],
)
def test_transcription_rejects_invalid_uploads(
    transcription_client, monkeypatch, content, mime_type, status_code
):
    transcribe = AsyncMock()
    monkeypatch.setattr(copilot.ExtractionService, "transcribe_audio", transcribe)
    monkeypatch.setattr(copilot, "MAX_AUDIO_BYTES", 4)

    response = transcription_client.post(
        "/api/v1/copilot/transcribe", files={"file": ("recording", content, mime_type)}
    )

    assert response.status_code == status_code
    transcribe.assert_not_awaited()


@pytest.mark.parametrize(("error", "status_code"), [(RuntimeError, 502), (TimeoutError, 504)])
def test_transcription_handles_provider_errors(transcription_client, monkeypatch, error, status_code):
    transcribe = AsyncMock(side_effect=error("provider diagnostic"))
    monkeypatch.setattr(copilot.ExtractionService, "transcribe_audio", transcribe)

    response = transcription_client.post(
        "/api/v1/copilot/transcribe", files={"file": ("recording", b"audio", "audio/webm")}
    )

    assert response.status_code == status_code
    assert "provider diagnostic" not in response.text


def test_copilot_streaming_integration(client: TestClient, mock_neo4j_session: MagicMock):
    """Integration test verifying that the Copilot API serves SSE data streams,

    incorporates citations, and evaluates confidence scores.
    """
    payload = {
        "query": "What is the normal discharge pressure for Pump P-101?",
        "conversation_id": "integration-test-conv-1"
    }
    
    # Fire query post request to the copilot endpoint
    response = client.post("/api/v1/copilot/query", json=payload)
    
    assert response.status_code == 200
    assert "text/event-stream" in response.headers["content-type"].lower()
    
    # Split response stream chunks by line breaks to inspect SSE events
    lines = response.content.decode("utf-8").split("\n")
    
    done_data = None
    status_events = []
    token_events = []
    
    for idx, line in enumerate(lines):
        if line.startswith("event: status"):
            data_line = lines[idx + 1]
            if data_line.startswith("data:"):
                status_events.append(json.loads(data_line[5:].strip()))
        elif line.startswith("event: token"):
            data_line = lines[idx + 1]
            if data_line.startswith("data:"):
                token_events.append(json.loads(data_line[5:].strip()))
        elif line.startswith("event: done"):
            data_line = lines[idx + 1]
            if data_line.startswith("data:"):
                done_data = json.loads(data_line[5:].strip())

    # Assert status milestones were emitted
    assert len(status_events) > 0
    # Assert token fragments were emitted
    assert len(token_events) > 0
    
    # Assert final structured done payload schema
    assert done_data is not None
    assert "answer" in done_data
    assert "citations" in done_data
    assert "confidence" in done_data
    assert done_data["conversation_id"] == "integration-test-conv-1"
    
    # Assert citations point back to our ingested document schemas
    assert len(done_data["citations"]) > 0
    citation = done_data["citations"][0]
    assert citation["document_id"] == "DOC-TEST-01"
    assert "manual.txt" in citation["document_name"]
