import { StrictMode, useEffect, useState, useSyncExternalStore, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { api, type GatewayEvent } from "./api";
import { num, Problem, useLoad, when } from "./common";
import { Editor } from "./Editor";
import { Inspector } from "./Inspector";
import { Result } from "./Result";
import "./styles.css";

function Experiments() {
  const { data, error } = useLoad(api.experiments, null);
  return (
    <>
      <h1>Experiments</h1>
      <p><a href="#/edit">New experiment</a></p>
      <Problem error={error} />
      {data && (data.experiments.length === 0 ? <p>None yet.</p> : (
        <table>
          <thead><tr><th>Id</th><th>Kind</th><th>Status</th><th>Hypothesis</th><th>Created</th><th /></tr></thead>
          <tbody>
            {data.experiments.map((e) => (
              <tr key={e.id}>
                <td>{e.id}</td><td>{e.kind}</td><td>{e.status}</td><td>{e.spec.hypothesis}</td>
                <td>{when(e.created_at)}</td>
                <td>
                  <a href={`#/edit/${e.id}`}>Spec</a>{" "}
                  <a href={`#/result/${e.id}`}>Result</a>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ))}
    </>
  );
}

function Import() {
  const [file, setFile] = useState<File>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const [done, setDone] = useState<Awaited<ReturnType<typeof api.importBundle>>>();
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!file) return;
    setBusy(true);
    setError(undefined);
    setDone(undefined);
    try {
      setDone(await api.importBundle(file));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <h1>Import a bundle</h1>
      <p>A zip of one finished <code>bundle-&lt;hash&gt;</code> directory. Its experiment must already be frozen here.</p>
      <form onSubmit={submit}>
        <label>Bundle zip <input type="file" accept=".zip" onChange={(e) => setFile(e.target.files?.[0])} /></label>{" "}
        <button disabled={!file || busy}>{busy ? "Importing…" : "Import"}</button>
      </form>
      <Problem error={error} />
      {done && (
        <p role="status">
          Imported <code>{done.bundle_hash.slice(0, 12)}</code> as {done.class}.{" "}
          <a href={`#/result/${done.experiment_id}`}>See the result</a>
        </p>
      )}
    </>
  );
}

function Live() {
  const [events, setEvents] = useState<GatewayEvent[]>([]);
  const [state, setState] = useState("connecting");
  const [error, setError] = useState<unknown>();
  useEffect(() => {
    let source: EventSource | undefined;
    let live = true;
    api.snapshot().then(
      (snapshot) => {
        if (!live) return;
        setEvents(snapshot.events);
        const last = snapshot.events.reduce((n, e) => Math.max(n, e.id), 0);
        source = new EventSource(`/api/gateway/events?after=${last}`);
        source.onopen = () => setState("live");
        source.onerror = () => setState("disconnected");
        source.onmessage = (m) => {
          const event: GatewayEvent = JSON.parse(m.data);
          setEvents((old) => [...old.filter((e) => e.id !== event.id), event].slice(-50));
        };
      },
      (err) => {
        if (!live) return;
        setError(err);
        setState("unavailable");
      },
    );
    return () => {
      live = false;
      source?.close();
    };
  }, []);
  return (
    <>
      <h1>Live gateway</h1>
      <p role="status">Stream: {state}. Cache signal is the router's intent, not an engine measurement.</p>
      <Problem error={error} />
      <div className="scroll">
        <table>
          <thead><tr><th>Time</th><th>Worker</th><th>Strategy</th><th>Reason</th><th>Signal</th><th>Outcome</th><th>TTFT ms</th><th>Total ms</th></tr></thead>
          <tbody>
            {[...events].reverse().map((e) => (
              <tr key={e.id}>
                <td>{when(e.ts)}</td><td>{e.worker_id}</td><td>{e.strategy}</td><td>{e.reason}</td>
                <td>{e.cache_signal}</td><td>{e.outcome}</td><td>{num(e.ttft_ms)}</td><td>{num(e.completion_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function App() {
  const hash = useSyncExternalStore(
    (notify) => {
      addEventListener("hashchange", notify);
      return () => removeEventListener("hashchange", notify);
    },
    () => location.hash,
  );
  const [, page = "", arg, bundle, run, other] = hash.split("/");
  const id = Number(arg) || undefined;
  return (
    <>
      <nav>
        <strong>Atlas Lab</strong>
        <a href="#/">Experiments</a>
        <a href="#/import">Import bundle</a>
        <a href="#/live">Live gateway</a>
      </nav>
      <main key={hash}>
        {page === "edit" ? <Editor id={id} />
          : page === "result" && id ? <Result id={id} />
          : page === "run" && id && bundle && run ? (
              <Inspector experiment={id} bundle={bundle} runId={decodeURIComponent(run)}
                otherId={other ? decodeURIComponent(other) : undefined} />
            )
          : page === "import" ? <Import />
          : page === "live" ? <Live />
          : <Experiments />}
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
