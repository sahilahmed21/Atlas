import { useState } from "react";
import template from "../../experiments/routing-main.draft.json";
import { api, type ExperimentDetail } from "./api";
import { Problem, useLoad } from "./common";

export function Editor({ id }: { id?: number }) {
  const { data, error, reload } = useLoad(
    () => (id ? api.experiment(id) : Promise.resolve(undefined)),
    id,
  );
  if (id && !data) return <Problem error={error} />;
  return <Form key={id ?? "new"} experiment={data} reload={reload} />;
}

const pretty = (spec: unknown) => JSON.stringify(spec, null, 2);

function Form({ experiment, reload }: { experiment?: ExperimentDetail; reload: () => void }) {
  const stored = pretty(experiment?.spec ?? template);
  const [text, setText] = useState(stored);
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const frozen = !!experiment && experiment.status !== "draft";
  const unsaved = !experiment || text !== stored;

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(undefined);
    try {
      await action();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const save = () =>
    run(async () => {
      const spec = JSON.parse(text);
      if (!experiment) location.hash = `#/edit/${(await api.create(spec)).id}`;
      else {
        setText(pretty((await api.update(experiment.id, spec)).spec));
        reload();
      }
    });

  const freeze = () => {
    if (!confirm("Freeze this spec? A frozen experiment can never be edited or deleted.")) return;
    return run(async () => {
      await api.freeze(experiment!.id);
      reload();
    });
  };

  const budget = experiment?.budget;
  return (
    <>
      <h1>{experiment ? `Experiment ${experiment.id}` : "New experiment"}</h1>
      {frozen && (
        <p>
          Frozen. Spec hash <code>{experiment.spec_hash}</code>.{" "}
          <a href={`#/result/${experiment.id}`}>Result</a>
        </p>
      )}
      <label htmlFor="spec">Spec (JSON){frozen ? ", read only" : ""}</label>
      <textarea id="spec" spellCheck={false} readOnly={frozen} value={text}
        onChange={(e) => setText(e.target.value)} />
      {!frozen && (
        <p>
          <button onClick={save} disabled={busy || !unsaved}>Save draft</button>{" "}
          <button onClick={freeze} disabled={busy || unsaved}>Freeze</button>
          {experiment && unsaved && " Save before freezing."}
        </p>
      )}
      {budget && (
        <section>
          <h2>Budget estimate (saved spec)</h2>
          <p>
            {budget.blocks} blocks × {budget.cells_per_block} cells, {budget.requests} requests,
            about {budget.load_seconds < 3600
              ? `${Math.ceil(budget.load_seconds / 60)} min`
              : `${(budget.load_seconds / 3600).toFixed(1)} h`} of load. Model download, server
            start-up and reset probes are extra.
          </p>
        </section>
      )}
      <Problem error={error} />
    </>
  );
}
