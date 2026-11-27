// The admin API (/admin/v1, ucp.admin.app), on the console's own address. Every call carries the signed-in
// administrator's token; a refusal comes back as the API's problem, with every fault in a draft when there are any.

import { token } from "./signIn";

export type Problem = { code: string; message: string; reference: string; faults?: string[] };

export class ApiProblem extends Error {
  constructor(
    readonly status: number,
    readonly problem: Problem,
  ) {
    super(problem.message);
  }
}

/** A body's SHA-256 in hex. On AWS the request is signed on its way to the API, and the signature needs it
 *  (docs/lambda-plan.md, L2). */
async function sha256(body: string | Blob): Promise<string> {
  const bytes = typeof body === "string" ? new TextEncoder().encode(body) : await body.arrayBuffer();
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(digest, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** Calls the admin API. Throws ApiProblem for any refusal; `sign_in_required` when the session has ended. */
export async function call<T>(method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE", path: string, body?: unknown): Promise<T> {
  const signed = token();
  if (!signed) throw new ApiProblem(401, { code: "sign_in_required", message: "Sign in to continue.", reference: "" });
  const raw = body instanceof Blob; // an uploaded picture goes as it is, with its own type
  const kind = raw ? body.type : "application/json";
  const sent = body === undefined ? undefined : raw ? body : JSON.stringify(body);
  const headers: Record<string, string> = { authorization: `Bearer ${signed}` };
  if (sent !== undefined) Object.assign(headers, { "content-type": kind, "x-amz-content-sha256": await sha256(sent) });
  const reply = await fetch(`/admin/v1${path}`, { method, headers, body: sent });
  if (reply.status === 204) return undefined as T;
  const answer = await reply.json().catch(() => null);
  if (!reply.ok) {
    const problem = answer && typeof answer.code === "string" ? (answer as Problem) : null;
    throw new ApiProblem(reply.status, problem ?? { code: "internal_error", message: "Something went wrong.", reference: "" });
  }
  return answer as T;
}
