// Listening (M11): the visitor's voice into words, by one of three engines.
// - device: the browser's own recogniser, run on the device (Chrome 139 and later, desktop), so no audio leaves it;
// - service: the speech service, over a socket of its own that our gateway signs, with the microphone captured here;
// - browser: the browser's own recogniser on its maker's servers, where the widget allows it.
import type { ApiError, ListenLink, VoiceLanguage } from "@ucp/protocol/v1";

import { type Api, Failure } from "../chat/api";
// A file of our own, never inlined as a data: address, which the chat's content policy would refuse to run.
import WORKLET from "./capture.worklet.js?url&no-inline";
import { Endpointer } from "./endpoint";
import { frame, unframe } from "./eventstream";

export type Engine = "device" | "service" | "browser";

/** Why listening stopped short, in the words the chat shows. */
export class VoiceProblem extends Error {
  constructor(readonly kind: "denied" | "no-microphone" | "unavailable" | "busy" | "ended" | "lost") {
    super(kind);
  }
}

export type Listening = {
  /** Everything heard, once the visitor stops (it may be empty). */
  result: Promise<string>;
  /** Stop listening now and keep what was heard. */
  finish(): void;
  /** Stop listening and keep nothing. */
  cancel(): void;
};

type Options = { language: VoiceLanguage; onText: (text: string) => void; onLevel?: (level: number) => void };

// The browser's recogniser, where there is one (Chrome, Edge and Safari; prefixed in some).
type Results = ArrayLike<ArrayLike<{ transcript: string }>>;
type Recognition = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  processLocally?: boolean;
  onresult: ((event: { results: Results }) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
};
type Recognizer = (new () => Recognition) & {
  available?: (options: { langs: string[]; processLocally: boolean }) => Promise<string>;
};

const recognizer = (): Recognizer | undefined => {
  const found = globalThis as { SpeechRecognition?: Recognizer; webkitSpeechRecognition?: Recognizer };
  return found.SpeechRecognition ?? found.webkitSpeechRecognition;
};

export const hasRecognizer = () => Boolean(recognizer());

/** Whether the browser can recognise this language on the device now, with nothing to download. */
export async function onDevice(language: VoiceLanguage): Promise<boolean> {
  const Found = recognizer();
  if (!Found?.available) return false;
  try {
    return (await Found.available({ langs: [language], processLocally: true })) === "available";
  } catch {
    return false;
  }
}

export function listenInBrowser(options: Options & { local: boolean }): Listening {
  const Found = recognizer();
  if (!Found) return failed(new VoiceProblem("unavailable"));
  const recognition = new Found();
  recognition.lang = options.language;
  recognition.interimResults = true;
  recognition.continuous = false; // it stops by itself when the visitor stops speaking
  if (options.local) recognition.processLocally = true;
  let heard = "";
  let problem: VoiceProblem | null = null;
  const result = new Promise<string>((resolve, reject) => {
    recognition.onresult = (event) => {
      heard = Array.from(event.results, (alternatives) => alternatives[0]?.transcript ?? "").join("").trim();
      options.onText(heard);
    };
    recognition.onerror = (event) => {
      const kinds: Record<string, VoiceProblem["kind"]> = { "not-allowed": "denied", "audio-capture": "no-microphone" };
      if (event.error !== "no-speech" && event.error !== "aborted") problem = new VoiceProblem(kinds[event.error] ?? "unavailable");
    };
    recognition.onend = () => (problem ? reject(problem) : resolve(heard));
  });
  try {
    recognition.start();
  } catch {
    return failed(new VoiceProblem("unavailable"));
  }
  return { result, finish: () => recognition.stop(), cancel: () => recognition.abort() };
}

const loaded = new WeakSet<AudioContext>();

/** The microphone, 16 kHz PCM in 100 ms frames with their loudness, until the returned function stops it. */
async function capture(context: AudioContext, onFrame: (pcm: ArrayBuffer, level: number) => void, onLost: () => void) {
  if (!navigator.mediaDevices?.getUserMedia) throw new VoiceProblem("no-microphone");
  let stream: MediaStream;
  try {
    const audio = { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true };
    stream = await navigator.mediaDevices.getUserMedia({ audio });
  } catch (error) {
    const name = (error as Error).name;
    throw new VoiceProblem(name === "NotAllowedError" || name === "SecurityError" ? "denied" : "no-microphone");
  }
  try {
    if (!loaded.has(context)) {
      await context.audioWorklet.addModule(WORKLET);
      loaded.add(context);
    }
    await context.resume();
    const source = context.createMediaStreamSource(stream);
    const node = new AudioWorkletNode(context, "ucp-capture");
    const silent = context.createGain();
    silent.gain.value = 0; // pulled through to the output, so it runs, but never heard
    node.port.onmessage = (event: MessageEvent<{ pcm: ArrayBuffer; level: number }>) => onFrame(event.data.pcm, event.data.level);
    source.connect(node).connect(silent).connect(context.destination);
    stream.getAudioTracks()[0]?.addEventListener("ended", onLost); // the permission withdrawn, or the device gone
    return () => {
      node.port.onmessage = null;
      source.disconnect();
      node.disconnect();
      silent.disconnect();
      stream.getTracks().forEach((track) => track.stop());
    };
  } catch (error) {
    stream.getTracks().forEach((track) => track.stop());
    throw error instanceof VoiceProblem ? error : new VoiceProblem("unavailable");
  }
}

const KINDS: Partial<Record<ApiError["code"], VoiceProblem["kind"]>> = { rate_limited: "busy", session_expired: "ended" };
const AUDIO = { ":content-type": "application/octet-stream", ":event-type": "AudioEvent", ":message-type": "event" };
const HEARD_CHARACTERS = 4000; // as long as a question may be
const EARLY_FRAMES = 200; // the 20 seconds of audio kept while the socket opens: a whole short question

type Result = { Alternatives?: { Transcript?: string }[]; IsPartial?: boolean };

/** Hears one utterance at the speech service (docs/lambda-plan.md, 3.2): the gateway signs the socket's address, the
 *  audio goes there in AWS's event-stream frames, and what was heard comes back the same way. The microphone starts
 *  first: the service gives up on a socket that stays silent, and a visitor may take their time over the browser's
 *  prompt. The socket can take many seconds to open after a quiet spell, so what is said meanwhile is kept and sent
 *  when it does, even if the visitor has finished speaking by then. */
export function listenWithService(api: Api, context: AudioContext, options: Options): Listening {
  let socket: WebSocket | null = null;
  let stopCapture = () => {};
  let finished = false; // the visitor has stopped speaking: no more is captured
  let cancelled = false; // and wants none of it kept
  let lost = false;
  let early: ArrayBuffer[] | null = []; // captured before the socket opened, oldest first; null once they are sent
  const endpoint = new Endpointer();

  const finish = () => {
    if (finished) return;
    finished = true;
    stopCapture();
    // An empty audio event ends the stream: the service sends its last words, then closes the socket. Before the
    // socket has opened, it follows the frames kept until then.
    if (socket?.readyState === WebSocket.OPEN) socket.send(frame(AUDIO, new Uint8Array()));
  };
  // Nothing to send or to wait for: cancelled, the microphone gone, or stopped before anything was said.
  const nothing = () => cancelled || lost || (finished && !endpoint.spoke);

  const result = (async () => {
    stopCapture = await capture(
      context,
      (pcm, level) => {
        options.onLevel?.(level);
        if (finished) return;
        if (!early) {
          if (socket?.readyState === WebSocket.OPEN) socket.send(frame(AUDIO, new Uint8Array(pcm)));
        } else if (early.push(pcm) > EARLY_FRAMES) early.shift();
        if (endpoint.push(level, 100)) finish();
      },
      () => {
        lost = true;
        finish();
      },
    );
    try {
      if (nothing()) return ""; // stopped while the microphone was starting: no link is asked for
      let link: ListenLink;
      try {
        link = await api.listen(options.language);
      } catch (failure) {
        const code = failure instanceof Failure ? failure.error?.code : undefined;
        throw new VoiceProblem((code && KINDS[code]) || "unavailable");
      }
      if (nothing()) return "";
      const open = (socket = new WebSocket(link.url));
      open.binaryType = "arraybuffer";
      await new Promise<void>((opened, refused) => {
        open.onopen = () => opened();
        open.onerror = () => (nothing() ? opened() : refused(new VoiceProblem("unavailable")));
      });
      if (nothing()) return "";
      for (const pcm of early ?? []) open.send(frame(AUDIO, new Uint8Array(pcm)));
      early = null;
      if (finished) open.send(frame(AUDIO, new Uint8Array())); // the visitor had already finished: that was all of it
      return await new Promise<string>((resolve, reject) => {
        const done: string[] = []; // the finished stretches of speech, in the order they came
        let partial = ""; // the stretch still being spoken
        let last = "";
        open.onmessage = (event: MessageEvent<ArrayBuffer>) => {
          try {
            const { headers, payload } = unframe(new Uint8Array(event.data));
            if (headers[":message-type"] === "exception") {
              return reject(new VoiceProblem(headers[":exception-type"] === "LimitExceededException" ? "busy" : "unavailable"));
            }
            if (headers[":event-type"] !== "TranscriptEvent") return;
            const results: Result[] = JSON.parse(new TextDecoder().decode(payload)).Transcript?.Results ?? [];
            for (const { Alternatives, IsPartial } of results) {
              const words = Alternatives?.[0]?.Transcript ?? "";
              if (IsPartial) partial = words;
              else {
                done.push(words);
                partial = "";
              }
            }
          } catch {
            return reject(new VoiceProblem("unavailable")); // not a frame, or not what the service sends
          }
          const text = [...done, partial].filter(Boolean).join(" ").trim().slice(0, HEARD_CHARACTERS);
          if (text !== last) options.onText((last = text));
        };
        open.onclose = () => resolve(last);
      });
    } finally {
      stopCapture(); // however it ended, the microphone and the socket are let go
      socket?.close();
    }
  })().then((heard) => {
    if (lost) throw new VoiceProblem("lost"); // whether or not the socket had opened by then
    return cancelled ? "" : heard;
  });

  return {
    result,
    finish,
    cancel() {
      cancelled = finished = true;
      stopCapture();
      socket?.close();
    },
  };
}

function failed(problem: VoiceProblem): Listening {
  return { result: Promise.reject(problem), finish() {}, cancel() {} };
}
