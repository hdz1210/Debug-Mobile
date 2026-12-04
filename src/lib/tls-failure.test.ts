import { describe, expect, it } from "vitest";
import type { NetworkFlow } from "../types/events";
import {
  isHostPassthrough,
  isTlsFailure,
  normalizeHost,
  tlsFailureReason,
} from "./tls-failure";

const base: NetworkFlow = {
  id: "tls-1",
  method: "CONNECT",
  host: "api.example.com",
  websocketMessages: [],
  state: "failed",
};

describe("tls-failure", () => {
  it("recognises rejected handshakes emitted by the proxy", () => {
    const flow = { ...base, error: "TLS handshake failed: bad certificate" };
    expect(isTlsFailure(flow)).toBe(true);
    expect(tlsFailureReason(flow)).toBe("bad certificate");
    expect(isTlsFailure({ ...flow, method: "GET" })).toBe(false);
    expect(isTlsFailure({ ...base, error: "peer closed connection" })).toBe(false);
  });

  it("matches listed hosts and their subdomains", () => {
    expect(normalizeHost(" *.Example.COM. ")).toBe("example.com");
    expect(isHostPassthrough("api.example.com", ["example.com"])).toBe(true);
    expect(isHostPassthrough("example.com", ["example.com"])).toBe(true);
    expect(isHostPassthrough("badexample.com", ["example.com"])).toBe(false);
    expect(isHostPassthrough(undefined, ["example.com"])).toBe(false);
  });
});
