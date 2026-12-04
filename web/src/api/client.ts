import type { FieldError } from "@/api/types";

const BASE = "/api/v1";

type Method = "GET" | "POST" | "PATCH" | "PUT" | "DELETE";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly fields: FieldError[];

  constructor(status: number, detail: string, fields: FieldError[] = []) {
    super(fields.length > 0 ? fields.map((f) => `${f.field}: ${f.message}`).join("; ") : detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.fields = fields;
  }
}

function statusMessage(response: Response): string {
  return response.statusText === ""
    ? `request failed (HTTP ${response.status})`
    : response.statusText;
}

async function errorFrom(response: Response): Promise<ApiError> {
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    return new ApiError(response.status, statusMessage(response));
  }
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") {
    return new ApiError(response.status, detail);
  }
  if (Array.isArray(detail)) {
    return new ApiError(response.status, statusMessage(response), detail as FieldError[]);
  }
  return new ApiError(response.status, statusMessage(response));
}

export async function api<T>(method: Method, path: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method };
  if (body !== undefined) {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(body);
  }
  let response: Response;
  try {
    response = await fetch(`${BASE}${path}`, init);
  } catch (error) {
    if (error instanceof TypeError) {
      throw new ApiError(0, "service unreachable");
    }
    throw error;
  }
  if (!response.ok) {
    throw await errorFrom(response);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  try {
    return (await response.json()) as T;
  } catch {
    throw new ApiError(response.status, "unexpected reply from the service");
  }
}

export const get = <T>(path: string): Promise<T> => api<T>("GET", path);
export const post = <T>(path: string, body?: unknown): Promise<T> => api<T>("POST", path, body);
export const patch = <T>(path: string, body?: unknown): Promise<T> => api<T>("PATCH", path, body);
export const put = <T>(path: string, body?: unknown): Promise<T> => api<T>("PUT", path, body);
export const del = <T>(path: string): Promise<T> => api<T>("DELETE", path);
