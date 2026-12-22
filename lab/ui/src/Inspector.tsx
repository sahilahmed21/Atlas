import { api, type Run, type RunStep } from "./api";
import { num, Problem, useLoad } from "./common";

/** What the model did at a step. Ids, timing and request hashes differ between any two runs. */
const said = (s: RunStep | undefined) =>
  JSON.stringify(s ? [s.message, s.error, s.tool_results] : null);

export function Inspector({ experiment, bundle, runId, otherId }:
  { experiment: number; bundle: string; runId: string; otherId?: string }) {
  const { data, error } = useLoad(async () => {
    const [run, other, analysis] = await Promise.all([
      api.run(bundle, runId),
      otherId ? api.run(bundle, otherId) : Promise.resolve(undefined),
      api.evalAnalysis(experiment),
    ]);
    return { run, other, analysis };
  }, `${bundle} ${runId} ${otherId}`);
  if (!data) return <Problem error={error} />;
  const { run, other, analysis } = data;
  const count = Math.max(run.steps.length, other?.steps.length ?? 0);
  const steps = Array.from({ length: count }, (_, i) => i);
  const diverges = other ? steps.find((i) => said(run.steps[i]) !== said(other.steps[i])) : undefined;
  const base = `#/run/${experiment}/${bundle}/${encodeURIComponent(runId)}`;
  return (
    <>
      <h1>Run <code>{runId}</code></h1>
      <p><a href={`#/result/${experiment}`}>Back to the result</a></p>
      <label>
        Compare with{" "}
        <select name="other" value={otherId ?? ""} onChange={(e) => {
          location.hash = e.target.value ? `${base}/${encodeURIComponent(e.target.value)}` : base;
        }}>
          <option value="">nothing</option>
          {analysis.trials.filter((t) => t.bundle === bundle && t.run_id && t.run_id !== runId)
            .map((t) => <option key={t.run_id} value={t.run_id!}>{t.run_id}</option>)}
        </select>
      </label>
      {other && (
        <p role="status">
          {diverges === undefined ? "Both runs did the same thing at every step."
            : `The runs first differ at step ${diverges}.`}
        </p>
      )}
      {count === 0 && <p>No recorded steps.</p>}
      {steps.map((i) => (
        <section key={i}>
          <h2>Step {i}{i === diverges ? " (first difference)" : ""}</h2>
          <div className={other ? "pair" : undefined}>
            <Step run={run} index={i} />
            {other && <Step run={other} index={i} />}
          </div>
        </section>
      ))}
    </>
  );
}

function Step({ run, index }: { run: Run; index: number }) {
  const s = run.steps[index];
  if (!s) return <div className="note">{run.run_id}: no step {index}</div>;
  return (
    <div>
      <p className="note">
        {run.run_id}: HTTP {s.resp_status}, {s.outcome}{s.fault ? `, injected fault ${s.fault}` : ""},{" "}
        {num(s.completion_ms)} ms, tokens {s.prompt_tokens ?? "–"} in / {s.completion_tokens ?? "–"} out
      </p>
      {s.tool_results?.map((r, i) => <pre key={i}>tool result: {r}</pre>)}
      {s.message?.content && <pre>{s.message.content}</pre>}
      {s.message?.tool_calls.map((c, i) => <pre key={i}>{c.name}({c.arguments})</pre>)}
      {s.error && <pre>error: {s.error}</pre>}
    </div>
  );
}
