// The only place the UI talks to the Lab. The session is an HttpOnly cookie, so no key is ever
// held in JavaScript or put in a URL.
import type { components } from "./schema";

type S = components["schemas"];
export type Experiment = S["Experiment"];
export type ExperimentDetail = S["ExperimentDetail"];
export type Analysis = S["Analysis"];
export type EvalAnalysis = S["EvalAnalysis"];
export type Trial = S["Trial"];
export type Run = S["Run"];
export type RunStep = S["RunStep"];
export type Contrast = S["Contrast"];
export type Cell = S["Cell"];
export type GatewayEvent = S["GatewayEvent"];

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
  ) {
    super(message);
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { credentials: "same-origin", ...init });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const e = body?.error;
    throw new ApiError(res.status, e?.code ?? "http_error", e?.message ?? res.statusText, e?.details);
  }
  return body as T;
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "content-type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  signIn: (token: string) => call<unknown>("/api/session", json("POST", { token })),
  experiments: () => call<S["ExperimentList"]>("/api/experiments"),
  experiment: (id: number) => call<ExperimentDetail>(`/api/experiments/${id}`),
  create: (spec: Record<string, unknown>) =>
    call<Experiment>("/api/experiments", json("POST", { spec })),
  update: (id: number, spec: Record<string, unknown>) =>
    call<Experiment>(`/api/experiments/${id}`, json("PATCH", { spec })),
  freeze: (id: number) => call<S["FreezeResult"]>(`/api/experiments/${id}/freeze`, { method: "POST" }),
  analysis: (id: number) => call<Analysis>(`/api/experiments/${id}/analysis`),
  evalAnalysis: (id: number) => call<EvalAnalysis>(`/api/experiments/${id}/analysis`),
  run: (bundle: string, runId: string) =>
    call<Run>(`/api/bundles/${bundle}/runs/${encodeURIComponent(runId)}?content=true&limit=500`),
  importBundle: (zip: File) =>
    call<S["ImportResult"]>("/api/bundles", {
      method: "POST",
      headers: { "content-type": "application/zip" },
      body: zip,
    }),
  snapshot: () => call<S["GatewaySnapshot"]>("/api/gateway/snapshot?limit=50"),
};
