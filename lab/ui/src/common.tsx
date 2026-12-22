import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, ApiError } from "./api";

/** Load once per key; `reload` after a write. */
export function useLoad<T>(load: () => Promise<T>, key: unknown) {
  const [state, set] = useState<{ data?: T; error?: unknown }>({});
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    load().then(
      (data) => live && set({ data }),
      (error) => live && set({ error }),
    );
    return () => {
      live = false;
    };
  }, [key, tick]);
  return { ...state, reload: useCallback(() => setTick((t) => t + 1), []) };
}

export function Problem({ error }: { error: unknown }) {
  if (!error) return null;
  if (error instanceof ApiError && error.status === 401) return <SignIn />;
  const details = error instanceof ApiError ? error.details : undefined;
  return (
    <div className="problem" role="alert">
      <strong>{error instanceof ApiError ? error.code : "error"}</strong>:{" "}
      {error instanceof Error ? error.message : String(error)}
      {details ? <pre>{JSON.stringify(details, null, 2)}</pre> : null}
    </div>
  );
}

function SignIn() {
  const [token, setToken] = useState("");
  const [error, setError] = useState<string>();
  async function submit(e: FormEvent) {
    e.preventDefault();
    try {
      await api.signIn(token);
      location.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  }
  return (
    <form onSubmit={submit}>
      <label>
        Lab token <input type="password" value={token} onChange={(e) => setToken(e.target.value)} />
      </label>{" "}
      <button>Sign in</button> {error && <span role="alert">{error}</span>}
    </form>
  );
}

export const num = (v: number | null | undefined, digits = 1) =>
  v === null || v === undefined ? "–" : v.toFixed(digits);
export const when = (t: number) => new Date(t * 1000).toLocaleString();
