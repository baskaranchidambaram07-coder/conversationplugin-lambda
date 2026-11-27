// AWS's event-stream framing, which the speech service's socket speaks (docs/lambda-plan.md, 3.2): a prelude (total
// and header lengths) and its CRC, the headers, the payload, a CRC of everything before it. All big-endian. The
// gateway's stand-in frames the same way (backend/ucp/aws_speech.py), and both hold the same bytes in their tests.
const STRING = 7; // the only header type the speech service uses

/** CRC-32 as zlib computes it. */
function crc32(bytes: Uint8Array): number {
  let crc = ~0;
  for (const byte of bytes) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
  }
  return ~crc >>> 0;
}

/** One message: the string headers in the order given, then the payload. */
export function frame(headers: Record<string, string>, payload: Uint8Array): Uint8Array<ArrayBuffer> {
  const encoder = new TextEncoder();
  const encoded = Object.entries(headers).flatMap(([name, value]) => {
    const key = encoder.encode(name);
    const text = encoder.encode(value);
    return [key.length, ...key, STRING, text.length >> 8, text.length & 255, ...text];
  });
  const total = 16 + encoded.length + payload.length;
  const message = new Uint8Array(total);
  const view = new DataView(message.buffer);
  view.setUint32(0, total);
  view.setUint32(4, encoded.length);
  view.setUint32(8, crc32(message.subarray(0, 8)));
  message.set(encoded, 12);
  message.set(payload, 12 + encoded.length);
  view.setUint32(total - 4, crc32(message.subarray(0, total - 4)));
  return message;
}

/** The string headers and the payload of one message. Anything whose lengths or CRCs do not hold throws. */
export function unframe(message: Uint8Array): { headers: Record<string, string>; payload: Uint8Array } {
  const view = new DataView(message.buffer, message.byteOffset, message.byteLength);
  const total = view.getUint32(0);
  const end = 12 + view.getUint32(4);
  const sound =
    total === message.length &&
    end <= total - 4 &&
    view.getUint32(8) === crc32(message.subarray(0, 8)) &&
    view.getUint32(total - 4) === crc32(message.subarray(0, total - 4));
  if (!sound) throw new Error("a damaged event-stream frame");
  const decoder = new TextDecoder();
  const headers: Record<string, string> = {};
  for (let at = 12; at < end; ) {
    const named = at + 1 + view.getUint8(at);
    if (view.getUint8(named) !== STRING) throw new Error("an event-stream header that is not a string");
    const valued = named + 3 + view.getUint16(named + 1);
    headers[decoder.decode(message.subarray(at + 1, named))] = decoder.decode(message.subarray(named + 3, valued));
    at = valued;
  }
  return { headers, payload: message.subarray(end, total - 4) };
}
