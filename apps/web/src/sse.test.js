import { describe, expect, it } from "vitest";
import { createSseParser, shortTimestamp } from "./sse";

describe("createSseParser", () => {
  it("parses records split across chunks", () => {
    const push = createSseParser();
    expect(push('event: delta\ndata: {"text":"Hel')).toEqual([]);
    expect(push('lo"}\n\nevent: delta\ndata: {"text":" world"}\n\n')).toEqual([
      { event: "delta", data: { text: "Hello" } },
      { event: "delta", data: { text: " world" } },
    ]);
  });

  it("handles CRLF and skips malformed data", () => {
    const push = createSseParser();
    expect(push("event: x\r\ndata: not json\r\n\r\nevent: y\r\ndata: {}\r\n\r\n")).toEqual([
      { event: "y", data: {} },
    ]);
  });
});

describe("shortTimestamp", () => {
  it("drops a zero hour and keeps real ones", () => {
    expect(shortTimestamp("00:41:07")).toBe("41:07");
    expect(shortTimestamp("00:05:09")).toBe("5:09");
    expect(shortTimestamp("01:02:03")).toBe("1:02:03");
    expect(shortTimestamp("unknown")).toBe("unknown");
  });
});
