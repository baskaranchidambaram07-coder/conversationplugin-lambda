// The chat's calls to the gateway, all on our own origin. The session token lives only in this closure:
// never in storage, a URL or the page (D6).
import type { FileBlock } from "../Attachments";
import type {
  ApiError,
  Conversation,
  ConversationPage,
  Feedback,
  FileRequest,
  ListenLink,
  ListenRequest,
  Message,
  MessagePage,
  Pin,
  PinPage,
  Project,
  ProjectPage,
  SendMessage,
  Session,
  SessionRequest,
  Upload,
  UploadRequest,
  VoiceConsent,
  VoiceLanguage,
} from "@ucp/protocol/v1";

/** Any failed call: `status` 0 means the network failed; `error` is the gateway's body when it sent one. */
export class Failure extends Error {
  constructor(
    readonly status: number,
    readonly error: ApiError | null,
  ) {
    super(error?.code ?? (status ? `HTTP ${status}` : "network"));
  }
}

const JSON_TYPE = { "content-type": "application/json" };
const CHECK_MS = 120_000; // how long a sent file may wait for the virus check's verdict
const before = (cursor?: string | null) => (cursor ? `?before=${encodeURIComponent(cursor)}` : "");

/** A body's SHA-256 in hex. On AWS the request is signed on its way to the gateway, and the signature needs it
 *  (docs/lambda-plan.md, L2). */
export async function sha256(body: string | Blob): Promise<string> {
  const bytes = typeof body === "string" ? new TextEncoder().encode(body) : await body.arrayBuffer();
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(digest, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export type Api = ReturnType<typeof gateway>;

/**
 * hostToken() asks the host page for a signed-in visitor's token (through the bridge), or gives null.
 * A signed-in visitor's expired session is renewed once and the call replayed. An anonymous one cannot be:
 * the conversation belongs to the anonymous session that started it.
 */
export function gateway(widgetId: string, hostToken: () => Promise<string | null>, fetcher: typeof fetch = fetch) {
  let session: Promise<string> | undefined;
  let signedIn = false;

  async function call(path: string, init: RequestInit = {}): Promise<Response> {
    const body = init.body as string | Blob | null | undefined; // all this file sends
    const headers = body == null ? init.headers : { ...init.headers, "x-amz-content-sha256": await sha256(body) };
    let response: Response;
    try {
      response = await fetcher(path, { ...init, headers, credentials: "omit" });
    } catch (error) {
      if ((error as Error).name === "AbortError") throw error; // the visitor pressed stop, or removed a file
      throw new Failure(0, null);
    }
    if (response.ok) return response;
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Failure(response.status, error && typeof error.code === "string" ? error : null);
  }

  function start() {
    const attempt = (async () => {
      const host_token = await hostToken();
      signedIn = host_token !== null;
      const body: SessionRequest = { widget_id: widgetId, host_token };
      const reply = await call("/v1/sessions", { method: "POST", headers: JSON_TYPE, body: JSON.stringify(body) });
      return ((await reply.json()) as Session).token;
    })();
    session = attempt;
    attempt.catch(() => {
      if (session === attempt) session = undefined; // a failed start is tried again by the next call
    });
    return attempt;
  }

  async function authorised(path: string, init: RequestInit = {}, replay = true): Promise<Response> {
    const token = await (session ?? start());
    try {
      return await call(path, { ...init, headers: { ...init.headers, authorization: `Bearer ${token}` } });
    } catch (failure) {
      const expired = failure instanceof Failure && failure.error?.code === "session_expired";
      if (!expired || !signedIn || !replay) throw failure;
      start();
      return authorised(path, init, false);
    }
  }

  /**
   * Attaches a file to a chat, in three steps (docs/lambda-plan.md, 3.1): ask where its bytes go, send them straight
   * to storage, then have the gateway keep the file once the virus check has passed it. `onProgress` goes from 0 to 1
   * as the bytes are sent; at 1 the file is being checked. `signal` stops it: the visitor removed the file, or left.
   */
  async function upload(conversationId: string, file: File, onProgress: (done: number) => void, signal?: AbortSignal): Promise<FileBlock> {
    const chat = `/v1/conversations/${conversationId}`;
    const post = (body: UploadRequest | FileRequest) => ({ method: "POST", headers: JSON_TYPE, body: JSON.stringify(body), signal });
    const place: Upload = await (await authorised(`${chat}/uploads`, post({ name: file.name, size: file.size }))).json();
    // Another origin, so neither the session nor a cookie goes with it. fetch cannot report an upload's progress.
    const status = await new Promise<number>((resolve) => {
      const request = new XMLHttpRequest();
      request.open("PUT", place.url);
      request.upload.onprogress = (event) => event.lengthComputable && onProgress(event.loaded / event.total);
      request.onload = () => resolve(request.status);
      request.onerror = request.onabort = () => resolve(0);
      signal?.addEventListener("abort", () => request.abort());
      request.send(file);
    });
    signal?.throwIfAborted();
    if (status !== 200) throw new Failure(status, null);
    onProgress(1);
    const until = Date.now() + CHECK_MS;
    for (;;) {
      try {
        return await (await authorised(`${chat}/files`, post({ upload: place.id, name: file.name }))).json();
      } catch (failure) {
        // No verdict yet: the gateway says when to ask again, and asking again is safe.
        const error = failure instanceof Failure ? failure.error : null;
        const wait = error?.code === "assistant_unavailable" && error.retryable ? error.retry_after : null;
        if (wait == null || Date.now() + wait * 1000 > until) throw failure;
        await new Promise((resolve) => setTimeout(resolve, wait * 1000));
        signal?.throwIfAborted();
      }
    }
  }

  return {
    start,
    upload,
    /** A file sent with a question, to show or save. */
    async download(conversationId: string, fileId: string): Promise<Blob> {
      return (await authorised(`/v1/conversations/${conversationId}/files/${fileId}`)).blob();
    },
    /** A new chat, inside a project when one is named. */
    async conversation(projectId?: string): Promise<Conversation> {
      const filed = projectId ? { headers: JSON_TYPE, body: JSON.stringify({ project_id: projectId }) } : {};
      return (await authorised("/v1/conversations", { method: "POST", ...filed })).json();
    },
    /** Files a chat under a project, or under none with null. */
    async file(conversationId: string, projectId: string | null): Promise<Conversation> {
      const body = JSON.stringify({ project_id: projectId });
      return (await authorised(`/v1/conversations/${conversationId}`, { method: "PATCH", headers: JSON_TYPE, body })).json();
    },
    async projects(): Promise<Project[]> {
      return ((await (await authorised("/v1/projects")).json()) as ProjectPage).projects;
    },
    async createProject(name: string): Promise<Project> {
      const init = { method: "POST", headers: JSON_TYPE, body: JSON.stringify({ name }) };
      return (await authorised("/v1/projects", init)).json();
    },
    async renameProject(projectId: string, name: string): Promise<Project> {
      const init = { method: "PATCH", headers: JSON_TYPE, body: JSON.stringify({ name }) };
      return (await authorised(`/v1/projects/${projectId}`, init)).json();
    },
    async deleteProject(projectId: string): Promise<void> {
      await authorised(`/v1/projects/${projectId}`, { method: "DELETE" });
    },
    /** A project's chats, most recently active first. shortcut: the newest 50; page on when someone keeps more. */
    async projectChats(projectId: string): Promise<Conversation[]> {
      const page = (await (await authorised(`/v1/conversations?project=${projectId}&limit=50`)).json()) as ConversationPage;
      return page.conversations;
    },
    /** The streamed reply; read its body with eventReader(). */
    send(conversationId: string, body: SendMessage, signal?: AbortSignal): Promise<Response> {
      return authorised(`/v1/conversations/${conversationId}/messages`, {
        method: "POST",
        headers: { ...JSON_TYPE, accept: "text/event-stream" },
        body: JSON.stringify(body),
        signal,
      });
    },
    async message(conversationId: string, messageId: string): Promise<Message> {
      return (await authorised(`/v1/conversations/${conversationId}/messages/${messageId}`)).json();
    },
    /** The visitor's chats, most recently active first; `cursor` is the `next` of the page before. */
    async conversations(cursor?: string | null): Promise<ConversationPage> {
      return (await authorised(`/v1/conversations${before(cursor)}`)).json();
    },
    /** Rates an answer, or takes the rating back with null. */
    async rate(conversationId: string, messageId: string, feedback: Feedback | null): Promise<void> {
      const path = `/v1/conversations/${conversationId}/messages/${messageId}/feedback`;
      const put = feedback && { method: "PUT", headers: JSON_TYPE, body: JSON.stringify(feedback) };
      await authorised(path, put ?? { method: "DELETE" });
    },
    /** Pins an answer, or unpins it. */
    async pin(conversationId: string, messageId: string, pinned: boolean): Promise<void> {
      const path = `/v1/conversations/${conversationId}/messages/${messageId}/pin`;
      await authorised(path, { method: pinned ? "PUT" : "DELETE" });
    },
    /** Records that the visitor accepted the voice notice for one way of listening (M11). */
    async consent(body: VoiceConsent): Promise<void> {
      await authorised("/v1/voice/consent", { method: "POST", headers: JSON_TYPE, body: JSON.stringify(body) });
    },
    /** Where the visitor's browser sends one utterance: a socket at the speech service, good for a minute (M11). */
    async listen(language: VoiceLanguage): Promise<ListenLink> {
      const body: ListenRequest = { language };
      return (await authorised("/v1/voice/listen", { method: "POST", headers: JSON_TYPE, body: JSON.stringify(body) })).json();
    },
    async pins(): Promise<Pin[]> {
      return ((await (await authorised("/v1/pins")).json()) as PinPage).pins;
    },
    /** A page of a chat, oldest first, ending with its newest message; `cursor` reaches further back. */
    async messages(conversationId: string, cursor?: string | null): Promise<MessagePage> {
      return (await authorised(`/v1/conversations/${conversationId}/messages${before(cursor)}`)).json();
    },
  };
}
