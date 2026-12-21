import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "./api";
import ChatPanel from "./components/ChatPanel";
import ArtifactViewer from "./components/ArtifactViewer";
import ProviderBadge from "./components/ProviderBadge";
import "./App.css";

const SESSION_STORAGE_KEY = "lenny.session_id";

export default function App() {
  const [sessionId, setSessionId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [loading, setLoading] = useState(false);
  const [config, setConfig] = useState(null);
  const [healthStatus, setHealthStatus] = useState(null);
  const [artifact, setArtifact] = useState(null);
  const [banner, setBanner] = useState(null);
  const [bootError, setBootError] = useState(null);
  // Free hosting sleeps when idle; the first request can take ~a minute.
  const [waking, setWaking] = useState(false);

  const refreshConfig = useCallback(() => {
    api
      .getConfig()
      .then(setConfig)
      .catch(() => setConfig(null));
    api
      .getHealth()
      .then((h) => setHealthStatus(h.status))
      .catch(() => setHealthStatus("unreachable"));
  }, []);

  const startNewSession = useCallback(async () => {
    setBootError(null);
    try {
      const session = await withWake(() => api.createSession(), setWaking);
      localStorage.setItem(SESSION_STORAGE_KEY, session.id);
      setSessionId(session.id);
      setMessages([]);
      setArtifact(null);
    } catch (e) {
      setBootError(e instanceof ApiError ? e.message : "Could not reach the API.");
    }
  }, []);

  // Boot: resume an existing session if we have one, else create a new one.
  useEffect(() => {
    refreshConfig();
    const existing = localStorage.getItem(SESSION_STORAGE_KEY);
    if (existing) {
      api
        .getSession(existing)
        .then(async () => {
          setSessionId(existing);
          const msgs = await api.listMessages(existing);
          setMessages(msgs);
        })
        .catch(() => startNewSession());
    } else {
      startNewSession();
    }
    const interval = setInterval(refreshConfig, 15000);
    return () => clearInterval(interval);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function handleSend(content) {
    if (!sessionId) return;
    setBanner(null);
    const optimisticUser = {
      id: `optimistic-${Date.now()}`,
      role: "user",
      content,
    };
    setMessages((prev) => [...prev, optimisticUser]);
    setLoading(true);
    const draftId = `streaming-${Date.now()}`;
    const patchDraft = (patch) =>
      setMessages((prev) => prev.map((m) => (m.id === draftId ? { ...m, ...patch(m) } : m)));
    try {
      const saved = await api.streamMessage(sessionId, content, {
        onSources: (citations) => {
          setLoading(false);
          setMessages((prev) => [
            ...prev,
            { id: draftId, role: "assistant", content: "", citations, streaming: true },
          ]);
        },
        onDelta: (text) => patchDraft((m) => ({ content: m.content + text })),
      });
      setMessages((prev) => [...prev.filter((m) => m.id !== draftId), saved]);
      if (saved.error && saved.error.startsWith("quota_exhausted")) {
        setBanner("The free model quota for this demo is used up for now. Sources still work; answers resume later.");
      } else if (saved.error) {
        setBanner(`Model provider error: ${saved.error}`);
      }
    } catch (e) {
      setMessages((prev) => prev.filter((m) => m.id !== optimisticUser.id && m.id !== draftId));
      if (e instanceof ApiError && e.status === 429) {
        setBanner(`${e.message}${e.retryAfter && e.retryAfter < 120 ? ` (try again in ${e.retryAfter}s)` : ""}`);
      } else {
        setBanner(e instanceof ApiError ? e.message : "Something went wrong sending your message.");
      }
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="app">
      <header className="app__header">
        <div className="app__title">
          <span className="app__logo">🌱</span>
          <span>Lenny Growth Assistant</span>
        </div>
        <div className="app__header-right">
          <ProviderBadge config={config} healthStatus={healthStatus} />
          <button className="app__new-session" onClick={startNewSession}>
            + New chat
          </button>
        </div>
      </header>

      {waking && !bootError && (
        <div className="app__banner app__banner--info" role="status">
          Waking up the server. This free deployment sleeps when idle, so the first load can take up to a
          minute.
        </div>
      )}
      {bootError && (
        <div className="app__banner app__banner--error">
          {bootError}{" "}
          <button className="app__banner-retry" onClick={startNewSession}>
            Retry
          </button>
        </div>
      )}
      {banner && <div className="app__banner app__banner--warn">{banner}</div>}

      <main className={`app__main${artifact ? " app__main--split" : ""}`}>
        <ChatPanel
          messages={messages}
          onSend={handleSend}
          loading={loading}
          disabled={!sessionId}
          starterQuestions={config?.starter_questions || []}
          onViewArtifact={setArtifact}
        />
        {artifact && <ArtifactViewer artifact={artifact} onClose={() => setArtifact(null)} />}
      </main>
    </div>
  );
}

// Show the "waking up" notice if a request is still pending after 4s, and retry
// gateway errors a free host returns while the instance boots.
async function withWake(fn, setWaking) {
  const timer = setTimeout(() => setWaking(true), 4000);
  try {
    for (let attempt = 0; ; attempt++) {
      try {
        return await fn();
      } catch (e) {
        const booting = !(e instanceof ApiError) || [502, 503, 504].includes(e.status);
        if (!booting || attempt >= 5) throw e;
        setWaking(true);
        await new Promise((r) => setTimeout(r, 8000));
      }
    }
  } finally {
    clearTimeout(timer);
    setWaking(false);
  }
}
