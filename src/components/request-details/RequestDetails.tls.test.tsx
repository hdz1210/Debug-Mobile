import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { NetworkFlow } from "../../types/events";
import { RequestDetails } from "./RequestDetails";

const tlsFlow: NetworkFlow = {
  id: "tls-1",
  method: "CONNECT",
  url: "https://api.example.com/",
  host: "api.example.com",
  websocketMessages: [],
  state: "failed",
  error:
    "TLS handshake failed: The client does not trust the proxy's certificate for api.example.com",
};

describe("RequestDetails TLS failures", () => {
  it("explains a rejected handshake and offers to pass the host through", () => {
    const html = renderToStaticMarkup(
      <RequestDetails flow={tlsFlow} onPassthroughHost={() => undefined} />,
    );

    expect(html).toContain("The device refused the proxy certificate for api.example.com");
    expect(html).toContain("does not trust the proxy&#x27;s certificate");
    expect(html).toContain("Pass through api.example.com");
  });

  it("disables the action when a listed parent domain already covers the host", () => {
    const html = renderToStaticMarkup(
      <RequestDetails
        flow={tlsFlow}
        passthroughHosts={["example.com"]}
        onPassthroughHost={() => undefined}
      />,
    );

    expect(html).toContain("api.example.com is passed through");
    expect(html).toContain("connects on its next attempt");
    expect(html).toContain('disabled=""');
  });

  it("shows no notice for ordinary failed requests", () => {
    const html = renderToStaticMarkup(
      <RequestDetails flow={{ ...tlsFlow, method: "GET", error: "peer closed connection" }} />,
    );

    expect(html).not.toContain("refused the proxy certificate");
  });
});
