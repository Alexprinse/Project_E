import { useEffect, useRef, useState } from "react";
import type { Citation } from "@/lib/api";
import { env } from "@/lib/env";
import type { Message } from "./use-streaming-chat";

type LiveTurn = { question: string; answer: string; sources: Citation[]; captionUnavailable?: boolean };
type LiveTranscript = Pick<LiveTurn, "question" | "answer">;
type LiveEvent =
  | ({ type: "turn" } & LiveTurn)
  | { type: "transcript"; question: string }
  | { type: "caption"; text: string }
  | { type: "error"; message: string }
  | { type: "ended"; reason?: "idle" }
  | { type: "ready" | "interrupted" | "searching" };
type LiveStatus = "idle" | "connecting" | "listening" | "searching" | "speaking";
const EMPTY_TRANSCRIPT: LiveTranscript = { question: "", answer: "" };

export function useLiveVoice(onTurn: (turn: LiveTurn) => void) {
  const [status, setStatus] = useState<LiveStatus>("idle");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [transcript, setTranscript] = useState(EMPTY_TRANSCRIPT);
  const cleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => () => cleanupRef.current?.(), []);

  function stop() {
    cleanupRef.current?.();
    setStatus("idle");
    setTranscript(EMPTY_TRANSCRIPT);
  }

  async function start(previousMessages: Message[]) {
    if (cleanupRef.current) return;
    setError(null);
    setNotice("");
    const history = previousMessages
      .filter((message) => !message.image_url && !message.is_identification && message.content.trim())
      .slice(-10)
      .map(({ role, content }) => ({ role, content: Array.from(content.trim()).slice(0, 4000).join("") }));
    if (!navigator.mediaDevices?.getUserMedia || typeof AudioContext === "undefined") {
      setError("Live voice needs a supported browser on HTTPS or localhost.");
      return;
    }

    let context: AudioContext;
    try {
      context = new AudioContext({ sampleRate: 16_000 });
    } catch {
      setError("This browser could not start the audio session.");
      return;
    }

    let stream: MediaStream | undefined;
    let socket: WebSocket | undefined;
    let worklet: AudioWorkletNode | undefined;
    let connectionTimer: number | undefined;
    let stopped = false;
    let nextAudioTime = 0;
    const playing = new Set<AudioBufferSourceNode>();

    function clearAudio() {
      playing.forEach((source) => source.stop());
      playing.clear();
      nextAudioTime = 0;
    }

    cleanupRef.current = () => {
      stopped = true;
      cleanupRef.current = null;
      window.clearTimeout(connectionTimer);
      worklet?.port.close();
      stream?.getTracks().forEach((track) => track.stop());
      if (socket && socket.readyState < WebSocket.CLOSING) socket.close();
      clearAudio();
      void context.close();
    };
    setStatus("connecting");

    function fail(message: string) {
      if (stopped) return;
      stop();
      setError(message);
    }

    try {
      await context.resume();
      if (stopped) return;
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
      if (stopped) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      await context.audioWorklet.addModule("/live-voice-pcm.js");
      if (stopped) return;

      const microphone = context.createMediaStreamSource(stream);
      worklet = new AudioWorkletNode(context, "live-voice-pcm");
      const url = new URL(`${env.NEXT_PUBLIC_API_URL}/api/v1/copilot/live-voice`, window.location.origin);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      if (history.length) url.searchParams.set("history", "1");
      socket = new WebSocket(url);
      const connection = socket;
      const processor = worklet;
      connection.binaryType = "arraybuffer";
      connectionTimer = window.setTimeout(() => fail("The live voice connection timed out."), 20_000);
      connection.onopen = () => {
        if (!stopped && history.length) connection.send(JSON.stringify(history));
      };

      processor.port.onmessage = ({ data }: MessageEvent<ArrayBuffer>) => {
        if (connection.readyState !== WebSocket.OPEN) return;
        if (connection.bufferedAmount > 64_000) {
          fail("The network could not keep up with the microphone.");
          return;
        }
        connection.send(data);
      };
      connection.onclose = () => fail("The live voice connection ended. Start a new session to continue.");
      connection.onerror = () => fail("Could not reach the live voice server.");
      connection.onmessage = ({ data }: MessageEvent<string | ArrayBuffer>) => {
        if (stopped) return;
        if (data instanceof ArrayBuffer) {
          const pcm = new DataView(data);
          const audio = context.createBuffer(1, Math.floor(pcm.byteLength / 2), 24_000);
          const samples = audio.getChannelData(0);
          for (let index = 0; index < samples.length; index++) {
            samples[index] = pcm.getInt16(index * 2, true) / 32768;
          }
          const source = context.createBufferSource();
          source.buffer = audio;
          source.connect(context.destination);
          playing.add(source);
          source.onended = () => {
            playing.delete(source);
            if (!stopped && playing.size === 0) {
              setStatus((current) => current === "speaking" ? "listening" : current);
            }
          };
          nextAudioTime = Math.max(nextAudioTime, context.currentTime + 0.02);
          source.start(nextAudioTime);
          nextAudioTime += audio.duration;
          setStatus("speaking");
          return;
        }

        const event = JSON.parse(data) as LiveEvent;
        switch (event.type) {
          case "ready":
            window.clearTimeout(connectionTimer);
            microphone.connect(processor);
            processor.connect(context.destination);
            setStatus("listening");
            break;
          case "searching":
            setStatus("searching");
            break;
          case "interrupted":
            clearAudio();
            setTranscript(EMPTY_TRANSCRIPT);
            setStatus("listening");
            break;
          case "transcript":
            setTranscript((current) => ({
              ...current,
              question: current.question + event.question,
            }));
            break;
          case "caption":
            setTranscript((current) => ({ ...current, answer: event.text }));
            break;
          case "turn":
            onTurn(event);
            setTranscript(EMPTY_TRANSCRIPT);
            if (playing.size === 0) setStatus("listening");
            break;
          case "ended":
            stop();
            if (event.reason === "idle") setNotice("Live voice ended after 15 seconds of inactivity.");
            break;
          case "error":
            fail(event.message);
            break;
        }
      };
    } catch (err) {
      fail(err instanceof DOMException && err.name === "NotAllowedError"
        ? "Allow microphone access to use live voice."
        : "Could not start live voice in this browser.");
    }
  }

  return { status, error, notice, transcript, start, stop };
}
