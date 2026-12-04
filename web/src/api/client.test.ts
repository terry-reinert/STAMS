import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, api, get, post } from "@/api/client";

function stubFetch(response: Response | Error) {
  const fetchMock = vi.fn(() =>
    response instanceof Error ? Promise.reject(response) : Promise.resolve(response),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("api", () => {
  it("returns a 200 JSON body", async () => {
    const fetchMock = stubFetch(Response.json({ hello: "world" }));
    const result = await get<{ hello: string }>("/things");
    expect(result.hello).toBe("world");
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/things", { method: "GET" });
  });

  it("sends a JSON body with a content type", async () => {
    const fetchMock = stubFetch(Response.json({}));
    await post("/things", { hz: 5 });
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/things", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: '{"hz":5}',
    });
  });

  it("resolves undefined for 204", async () => {
    stubFetch(new Response(null, { status: 204 }));
    await expect(api("DELETE", "/things/1")).resolves.toBeUndefined();
  });

  it("throws ApiError with fields for a 422", async () => {
    stubFetch(Response.json({ detail: [{ field: "body.hz", message: "x" }] }, { status: 422 }));
    const error = await api("PATCH", "/things").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(422);
    expect(apiError.fields).toHaveLength(1);
    expect(apiError.message).toBe("body.hz: x");
  });

  it("uses a string detail as the message", async () => {
    stubFetch(Response.json({ detail: "a track is already running" }, { status: 409 }));
    const error = (await api("POST", "/track").catch((e: unknown) => e)) as ApiError;
    expect(error.status).toBe(409);
    expect(error.detail).toBe("a track is already running");
    expect(error.message).toBe("a track is already running");
    expect(error.fields).toEqual([]);
  });

  it("uses the status text when the body is not JSON", async () => {
    stubFetch(new Response("<html>", { status: 502, statusText: "Bad Gateway" }));
    const error = (await api("GET", "/x").catch((e: unknown) => e)) as ApiError;
    expect(error.status).toBe(502);
    expect(error.detail).toBe("Bad Gateway");
  });

  it("uses a generic message with the status when statusText is empty", async () => {
    stubFetch(new Response("", { status: 503, statusText: "" }));
    const error = (await api("GET", "/x").catch((e: unknown) => e)) as ApiError;
    expect(error.status).toBe(503);
    expect(error.message).toBe("request failed (HTTP 503)");
  });

  it("turns a 2xx reply that is not JSON into an ApiError", async () => {
    stubFetch(new Response("<html>", { status: 200 }));
    const error = await api("GET", "/x").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(200);
    expect((error as ApiError).message).toBe("unexpected reply from the service");
  });

  it("reports an unreachable service with status 0", async () => {
    stubFetch(new TypeError("Failed to fetch"));
    const error = (await api("GET", "/x").catch((e: unknown) => e)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(0);
    expect(error.detail).toBe("service unreachable");
  });
});
