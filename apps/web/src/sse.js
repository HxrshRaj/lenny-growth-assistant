// Minimal server-sent-events parser for fetch() bodies (EventSource can't POST).
// Feed it decoded text chunks; it returns complete {event, data} records and keeps
// any partial record for the next chunk.
export function createSseParser() {
  let buffer = "";
  return function push(text) {
    buffer += text.replace(/\r\n/g, "\n");
    const out = [];
    let idx;
    while ((idx = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      let event = "message";
      const data = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
      }
      if (data.length) {
        try {
          out.push({ event, data: JSON.parse(data.join("\n")) });
        } catch {
          // ignore malformed records rather than breaking the whole stream
        }
      }
    }
    return out;
  };
}

// "00:41:07" -> "41:07", "01:02:03" -> "1:02:03"; "unknown" stays as-is.
export function shortTimestamp(ts) {
  if (!ts || !/^\d{1,2}:\d{2}:\d{2}$/.test(ts)) return ts || "";
  const [h, m, s] = ts.split(":").map(Number);
  const mm = String(m).padStart(h ? 2 : 1, "0");
  return h ? `${h}:${mm}:${String(s).padStart(2, "0")}` : `${mm}:${String(s).padStart(2, "0")}`;
}
