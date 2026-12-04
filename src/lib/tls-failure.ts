import type { NetworkFlow } from "../types/events";

/** Matches `TLS_FAILURE_PREFIX` in src-tauri/addons/bridge.py. */
export const TLS_FAILURE_PREFIX = "TLS handshake failed: ";

/** A connection the device refused to complete through the proxy, usually because the app pins its certificate. */
export function isTlsFailure(flow: NetworkFlow): boolean {
  return flow.method === "CONNECT" && (flow.error ?? "").startsWith(TLS_FAILURE_PREFIX);
}

export function tlsFailureReason(flow: NetworkFlow): string {
  return (flow.error ?? "").slice(TLS_FAILURE_PREFIX.length);
}

export function normalizeHost(value: string): string {
  let host = value.trim().toLowerCase().replace(/\.+$/, "");
  if (host.startsWith("*.")) host = host.slice(2);
  return host;
}

/** Same rule as the proxy: a listed host also covers its subdomains. */
export function isHostPassthrough(host: string | undefined, hosts: readonly string[]): boolean {
  if (!host) return false;
  const candidate = normalizeHost(host);
  return hosts.some(
    (entry) => candidate === entry || candidate.endsWith(`.${entry}`),
  );
}
