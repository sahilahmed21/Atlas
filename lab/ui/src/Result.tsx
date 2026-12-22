import { Fragment, useState } from "react";
import { api, type Analysis, type Cell, type ExperimentDetail } from "./api";
import { num, Problem, useLoad, when } from "./common";
import { ContrastChart, label, signed } from "./ContrastChart";
import { EvalEvidence } from "./Eval";

const METRICS = ["p95_ttft_ms", "p50_ttft_ms", "p95_latency_ms", "p50_latency_ms",
  "engine_hit_pct"] as const;

export function Result({ id }: { id: number }) {
  const { data, error } = useLoad(async () => {
    const experiment = await api.experiment(id);
    const ready = experiment.status !== "draft";
    const analysis = ready && experiment.kind === "routing" ? await api.analysis(id) : null;
    const evals = ready && experiment.kind === "eval" ? await api.evalAnalysis(id) : null;
    return { experiment, analysis, evals };
  }, id);
  if (!data) return <Problem error={error} />;
  const { experiment, analysis, evals } = data;
  return (
    <>
      <h1>Experiment {experiment.id}: {experiment.kind} result</h1>
      <Preregistration experiment={experiment} />
      {analysis && experiment.bundles.length > 0 ? (
        <Evidence experiment={experiment} analysis={analysis} />
      ) : evals && experiment.bundles.length > 0 ? (
        <>
          <EvalEvidence experiment={experiment.id} analysis={evals} />
          <Environments experiment={experiment} />
        </>
      ) : (
        <p>
          {experiment.status === "draft" ? "A draft has no result. " : "No bundle imported yet. "}
          <a href={`#/edit/${experiment.id}`}>Open the spec</a>
        </p>
      )}
      <Jobs experiment={experiment} />
    </>
  );
}

function Preregistration({ experiment }: { experiment: ExperimentDetail }) {
  const spec = experiment.spec;
  if (spec.kind === "eval") {
    const q = spec.prediction;
    return (
      <section>
        <p>{spec.hypothesis}</p>
        <p>
          Prediction: <strong>{q.contrast[0]}</strong> has {q.direction} {q.metric} than{" "}
          <strong>{q.contrast[1]}</strong> by at least {q.threshold_points} points. {spec.tasks.length}{" "}
          tasks, {spec.k} trials each, temperature {spec.temperature}. Status {experiment.status}
          {experiment.frozen_at ? ` since ${when(experiment.frozen_at)}` : ""}.
        </p>
      </section>
    );
  }
  const p = spec.prediction!;
  return (
    <section>
      <p>{spec.hypothesis}</p>
      <p>
        Prediction: <strong>{p.contrast[0]}</strong> has {p.direction} {p.metric} than{" "}
        <strong>{p.contrast[1]}</strong> by at least {p.threshold_pct}% on {p.condition.workload} at
        rate {p.condition.rate}. Status {experiment.status}
        {experiment.frozen_at ? ` since ${when(experiment.frozen_at)}` : ""}.
      </p>
    </section>
  );
}

function Evidence({ experiment, analysis }: { experiment: ExperimentDetail; analysis: Analysis }) {
  const spec = experiment.spec;
  const prediction = spec.kind !== "eval" ? spec.prediction : undefined;
  const [metric, setMetric] = useState<string>(prediction?.metric ?? METRICS[0]);
  const rows = analysis.contrasts.filter((c) => c.metric === metric);
  const band = analysis.aa_band[metric]?.band_pct ?? null;
  const isPredicted = metric === prediction?.metric;
  const threshold = isPredicted
    ? (prediction.direction === "lower" ? -1 : 1) * prediction.threshold_pct : null;
  return (
    <>
      <p className={`verdict ${analysis.verdict}`}>Verdict: <strong>{analysis.verdict}</strong></p>

      <h2>Validity</h2>
      {analysis.validity.length === 0 ? <p>No problems found.</p> : (
        <ul>
          {analysis.validity.map((v, i) => (
            <li key={i}>
              {v.block === null ? "experiment" : `block ${v.block}`}
              {v.cell ? `, ${v.cell}` : ""}: {v.problem}
            </li>
          ))}
        </ul>
      )}

      <h2>Paired difference from baseline</h2>
      <label>
        Metric{" "}
        <select name="metric" value={metric} onChange={(e) => setMetric(e.target.value)}>
          {METRICS.map((m) => <option key={m}>{m}</option>)}
        </select>
      </label>
      {rows.length === 0 ? <p>No valid paired blocks for this metric.</p> : (
        <>
          <p className="note">
            Dot: median over blocks of the paired % difference. Line: bootstrap 95% CI. Shaded:
            A/A noise band{band === null ? " (not available)" : ` ±${num(band)}%`}, measured only at
            the predicted condition.{isPredicted && " Dashed: predicted threshold. ★: predicted contrast."}
          </p>
          <ContrastChart rows={rows} band={band} threshold={threshold} />
          <table>
            <thead><tr><th>Contrast</th><th>Median</th><th>95% CI</th><th>Blocks</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={label(r)}>
                  <td>{r.predicted ? "★ " : ""}{label(r)}</td>
                  <td>{signed(r.median_pct)}</td>
                  <td>{signed(r.ci_pct[0])} to {signed(r.ci_pct[1])}</td>
                  <td>{r.diffs.length}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      <Cells cells={analysis.cells} />
      <Environments experiment={experiment} />
    </>
  );
}

const median = (values: (number | null)[]) => {
  const v = values.filter((x): x is number => x !== null).sort((a, b) => a - b);
  return v.length ? (v[Math.floor((v.length - 1) / 2)] + v[Math.ceil((v.length - 1) / 2)]) / 2 : null;
};

function Cells({ cells }: { cells: Cell[] }) {
  const groups = new Map<string, Cell[]>();
  for (const c of cells) {
    const key = c.cell.split("|").join(" · ");
    groups.set(key, [...(groups.get(key) ?? []), c]);
  }
  const metrics = ["p50_ttft_ms", "p95_ttft_ms", "p50_latency_ms", "p95_latency_ms",
    "engine_hit_pct"] as const;
  const head = metrics.map((m) => <th key={m}>{m}</th>);
  return (
    <>
      <h2>Cells</h2>
      <p className="note">
        Median over valid blocks. engine_hit_pct comes from the engine's prefix-cache counters,
        not from the router's signal.
      </p>
      <div className="scroll">
        <table>
          <thead><tr><th>Cell</th><th>Valid blocks</th><th>Errors</th>{head}</tr></thead>
          <tbody>
            {[...groups].sort(([a], [b]) => a.localeCompare(b)).map(([name, group]) => {
              const valid = group.filter((c) => c.valid);
              return (
                <tr key={name}>
                  <td>{name}</td>
                  <td>{valid.length}/{group.length}</td>
                  <td>{group.reduce((n, c) => n + c.errors, 0)}</td>
                  {metrics.map((m) => <td key={m}>{num(median(valid.map((c) => c[m])))}</td>)}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <details>
        <summary>Every block ({cells.length} rows)</summary>
        <div className="scroll">
          <table>
            <thead><tr><th>Block</th><th>Cell</th><th>Valid</th><th>Requests</th>{head}</tr></thead>
            <tbody>
              {cells.map((c) => (
                <tr key={`${c.block} ${c.cell}`}>
                  <td>{c.block}</td><td>{c.cell}</td><td>{c.valid ? "yes" : "no"}</td>
                  <td>{c.requests}</td>
                  {metrics.map((m) => <td key={m}>{num(c[m])}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </>
  );
}

function Environments({ experiment }: { experiment: ExperimentDetail }) {
  return (
    <>
      <h2>Environment</h2>
      {experiment.bundles.map((b) => {
        const e = b.environment;
        const kv = [...new Set(e.replicas.map((r) => `${r.num_gpu_blocks} blocks × ${r.block_size}`))];
        return (
          <details key={b.hash} open={experiment.bundles.length === 1}>
            <summary>
              <code>{b.hash.slice(0, 12)}</code> {b.class}, {e.target}, imported {when(b.imported_at)}
            </summary>
            <dl>
              <dt>Bundle hash</dt><dd><code>{b.hash}</code></dd>
              <dt>GPUs</dt><dd>{e.gpus.join(", ") || "none"} (driver {e.driver ?? "–"})</dd>
              <dt>KV cache per replica</dt><dd>{kv.join("; ") || "not recorded"}</dd>
              <dt>Git</dt>
              <dd>{e.git ? `${e.git.sha ?? "unknown"}${e.git.dirty ? " (dirty)" : ""}` : "not recorded"}</dd>
              <dt>Tokenizer sha256</dt><dd>{e.tokenizer_sha256 ?? "not recorded"}</dd>
              {e.arm_servers?.map((s) => (
                <Fragment key={s.arm}>
                  <dt>Model server, {s.arm}</dt>
                  <dd>
                    {s.model} at <code>{s.revision.slice(0, 12)}</code>, vLLM {s.vllm_version},
                    tokenizer <code>{s.tokenizer_sha256.slice(0, 12)}</code>
                  </dd>
                </Fragment>
              ))}
              <dt>Foreign GPU processes</dt><dd>{e.foreign_processes?.join(", ") || "none recorded"}</dd>
              <dt>Resolved workload</dt><dd><code>{JSON.stringify(e.resolved_workload)}</code></dd>
            </dl>
          </details>
        );
      })}
    </>
  );
}

function Jobs({ experiment }: { experiment: ExperimentDetail }) {
  if (!experiment.jobs.length) return null;
  return (
    <>
      <h2>Local runner jobs</h2>
      <table>
        <thead><tr><th>Job</th><th>Status</th><th>Started</th><th>Error</th></tr></thead>
        <tbody>
          {experiment.jobs.map((j) => (
            <tr key={j.id}>
              <td>{j.id}</td><td>{j.status}</td><td>{when(j.created_at)}</td><td>{j.error ?? ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
