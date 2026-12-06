import asyncio
from collections.abc import Awaitable, Callable

from google import genai
from google.genai import types
from google.genai.live import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class SpokenCaptions:
    """Caption one reply from the same PCM frames that Copilot plays."""

    def __init__(self, publish: Callable[[str], Awaitable[None]]) -> None:
        self.text = ""
        self._publish = publish
        self._audio: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._finished = False

    @property
    def has_audio(self) -> bool:
        return self._task is not None

    def feed(self, pcm: bytes) -> None:
        if self._finished:
            return
        if self._task is None:
            self._task = asyncio.create_task(self._recognize())
        if not self._task.done():
            self._audio.put_nowait(pcm)

    def finish(self) -> None:
        if self._task is not None and not self._finished:
            self._finished = True
            self._audio.put_nowait(None)

    async def complete(self) -> str:
        self.finish()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except TimeoutError:
                logger.warning("Timed out finalizing live voice captions")
        return self.text

    async def cancel(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _send_audio(self, session: AsyncSession) -> None:
        await session.send_realtime_input(activity_start=types.ActivityStart())
        while (pcm := await self._audio.get()) is not None:
            await session.send_realtime_input(
                audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=24000")
            )
        await session.send_realtime_input(activity_end=types.ActivityEnd())

    async def _recognize(self) -> None:
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.TEXT],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(disabled=True),
            ),
        )
        try:
            async with genai.Client(
                enterprise=True,
                project=settings.GOOGLE_CLOUD_PROJECT,
                location=settings.GEMINI_CAPTION_LOCATION,
            ).aio as client:
                async with client.live.connect(model="gemini-3.5-transcribe-live", config=config) as session:
                    sender = asyncio.create_task(self._send_audio(session))
                    try:
                        async for message in session.receive():
                            content = message.server_content
                            if not content:
                                continue
                            transcript = content.input_transcription or content.interim_input_transcription
                            if transcript and transcript.text and transcript.text != self.text:
                                self.text = transcript.text
                                await self._publish(self.text)
                            if content.input_transcription or content.turn_complete:
                                break
                    finally:
                        sender.cancel()
                        await asyncio.gather(sender, return_exceptions=True)
        except Exception as exc:
            logger.warning("Could not transcribe the spoken reply", error=str(exc))
