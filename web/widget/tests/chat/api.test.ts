import { afterEach, expect, test, vi } from "vitest";

import { Failure, gateway, sha256 } from "../../src/chat/api";

const expired = () =>
  Response.json(
    { code: "session_expired", message: "Your session has ended.", retryable: true, retry_after: null, reference: "r_1" },
    { status: 401 },
  );
const conversation = { id: "c_1", title: null, created_at: "2026-11-12T10:00:00Z", updated_at: "2026-11-12T10:00:00Z" };

/** A gateway that answers from a script: each call takes the next reply. */
function scripted(...replies: (() => Response | Promise<Response>)[]) {
  let session = 0;
  const fetcher = vi.fn(async (path: string, _init?: RequestInit) => {
    if (path === "/v1/sessions") return Response.json({ token: `s_${++session}`, expires_in: 3600 });
    const reply = replies.shift();
    if (!reply) throw new Error(`no reply scripted for ${path}`);
    return reply();
  });
  const calls = () =>
    fetcher.mock.calls.map(([path, init]) => [path, (init?.headers as Record<string, string>)?.authorization ?? null]);
  return { fetcher: fetcher as unknown as typeof fetch, calls, mock: fetcher };
}

test("the first call starts a session for the widget, then every call carries it, never with cookies", async () => {
  const { fetcher, calls, mock } = scripted(() => Response.json(conversation));
  await gateway("w_1", async () => null, fetcher).conversation();

  expect(calls()).toEqual([
    ["/v1/sessions", null],
    ["/v1/conversations", "Bearer s_1"],
  ]);
  expect(JSON.parse(mock.mock.calls[0]?.[1]?.body as string)).toEqual({ widget_id: "w_1", host_token: null });
  expect(mock.mock.calls.every(([, init]) => init?.credentials === "omit")).toBe(true);
});

test("a signed-in visitor's expired session is renewed once, with a fresh host token, and the call replayed", async () => {
  const hostToken = vi.fn(async () => "host-token");
  const { fetcher, calls } = scripted(expired, () => Response.json(conversation));
  const reply = await gateway("w_1", hostToken, fetcher).conversation();

  expect(reply).toEqual(conversation);
  expect(hostToken).toHaveBeenCalledTimes(2);
  expect(calls().map(([, token]) => token)).toEqual([null, "Bearer s_1", null, "Bearer s_2"]);
});

test("a second expiry in a row is not renewed again", async () => {
  const { fetcher } = scripted(expired, expired);

  await expect(gateway("w_1", async () => "host-token", fetcher).conversation()).rejects.toMatchObject({
    status: 401,
    error: { code: "session_expired" },
  });
});

test("an anonymous visitor's expired session is reported, not renewed", async () => {
  const { fetcher, calls } = scripted(expired);

  await expect(gateway("w_1", async () => null, fetcher).conversation()).rejects.toBeInstanceOf(Failure);
  expect(calls()).toHaveLength(2);
});

test("a network failure, and an error without a readable body, still become a Failure", async () => {
  const offline = vi.fn(async () => {
    throw new TypeError("Failed to fetch");
  }) as unknown as typeof fetch;
  await expect(gateway("w_1", async () => null, offline).start()).rejects.toMatchObject({ status: 0, error: null });

  const { fetcher } = scripted(() => new Response("<html>Bad gateway</html>", { status: 502 }));
  await expect(gateway("w_1", async () => null, fetcher).conversation()).rejects.toMatchObject({
    status: 502,
    error: null,
  });
});

test("a session that failed to start is tried again by the next call", async () => {
  let attempts = 0;
  const fetcher = vi.fn(async (path: string) => {
    if (path === "/v1/sessions" && ++attempts === 1) return new Response("", { status: 503 });
    if (path === "/v1/sessions") return Response.json({ token: "s_2", expires_in: 3600 });
    return Response.json(conversation);
  }) as unknown as typeof fetch;
  const api = gateway("w_1", async () => null, fetcher);

  await expect(api.conversation()).rejects.toMatchObject({ status: 503 });
  await expect(api.conversation()).resolves.toEqual(conversation);
});

test("stopping a reply passes the abort through instead of reporting a failure", async () => {
  const fetcher = vi.fn(async (path: string, init?: RequestInit) => {
    if (path === "/v1/sessions") return Response.json({ token: "s_1", expires_in: 3600 });
    init?.signal?.throwIfAborted();
    return new Response("");
  }) as unknown as typeof fetch;
  const stop = new AbortController();
  stop.abort();

  await expect(
    gateway("w_1", async () => null, fetcher).send("c_1", { text: "Hi", client_message_id: "cm_1" }, stop.signal),
  ).rejects.toMatchObject({ name: "AbortError" });
});

test("the list of chats and a chat's pages are read with the session, and a cursor goes in the address safely", async () => {
  const page = { conversations: [conversation], next: null };
  const { fetcher, calls } = scripted(
    () => Response.json(page),
    () => Response.json({ ...page, next: "2026-11-12T10:00:00Z_c_1" }),
    () => Response.json({ messages: [], next: "12" }),
    () => Response.json({ messages: [], next: null }),
  );
  const api = gateway("w_1", async () => null, fetcher);

  expect(await api.conversations()).toEqual(page);
  await api.conversations("2026-11-12T10:00:00+00:00_c_1");
  expect((await api.messages("c_1")).next).toBe("12");
  await api.messages("c_1", "12");

  expect(calls().map(([path]) => path)).toEqual([
    "/v1/sessions",
    "/v1/conversations",
    "/v1/conversations?before=2026-11-12T10%3A00%3A00%2B00%3A00_c_1",
    "/v1/conversations/c_1/messages",
    "/v1/conversations/c_1/messages?before=12",
  ]);
  expect(new Set(calls().slice(1).map(([, auth]) => auth))).toEqual(new Set(["Bearer s_1"]));
});

test("the speech service's address for one utterance is asked for with the session and the language", async () => {
  const link = { url: "wss://speech.example/stream-transcription-websocket?X-Amz-Signature=abc", expires_in: 60 };
  const { fetcher, calls, mock } = scripted(() => Response.json(link));

  expect(await gateway("w_1", async () => null, fetcher).listen("hi-IN")).toEqual(link);
  expect(calls()[1]).toEqual(["/v1/voice/listen", "Bearer s_1"]);
  expect(JSON.parse(mock.mock.calls[1]?.[1]?.body as string)).toEqual({ language: "hi-IN" });
});

test("a call with a body names the body's SHA-256, which the signing on AWS needs; a call without one does not", async () => {
  const { fetcher, mock } = scripted(() => Response.json(conversation), () => Response.json({ projects: [] }));
  const api = gateway("w_1", async () => null, fetcher);
  await api.conversation("p_1");
  await api.projects();

  const sent = mock.mock.calls.map(([, init]) => [init?.body, (init?.headers as Record<string, string>)["x-amz-content-sha256"]]);
  expect(sent).toEqual([
    ['{"widget_id":"w_1","host_token":null}', "6927001a56f190056f0a380afb798f420b0f6a79b007984094c76414fd6625a9"],
    ['{"project_id":"p_1"}', "523b53e714ab09ab011dd14cb4575c3aed81db7a7e0c03115705766e605561da"],
    [undefined, undefined],
  ]);
  expect(await sha256(new Blob(["abc"]))).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
});

// Attaching a file (docs/lambda-plan.md, 3.1): asked for, sent straight to storage, then kept once it is scanned.

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const FILE = new File(["%PDF-1.7"], "lease.pdf", { type: "application/pdf" });
const PLACE = { id: "f_1", url: "https://files.example/incoming/c_1/f_1?X-Amz-Signature=abc", expires_in: 300 };
const BLOCK = { type: "file", id: "f_1", name: "lease.pdf", size: 8, content_type: "application/pdf" };
const placed = () => Response.json(PLACE, { status: 201 });
const kept = () => Response.json(BLOCK, { status: 201 });
const refused = (code: string, status: number, retry_after: number | null = null) =>
  Response.json({ code, message: "gateway words", retryable: retry_after !== null, retry_after, reference: "r_1" }, { status });
const scanning = () => refused("assistant_unavailable", 503, 3);

/** Storage, as far as an upload uses it: each PUT is recorded and answered with the next status (0: unreachable). */
function storage(...statuses: number[]) {
  const puts: { method: string; url: string; body: unknown; headers: string[]; cookies: boolean }[] = [];
  class Request {
    upload: { onprogress?: (event: { lengthComputable: boolean; loaded: number; total: number }) => void } = {};
    onload?: () => void;
    onerror?: () => void;
    onabort?: () => void;
    status = 0;
    withCredentials = false;
    private put = { method: "", url: "", headers: [] as string[] };
    open(method: string, url: string) {
      Object.assign(this.put, { method, url });
    }
    setRequestHeader(name: string) {
      this.put.headers.push(name);
    }
    send(body: File) {
      puts.push({ ...this.put, body, cookies: this.withCredentials });
      this.upload.onprogress?.({ lengthComputable: true, loaded: body.size / 2, total: body.size });
      this.status = statuses.shift() ?? 200;
      queueMicrotask(() => (this.status ? this.onload?.() : this.onerror?.()));
    }
    abort() {
      this.onabort?.();
    }
  }
  vi.stubGlobal("XMLHttpRequest", Request);
  return puts;
}

/** Time as an upload sees it: a wait ends at once and is recorded, and the clock moves by the waits and by `pass`. */
function clock() {
  const waits: number[] = [];
  let now = 0;
  const wait = (done: () => void, ms = 0) => {
    waits.push(ms);
    now += ms;
    queueMicrotask(done);
    return 0;
  };
  vi.spyOn(globalThis, "setTimeout").mockImplementation(wait as unknown as typeof setTimeout);
  vi.spyOn(Date, "now").mockImplementation(() => now);
  return { waits, pass: (ms: number) => void (now += ms) };
}

const bodies = (mock: ReturnType<typeof scripted>["mock"]) =>
  mock.mock.calls.slice(1).map(([path, init]) => [path, JSON.parse(init?.body as string)]);

test("a file is asked for, sent straight to storage with no session or cookie, then kept", async () => {
  const puts = storage();
  const { fetcher, calls, mock } = scripted(placed, kept);
  const progress: number[] = [];

  const block = await gateway("w_1", async () => null, fetcher).upload("c_1", FILE, (done) => progress.push(done));

  expect(block).toEqual(BLOCK);
  expect(bodies(mock)).toEqual([
    ["/v1/conversations/c_1/uploads", { name: "lease.pdf", size: 8 }],
    ["/v1/conversations/c_1/files", { upload: "f_1", name: "lease.pdf" }],
  ]);
  expect(calls().slice(1).map(([, token]) => token)).toEqual(["Bearer s_1", "Bearer s_1"]);
  expect(puts).toEqual([{ method: "PUT", url: PLACE.url, body: FILE, headers: [], cookies: false }]);
  expect(progress).toEqual([0.5, 1]); // the bytes on their way, then all sent: the file is being checked
});

test("while the virus check has no verdict, only the last step is asked again, after the wait the gateway names", async () => {
  const puts = storage();
  const { waits } = clock();
  const { fetcher, mock } = scripted(placed, scanning, scanning, kept);

  await expect(gateway("w_1", async () => null, fetcher).upload("c_1", FILE, () => {})).resolves.toEqual(BLOCK);

  expect(bodies(mock).map(([path]) => path)).toEqual([
    "/v1/conversations/c_1/uploads",
    "/v1/conversations/c_1/files",
    "/v1/conversations/c_1/files",
    "/v1/conversations/c_1/files",
  ]);
  expect(puts).toHaveLength(1);
  expect(waits).toEqual([3000, 3000]);
});

test("a check with no verdict in two minutes is given up as unavailable", async () => {
  storage();
  const { waits, pass } = clock();
  const slow = () => {
    pass(20_000); // the gateway itself waits for the verdict before it answers
    return scanning();
  };
  const { fetcher, mock } = scripted(placed, slow, slow, slow, slow, slow, slow, kept);

  await expect(gateway("w_1", async () => null, fetcher).upload("c_1", FILE, () => {})).rejects.toMatchObject({
    status: 503,
    error: { code: "assistant_unavailable" },
  });
  expect(waits).toEqual([3000, 3000, 3000, 3000, 3000]); // answers at 20, 43, 66, 89, 112 and 135 seconds
  expect(mock).toHaveBeenCalledTimes(8); // the session, the request, and six tries
});

test("a refusal at any step is final, and nothing after it is tried", async () => {
  const attempt = async (statuses: number[], ...replies: (() => Response)[]) => {
    const puts = storage(...statuses);
    const { waits } = clock();
    const { fetcher, mock } = scripted(...replies);
    const failure = await gateway("w_1", async () => null, fetcher).upload("c_1", FILE, () => {}).catch((error: unknown) => error);
    return [(failure as Failure).status, (failure as Failure).error?.code, mock.mock.calls.length - 1, puts.length, waits.length];
  };

  expect(await attempt([], () => refused("invalid_request", 400))).toEqual([400, "invalid_request", 1, 0, 0]);
  expect(await attempt([], () => refused("rate_limited", 429, 30))).toEqual([429, "rate_limited", 1, 0, 0]);
  expect(await attempt([403], placed)).toEqual([403, undefined, 1, 1, 0]); // storage refused the bytes
  expect(await attempt([0], placed)).toEqual([0, undefined, 1, 1, 0]); // storage could not be reached
  expect(await attempt([], placed, () => refused("unsafe_file", 422))).toEqual([422, "unsafe_file", 2, 1, 0]);
  expect(await attempt([], placed, () => refused("invalid_request", 400))).toEqual([400, "invalid_request", 2, 1, 0]);
  expect(await attempt([], placed, () => refused("assistant_unavailable", 503))).toEqual([503, "assistant_unavailable", 2, 1, 0]);
});

test("removing the file stops the check: nothing more is asked", async () => {
  storage();
  clock();
  const stop = new AbortController();
  const removed = () => {
    stop.abort(); // while the chat waits to ask again
    return scanning();
  };
  const { fetcher, mock } = scripted(placed, removed, kept);

  await expect(gateway("w_1", async () => null, fetcher).upload("c_1", FILE, () => {}, stop.signal)).rejects.toMatchObject({
    name: "AbortError",
  });
  expect(mock).toHaveBeenCalledTimes(3); // the session, the request, one try
});

test("a signed-in visitor's session that ends while a file is attached is renewed, for the first step and the last", async () => {
  const puts = storage();
  const { fetcher, calls } = scripted(expired, placed, expired, kept);

  await expect(gateway("w_1", async () => "host-token", fetcher).upload("c_1", FILE, () => {})).resolves.toEqual(BLOCK);

  expect(calls()).toEqual([
    ["/v1/sessions", null],
    ["/v1/conversations/c_1/uploads", "Bearer s_1"],
    ["/v1/sessions", null],
    ["/v1/conversations/c_1/uploads", "Bearer s_2"],
    ["/v1/conversations/c_1/files", "Bearer s_2"],
    ["/v1/sessions", null],
    ["/v1/conversations/c_1/files", "Bearer s_3"],
  ]);
  expect(puts).toHaveLength(1);
});
