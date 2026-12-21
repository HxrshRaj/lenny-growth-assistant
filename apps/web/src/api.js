import { createSseParser } from "./sse";

const BASE_URL = import.meta.env.VITE_API_BASE_URL || "http://localhost:8000";

class ApiError extends Error {
  constructor(status, body) {
    super(body?.detail || `Request failed with status ${status}`);
    this.retryAfter = body?.retryAfter;
    this.status = status;
    this.code = body?.code || "UNKNOWN";
    this.body = body;
  }
}

async function request(path, options = {}) {
  const res = await fetch(`${BASE_URL}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let body = null;
  try {
    body = await res.json();
  } catch {
    // no JSON body (e.g. network-level failure before this branch even runs)
  }
  if (!res.ok) {
    throw new ApiError(res.status, body);
  }
  return body;
}

// POST a message and receive the answer as server-sent events.
// handlers: onSources(citations), onDelta(text). Resolves with the saved message.
async function streamMessage(id, content, { onSources, onDelta } = {}) {
  const res = await fetch(`${BASE_URL}/sessions/${id}/messages/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ content }),
  });
  if (!res.ok || !res.body) {
    let body = null;
    try {
      body = await res.json();
    } catch {
      // not JSON
    }
    if (body && res.headers.get("Retry-After")) body.retryAfter = Number(res.headers.get("Retry-After"));
    throw new ApiError(res.status, body);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  const push = createSseParser();
  let saved = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    for (const { event, data } of push(decoder.decode(value, { stream: true }))) {
      if (event === "sources") onSources?.(data.citations || []);
      else if (event === "delta") onDelta?.(data.text || "");
      else if (event === "message") saved = data;
      else if (event === "error") throw new ApiError(500, data);
    }
  }
  if (!saved) throw new ApiError(502, { detail: "The answer stream ended early. Please try again." });
  return saved;
}

export const api = {
  streamMessage,
  getHealth: () => request("/health"),
  getConfig: () => request("/config"),
  createSession: (userId = "anonymous") =>
    request("/sessions", { method: "POST", body: JSON.stringify({ user_id: userId }) }),
  getSession: (id) => request(`/sessions/${id}`),
  listMessages: (id) => request(`/sessions/${id}/messages`),
  postMessage: (id, content) =>
    request(`/sessions/${id}/messages`, { method: "POST", body: JSON.stringify({ content }) }),
};

export { ApiError };
