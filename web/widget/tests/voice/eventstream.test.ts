import { expect, test } from "vitest";

import { frame, unframe } from "../../src/voice/eventstream";

// The same bytes the gateway's own test holds (backend/tests/test_aws_speech.py): the two sides must frame alike.
const AUDIO = { ":content-type": "application/octet-stream", ":event-type": "AudioEvent", ":message-type": "event" };
const SOUND =
  "0000006a00000058d31069430d3a636f6e74656e742d747970650700186170706c69636174696f6e2f6f637465742d73747265616d" +
  "0b3a6576656e742d7479706507000a417564696f4576656e740d3a6d6573736167652d747970650700056576656e740102bbc05c18";
const END =
  "0000006800000058a9d03a230d3a636f6e74656e742d747970650700186170706c69636174696f6e2f6f637465742d73747265616d" +
  "0b3a6576656e742d7479706507000a417564696f4576656e740d3a6d6573736167652d747970650700056576656e745cc64095";
const HEARD =
  "000000c600000055187667690d3a636f6e74656e742d747970650700106170706c69636174696f6e2f6a736f6e0b3a6576656e742d" +
  "7479706507000f5472616e7363726970744576656e740d3a6d6573736167652d747970650700056576656e747b225472616e736372" +
  "697074223a207b22526573756c7473223a205b7b22416c7465726e617469766573223a205b7b225472616e736372697074223a2022" +
  "5768656e20646f6573227d5d2c202249735061727469616c223a20747275657d5d7d7db53324df";

const hex = (bytes: Uint8Array) => Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
const bytes = (text: string) => Uint8Array.from(text.match(/../g) ?? [], (pair) => parseInt(pair, 16));

test("audio is framed byte for byte as the speech service expects, and an empty payload ends the stream", () => {
  expect(hex(frame(AUDIO, Uint8Array.of(1, 2)))).toBe(SOUND);
  expect(hex(frame(AUDIO, new Uint8Array()))).toBe(END);
});

test("a transcript event gives back its headers and its payload", () => {
  const { headers, payload } = unframe(bytes(HEARD));

  expect(headers).toEqual({ ":content-type": "application/json", ":event-type": "TranscriptEvent", ":message-type": "event" });
  expect(JSON.parse(new TextDecoder().decode(payload))).toEqual({
    Transcript: { Results: [{ Alternatives: [{ Transcript: "When does" }], IsPartial: true }] },
  });
  expect(unframe(frame(AUDIO, Uint8Array.of(1, 2)))).toEqual({ headers: AUDIO, payload: Uint8Array.of(1, 2) });
});

test("a frame whose lengths or checksums do not hold is refused", () => {
  const whole = bytes(HEARD);
  const flipped = (at: number) => whole.map((byte, index) => (index === at ? byte ^ 1 : byte));

  expect(() => unframe(whole.subarray(0, whole.length - 1))).toThrow(); // cut short
  expect(() => unframe(flipped(3))).toThrow(); // another total length
  expect(() => unframe(flipped(9))).toThrow(); // the prelude's checksum
  expect(() => unframe(flipped(120))).toThrow(); // a changed payload
  expect(() => unframe(flipped(whole.length - 1))).toThrow(); // the message's checksum
  expect(() => unframe(new Uint8Array(8))).toThrow();
  const typed = bytes(SOUND.slice(0, -8) + "3582ed26"); // the checksum that holds once the first header's type changes
  typed[26] = 6; // a byte array, not a string
  expect(() => unframe(typed)).toThrow("not a string");
});
