import { afterEach, expect, test, vi } from "vitest";

import { readConfig } from "../../src/App";
import { type Api, Failure } from "../../src/chat/api";
import { Endpointer } from "../../src/voice/endpoint";
import { frame } from "../../src/voice/eventstream";
import { listenWithService } from "../../src/voice/listen";
import { Player, type Playing } from "../../src/voice/player";
import { firstLanguage } from "../../src/voice/start";

afterEach(() => vi.unstubAllGlobals());

test("the first language is the visitor's last choice, else their browser's, else the widget's default", () => {
  const offered = ["en-GB", "en-US", "hi-IN"] as const;
  expect(firstLanguage([...offered], ["fr-FR"], null)).toBe("en-GB");
  expect(firstLanguage([...offered], ["hi-IN", "en-US"], null)).toBe("hi-IN");
  expect(firstLanguage([...offered], ["en-us"], null)).toBe("en-US"); // exactly, whatever the case
  expect(firstLanguage([...offered], ["en-AU"], null)).toBe("en-GB"); // the same language in another region
  expect(firstLanguage([...offered], ["en-US"], "hi-IN")).toBe("hi-IN");
  expect(firstLanguage([...offered], ["en-US"], "fr-FR")).toBe("en-US"); // a remembered choice no longer offered
});

test("listening ends 0.8 s after speech, or after 8 s of none, or at the 60 s the gateway takes", () => {
  const ended = (levels: number[], endpointer = new Endpointer()) => levels.findIndex((level) => endpointer.push(level, 100));
  const quiet = (n: number) => Array<number>(n).fill(0.003);
  const loud = (n: number) => Array<number>(n).fill(0.2);
  expect(ended([...quiet(3), ...loud(10), ...quiet(20)])).toBe(3 + 10 + 7); // the 8th quiet frame: 800 ms
  expect(ended([...loud(10), ...quiet(5), ...loud(5), ...quiet(20)])).toBe(10 + 5 + 5 + 7); // a pause is not the end
  expect(ended(quiet(100))).toBe(79); // nothing said in 8 s
  expect(ended([...loud(1), ...quiet(100)])).toBe(79); // a click is not speech: still nothing said in 8 s
  expect(ended(loud(700))).toBe(599);
});

test("a widget's voice settings are read as the loader reads its own: anything wrong means no voice", () => {
  expect(readConfig({ voice_enabled: true, voice_languages: ["hi-IN", "xx-XX" as never, "hi-IN"] }).voice).toEqual({
    languages: ["hi-IN"],
    browser: "on_device",
  });
  expect(readConfig({ voice_enabled: true, voice_languages: ["en-GB"], browser_speech: "allowed" }).voice?.browser).toBe("allowed");
  expect(readConfig({ voice_enabled: true, voice_languages: [] as never }).voice).toBeNull();
  expect(readConfig({ voice_enabled: "yes" as never, voice_languages: ["en-GB"] }).voice).toBeNull();
  expect(readConfig({}).voice).toBeNull();
});

/** Web Audio and the browser's voice, as far as the player uses them, each clip lasting until the test ends it. */
function stage() {
  const ends: (() => void)[] = [];
  const said: string[] = [];
  const context = {
    decodeAudioData: vi.fn(async () => ({})),
    createBufferSource: () => {
      const source = { buffer: null, onended: null as null | (() => void), connect: vi.fn(), stop: vi.fn(), start: () => ends.push(() => source.onended?.()) };
      return source;
    },
    destination: {},
    suspend: vi.fn(async () => {}),
    resume: vi.fn(async () => {}),
  } as unknown as AudioContext;
  const synthesis = {
    speak: (utterance: SpeechSynthesisUtterance) => {
      said.push(utterance.text);
      ends.push(() => utterance.onend?.(new Event("end") as SpeechSynthesisEvent));
    },
    cancel: vi.fn(),
    pause: vi.fn(),
    resume: vi.fn(),
    getVoices: () => [{ lang: "en-GB", name: "British" }] as SpeechSynthesisVoice[],
  };
  return { context, synthesis, said, next: async () => { ends.shift()?.(); await new Promise((done) => setTimeout(done, 0)); } };
}

test("the player reads pieces in order: clips through Web Audio, pieces without audio in the browser's voice", async () => {
  vi.stubGlobal("SpeechSynthesisUtterance", class { lang = ""; voice = null; onend: (() => void) | null = null; onerror = null; constructor(readonly text: string) {} });
  const { context, synthesis, said, next } = stage();
  const states: Playing[] = [];
  const player = new Player(context, "en-GB", (state) => states.push(state), synthesis);
  player.push({ text: "First.", audio: "UklGRg==" });
  player.push({ text: "Second.", audio: null });
  await new Promise((done) => setTimeout(done, 0));
  expect(states).toEqual(["speaking"]);
  expect(said).toEqual([]); // the clip plays first
  await next();
  expect(said).toEqual(["Second."]);
  player.pause();
  expect(synthesis.pause).toHaveBeenCalled();
  expect(context.suspend).toHaveBeenCalled();
  player.resume();
  await next();
  expect(states).toEqual(["speaking", "paused", "speaking", "idle"]);

  player.push({ text: "Third.", audio: null });
  await new Promise((done) => setTimeout(done, 0));
  player.stop();
  player.push({ text: "Never read.", audio: null });
  expect(synthesis.cancel).toHaveBeenCalled();
  expect(said).toEqual(["Second.", "Third."]);
  expect(player.state).toBe("idle");
  vi.unstubAllGlobals();
});

// Listening with the speech service (docs/lambda-plan.md, 3.2): the microphone first, then the gateway gives the
// socket's address, and the chat speaks to the service itself, in AWS's event-stream frames.

const LINK = { url: "wss://speech.example/stream-transcription-websocket?X-Amz-Signature=abc", expires_in: 60 };
const settle = () => new Promise((done) => setTimeout(done, 0));
const hex = (bytes: Uint8Array) => Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
const AUDIO = { ":content-type": "application/octet-stream", ":event-type": "AudioEvent", ":message-type": "event" };
// The frames the gateway's own test holds: audio 01 02, and the empty audio event that ends a stream.
const SOUND =
  "0000006a00000058d31069430d3a636f6e74656e742d747970650700186170706c69636174696f6e2f6f637465742d73747265616d" +
  "0b3a6576656e742d7479706507000a417564696f4576656e740d3a6d6573736167652d747970650700056576656e740102bbc05c18";
const END =
  "0000006800000058a9d03a230d3a636f6e74656e742d747970650700186170706c69636174696f6e2f6f637465742d73747265616d" +
  "0b3a6576656e742d7479706507000a417564696f4576656e740d3a6d6573736167652d747970650700056576656e745cc64095";
const sound = (n: number) => hex(frame(AUDIO, Uint8Array.of(n))); // one frame of audio, told apart by its one byte

/** The speech service's socket, as far as listening uses it; the methods after close() are the service's side. */
class Socket {
  static readonly OPEN = 1;
  static opened: Socket[] = [];
  readyState = 0;
  binaryType = "";
  sent: string[] = [];
  onopen?: () => void;
  onerror?: () => void;
  onmessage?: (event: { data: ArrayBuffer }) => void;
  onclose?: () => void;
  constructor(readonly url: string) {
    Socket.opened.push(this);
  }
  send(data: Uint8Array) {
    this.sent.push(hex(data));
  }
  close() {
    this.readyState = 3;
    this.onclose?.();
  }
  accept() {
    this.readyState = Socket.OPEN;
    this.onopen?.();
  }
  say(headers: Record<string, string>, payload: object | string) {
    const body = new TextEncoder().encode(typeof payload === "string" ? payload : JSON.stringify(payload));
    this.onmessage?.({ data: frame(headers, body).buffer });
  }
  hear(...results: [words: string, partial: boolean][]) {
    const event = { ":content-type": "application/json", ":event-type": "TranscriptEvent", ":message-type": "event" };
    const Results = results.map(([words, IsPartial]) => ({ Alternatives: [{ Transcript: words }], IsPartial }));
    this.say(event, { Transcript: { Results } });
  }
  refuse(kind: string) {
    this.say({ ":content-type": "application/json", ":exception-type": kind, ":message-type": "exception" }, { Message: "AWS's words" });
  }
}

/** A microphone, Web Audio and the speech service, as far as listening uses them. `speak` is one 100 ms frame.
 *  `microphone` is the browser's answer to being asked for one: the stream it is handed, by default. */
function studio(link: () => Promise<typeof LINK> = async () => LINK, microphone = async (stream: object): Promise<object> => stream) {
  Socket.opened = [];
  const track = { stop: vi.fn(), unplug: () => {}, addEventListener: (_: string, ended: () => void) => void (track.unplug = ended) };
  const stream = { getAudioTracks: () => [track], getTracks: () => [track] };
  const port: { onmessage: ((event: { data: { pcm: ArrayBuffer; level: number } }) => void) | null } = { onmessage: null };
  const piece = { connect: (next: unknown) => next, disconnect: () => {}, gain: { value: 1 }, port };
  const context = {
    audioWorklet: { addModule: async () => {} },
    resume: async () => {},
    createMediaStreamSource: () => piece,
    createGain: () => piece,
    destination: {},
  } as unknown as AudioContext;
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("AudioWorkletNode", class { constructor() { return piece; } });
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: () => microphone(stream) } });
  const api = { listen: vi.fn(link) };
  const heard: string[] = [];
  const listening = listenWithService(api as unknown as Api, context, { language: "en-GB", onText: (text) => heard.push(text) });
  const speak = (level = 0.2, pcm = Uint8Array.of(1, 2)) => port.onmessage?.({ data: { pcm: pcm.buffer, level } });
  /** The socket once the microphone is open and the service has accepted it. */
  const connected = async () => {
    await settle();
    const socket = Socket.opened[0]!;
    socket.accept();
    await settle();
    return socket;
  };
  return { api, listening, heard, speak, track, connected };
}

test("the speech service hears through a socket of its own: audio in frames, an empty frame to end, the words as they come", async () => {
  const { api, listening, heard, speak, track, connected } = studio();
  const socket = await connected();
  expect(api.listen).toHaveBeenCalledWith("en-GB");
  expect([Socket.opened.length, socket.url, socket.binaryType]).toEqual([1, LINK.url, "arraybuffer"]);

  speak();
  expect(socket.sent).toEqual([SOUND]);
  socket.hear(["When", true]);
  socket.hear(["When does", true]);
  socket.hear(["When does", true]); // nothing new: not reported again
  socket.hear(); // an event with no results, as the service sends between stretches of speech
  socket.hear(["When does the library open?", false]);
  socket.hear(["and", true]);
  expect(heard).toEqual(["When", "When does", "When does the library open?", "When does the library open? and"]);

  listening.finish();
  listening.finish();
  speak();
  expect(socket.sent).toEqual([SOUND, END]); // ended once, and no audio after it
  expect(track.stop).toHaveBeenCalled(); // the microphone is let go at once
  socket.hear(["And when does it close?", false]); // the service's last words, then it closes
  socket.close();
  expect(await listening.result).toBe("When does the library open? And when does it close?");
  expect(heard).toHaveLength(5);
});

test("listening ends itself when the visitor stops speaking, and what was heard is cut to a question's length", async () => {
  const { listening, speak, connected } = studio();
  const socket = await connected();

  for (let frames = 0; frames < 10; frames++) speak(0.2);
  for (let frames = 0; frames < 8; frames++) speak(0.003); // 0.8 s of quiet after speech
  expect(socket.sent).toHaveLength(19);
  expect(socket.sent[18]).toBe(END);
  socket.hear(["a".repeat(3000), false], ["b".repeat(3000), false]);
  socket.close();
  expect(await listening.result).toBe(`${"a".repeat(3000)} ${"b".repeat(999)}`);
});

test("the speech service's refusals, and frames that are not its own, are problems the chat has words for", async () => {
  // Each ends with the problem, the microphone let go and the socket closed.
  const after = async (act: (socket: Socket) => void) => {
    const { listening, connected, track } = studio();
    const socket = await connected();
    act(socket);
    const problem = await listening.result.catch((found: Error) => found.message);
    return [problem, track.stop.mock.calls.length > 0, socket.readyState];
  };
  expect(await after((socket) => socket.refuse("LimitExceededException"))).toEqual(["busy", true, 3]);
  expect(await after((socket) => socket.refuse("BadRequestException"))).toEqual(["unavailable", true, 3]);
  expect(await after((socket) => socket.onmessage?.({ data: Uint8Array.of(0, 0, 0, 16, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8).buffer }))).toEqual(["unavailable", true, 3]);
  expect(await after((socket) => socket.say({ ":event-type": "TranscriptEvent", ":message-type": "event" }, "not JSON"))).toEqual(["unavailable", true, 3]);

  // A link the gateway refuses: no socket is opened, and the microphone, already open, is let go.
  const refused = async (failure: Failure) => {
    const { listening, track } = studio(async () => Promise.reject(failure));
    const problem = await listening.result.catch((found: Error) => found.message);
    return [problem, Socket.opened.length, track.stop.mock.calls.length > 0];
  };
  const error = (code: string) => ({ code, message: "gateway words", retryable: false, retry_after: null, reference: "r_1" }) as Failure["error"];
  expect(await refused(new Failure(429, error("rate_limited")))).toEqual(["busy", 0, true]);
  expect(await refused(new Failure(401, error("session_expired")))).toEqual(["ended", 0, true]);
  expect(await refused(new Failure(403, error("forbidden")))).toEqual(["unavailable", 0, true]);
  expect(await refused(new Failure(503, error("assistant_unavailable")))).toEqual(["unavailable", 0, true]);
  expect(await refused(new Failure(0, null))).toEqual(["unavailable", 0, true]);

  const { listening, track } = studio();
  await settle();
  Socket.opened[0]!.onerror?.(); // the service turned the socket away
  expect(await listening.result.catch((problem: Error) => problem.message)).toBe("unavailable");
  expect(track.stop).toHaveBeenCalled();
});

test("the microphone comes first: refused or missing, no link is asked for, and none while its prompt is up", async () => {
  const without = async (name: string) => {
    const { api, listening } = studio(undefined, async () => Promise.reject(new DOMException("refused", name)));
    const problem = await listening.result.catch((found: Error) => found.message);
    return [problem, api.listen.mock.calls.length, Socket.opened.length];
  };
  expect(await without("NotAllowedError")).toEqual(["denied", 0, 0]);
  expect(await without("NotFoundError")).toEqual(["no-microphone", 0, 0]);

  let allow = () => {};
  const prompt = (stream: object) => new Promise<object>((answer) => (allow = () => answer(stream)));
  const asked = studio(undefined, prompt);
  await settle();
  expect([asked.api.listen.mock.calls.length, Socket.opened.length]).toEqual([0, 0]); // however long the visitor takes
  allow();
  const socket = await asked.connected();
  expect(asked.api.listen).toHaveBeenCalledTimes(1);
  asked.speak();
  expect(socket.sent).toEqual([SOUND]);

  const stopped = studio(undefined, prompt); // stopped at the prompt, then allowed: nothing was heard or asked for
  await settle();
  stopped.listening.finish();
  allow();
  expect(await stopped.listening.result).toBe("");
  expect([stopped.api.listen.mock.calls.length, Socket.opened.length]).toEqual([0, 0]);
  expect(stopped.track.stop).toHaveBeenCalled();
});

test("words spoken while the socket opens are sent in order as soon as it does: the last twenty seconds of them", async () => {
  const { speak, connected } = studio();
  await settle(); // the microphone is open, the socket is still opening
  for (let n = 0; n < 205; n++) speak(0.2, Uint8Array.of(n));
  expect(Socket.opened[0]!.sent).toEqual([]);

  const socket = await connected();
  expect(socket.sent).toEqual(Array.from({ length: 200 }, (_, n) => sound(n + 5))); // the first half second is dropped
  speak(0.2, Uint8Array.of(205));
  expect(socket.sent.slice(200)).toEqual([sound(205)]); // and what follows goes at once, after them
});

test("a question finished before the socket opens is still heard: its frames, then the ending frame, once it opens", async () => {
  const heardLate = async (stop: (early: ReturnType<typeof studio>) => void) => {
    const early = studio();
    await settle(); // the microphone is open; the socket, after a quiet spell, is many seconds away
    for (let n = 0; n < 3; n++) early.speak(0.2, Uint8Array.of(n));
    stop(early);
    expect(early.track.stop).toHaveBeenCalled(); // the microphone is let go as soon as the visitor has finished
    const socket = await early.connected();
    const sent = [...socket.sent];
    socket.hear(["When does the library open?", false]);
    socket.close();
    return [await early.listening.result, early.heard, sent];
  };
  const question = "When does the library open?";

  // The visitor pressed Done.
  expect(await heardLate((early) => early.listening.finish())).toEqual([question, [question], [sound(0), sound(1), sound(2), END]]);
  // The visitor stopped speaking: 0.8 s of quiet, all of it kept too.
  const quiet = Array.from({ length: 8 }, (_, n) => 100 + n);
  expect(await heardLate((early) => quiet.forEach((n) => early.speak(0.003, Uint8Array.of(n))))).toEqual([
    question,
    [question],
    [sound(0), sound(1), sound(2), ...quiet.map(sound), END],
  ]);
});

test("a cancel before the socket opens discards what was said and leaves nothing open", async () => {
  const opening = studio();
  await settle();
  for (let n = 0; n < 3; n++) opening.speak();
  opening.listening.cancel();
  const pending = Socket.opened[0]!;
  expect([pending.readyState, opening.track.stop.mock.calls.length > 0]).toEqual([3, true]); // closed and let go at once
  pending.onerror?.(); // as a browser reports a socket closed before it opened
  expect(await opening.listening.result).toBe("");
  expect(pending.sent).toEqual([]);

  const changed = studio(); // Done, then a change of mind
  await settle();
  for (let n = 0; n < 3; n++) changed.speak();
  changed.listening.finish();
  changed.listening.cancel();
  Socket.opened[0]!.accept();
  expect(await changed.listening.result).toBe("");
  expect(Socket.opened[0]!.sent).toEqual([]);

  let give = () => {};
  const waiting = studio(() => new Promise<typeof LINK>((answer) => (give = () => answer(LINK)))); // the link is on its way
  await settle();
  for (let n = 0; n < 3; n++) waiting.speak();
  waiting.listening.cancel();
  give();
  expect(await waiting.listening.result).toBe("");
  expect([Socket.opened.length, waiting.track.stop.mock.calls.length > 0]).toEqual([0, true]); // its address is never opened
});

test("silence before the socket opens asks the speech service for nothing", async () => {
  const silent = (early: ReturnType<typeof studio>) => {
    for (let frames = 0; frames < 80; frames++) early.speak(0.003); // nothing said in 8 seconds
  };

  const opening = studio(); // the socket is opening: it is closed, with nothing sent
  await settle();
  silent(opening);
  Socket.opened[0]!.accept();
  expect(await opening.listening.result).toBe("");
  expect([Socket.opened[0]!.sent, Socket.opened[0]!.readyState]).toEqual([[], 3]);

  let give = () => {};
  const waiting = studio(() => new Promise<typeof LINK>((answer) => (give = () => answer(LINK)))); // the link is on its way
  await settle();
  silent(waiting);
  give();
  expect(await waiting.listening.result).toBe("");
  expect(Socket.opened).toEqual([]); // no socket is opened for it

  const done = studio(); // Done pressed with nothing said
  await settle();
  done.speak(0.003);
  done.listening.finish();
  Socket.opened[0]!.accept();
  expect(await done.listening.result).toBe("");
  expect(Socket.opened[0]!.sent).toEqual([]);
});

test("a socket lost early keeps what was heard, and a microphone that stops is said to be lost", async () => {
  const dropped = studio();
  const socket = await dropped.connected();
  socket.hear(["When does", true]);
  socket.close();
  expect(await dropped.listening.result).toBe("When does");
  expect(dropped.track.stop).toHaveBeenCalled();

  const unplugged = studio();
  const open = await unplugged.connected();
  open.hear(["When does", true]);
  unplugged.track.unplug();
  expect(open.sent).toEqual([END]);
  open.close();
  expect(await unplugged.listening.result.catch((problem: Error) => problem.message)).toBe("lost");

  const gone = studio(); // unplugged before the socket has opened: said the same way, and nothing is sent
  await settle();
  for (let n = 0; n < 3; n++) gone.speak();
  gone.track.unplug();
  Socket.opened[0]!.accept();
  expect(await gone.listening.result.catch((problem: Error) => problem.message)).toBe("lost");
  expect(Socket.opened[0]!.sent).toEqual([]);
});
