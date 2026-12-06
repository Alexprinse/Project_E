import { useEffect, useRef, useState } from "react";
import { apiFetch } from "@/lib/api-client";

const MAX_RECORDING_MS = 60_000;
const RECORDING_EXTENSIONS: Record<string, string> = {
  "audio/mp4": "m4a",
  "audio/ogg": "ogg",
  "audio/webm": "webm",
};

type VoiceStatus = "idle" | "requesting" | "recording" | "transcribing";
type VoiceSession = {
  controller: AbortController;
  stop?: () => void;
};

export function useVoiceDictation(onTranscript: (text: string) => void) {
  const [status, setStatus] = useState<VoiceStatus>("idle");
  const [duration, setDuration] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const sessionRef = useRef<VoiceSession | null>(null);

  useEffect(() => () => {
    sessionRef.current?.controller.abort();
    sessionRef.current = null;
  }, []);

  function cancel() {
    sessionRef.current?.controller.abort();
    sessionRef.current = null;
    setStatus("idle");
    setDuration(0);
  }

  async function start() {
    if (sessionRef.current) return;
    setError(null);

    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setError("Voice input requires a supported browser on HTTPS or localhost.");
      return;
    }

    const controller = new AbortController();
    const { signal } = controller;
    const session: VoiceSession = { controller };
    sessionRef.current = session;
    setStatus("requesting");

    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      if (signal.aborted) return;
      cancel();
      if (err instanceof DOMException && err.name === "NotAllowedError") {
        setError("Allow microphone access in your browser to use voice input.");
      } else {
        setError("Could not access a microphone. Check that one is available and try again.");
      }
      return;
    }

    const stopTracks = () => stream.getTracks().forEach((track) => track.stop());
    if (signal.aborted) {
      stopTracks();
      return;
    }

    let recorder: MediaRecorder;
    try {
      recorder = new MediaRecorder(stream);
    } catch {
      stopTracks();
      cancel();
      setError("Could not start recording. Try again.");
      return;
    }

    const chunks: Blob[] = [];
    let clock: number | undefined;
    let limit: number | undefined;
    function releaseRecording() {
      window.clearInterval(clock);
      window.clearTimeout(limit);
      recorder.ondataavailable = null;
      recorder.onstop = null;
      recorder.onerror = null;
      stopTracks();
      if (recorder.state !== "inactive") recorder.stop();
    }

    signal.addEventListener("abort", releaseRecording, { once: true });
    recorder.ondataavailable = ({ data }) => {
      if (data.size) chunks.push(data);
    };
    recorder.onerror = () => {
      cancel();
      setError("Recording was interrupted. Try again.");
    };
    recorder.onstop = async () => {
      signal.removeEventListener("abort", releaseRecording);
      releaseRecording();

      const mimeType = (recorder.mimeType || chunks[0]?.type || "audio/webm").split(";")[0];
      const audio = new Blob(chunks, { type: mimeType });
      if (!audio.size) {
        cancel();
        setError("No audio was recorded. Try again.");
        return;
      }

      setStatus("transcribing");
      const formData = new FormData();
      const extension = RECORDING_EXTENSIONS[mimeType] ?? "audio";
      formData.append("file", audio, `recording.${extension}`);

      try {
        const { text } = await apiFetch<{ text: string }>("/api/v1/copilot/transcribe", {
          method: "POST",
          body: formData,
          signal,
        });
        if (signal.aborted) return;
        const transcript = text.trim().replace(/\s+/g, " ");
        if (transcript) {
          onTranscript(transcript);
        } else {
          setError("No speech was transcribed. Try again.");
        }
      } catch {
        if (!signal.aborted) setError("Could not transcribe the recording. Try again.");
      } finally {
        if (!signal.aborted) cancel();
      }
    };

    session.stop = () => {
      if (recorder.state === "recording") recorder.stop();
    };
    try {
      recorder.start();
    } catch {
      cancel();
      setError("Could not start recording. Try again.");
      return;
    }

    const startedAt = performance.now();
    clock = window.setInterval(() => {
      setDuration(Math.min(60, Math.floor((performance.now() - startedAt) / 1000)));
    }, 1000);
    limit = window.setTimeout(session.stop, MAX_RECORDING_MS);
    setStatus("recording");
  }

  return {
    status,
    duration,
    error,
    start,
    stop: () => sessionRef.current?.stop?.(),
    cancel,
    clearError: () => setError(null),
  };
}
