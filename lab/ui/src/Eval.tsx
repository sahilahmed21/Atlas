import { type EvalAnalysis, type Trial } from "./api";
import { num } from "./common";

const pct = (v: number) => `${(100 * v).toFixed(1)}%`;
const signed = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(1)}`;
type Metric = EvalAnalysis["arms"][number]["strict"]["pass_at_1"];
const metric = (m: Metric) => (m ? `${pct(m.mean)} (${pct(m.ci95[0])} to ${pct(m.ci95[1])})` : "–");
const counts = (c: Record<string, number>) =>
  Object.entries(c).map(([name, n]) => `${name} ${n}`).join(", ") || "none";
const runHref = (experiment: number, t: Trial) =>
  `#/run/${experiment}/${t.bundle}/${encodeURIComponent(t.run_id ?? "")}`;

export function EvalEvidence({ experiment, analysis }: { experiment: number; analysis: EvalAnalysis }) {
  const { arms, gates, contrast, trials, k } = analysis;
  const tasks = [...new Set(trials.map((t) => t.task))];
  return (
    <>
      <p className={`verdict ${analysis.verdict}`}>Verdict: <strong>{analysis.verdict}</strong></p>
      {contrast && (
        <p>
          {contrast.arm} minus {contrast.baseline}, {contrast.metric}, {contrast.grader} grader:{" "}
          {signed(contrast.delta_points)} points (95% CI {signed(contrast.ci_points[0])} to{" "}
          {signed(contrast.ci_points[1])}), paired over {contrast.tasks} tasks.
        </p>
      )}

      <h2>Validity</h2>
      {analysis.validity.length === 0 ? <p>No problems found.</p> : (
        <ul>{analysis.validity.map((v, i) => <li key={i}>{v.problem}</li>)}</ul>
      )}

      <h2>Arms</h2>
      <p className="note">
        Mean over tasks with {k} scored trials, with a bootstrap 95% CI. Primary grader:{" "}
        {analysis.grader_primary}, version {analysis.grader_version}. Infrastructure outcomes are
        not scored.
      </p>
      <div className="scroll">
        <table>
          <thead>
            <tr><th>Arm</th><th>Grader</th><th>Tasks</th><th>pass@1</th><th>pass^{k}</th></tr>
          </thead>
          <tbody>
            {arms.flatMap((a) => (["strict", "normalized"] as const).map((grader) => (
              <tr key={`${a.arm} ${grader}`}>
                <td>{a.arm}</td><td>{grader}</td><td>{a[grader].tasks}</td>
                <td>{metric(a[grader].pass_at_1)}</td><td>{metric(a[grader].pass_hat_k)}</td>
              </tr>
            )))}
          </tbody>
        </table>
      </div>
      <table>
        <thead><tr><th>Arm</th><th>Scored / run</th><th>Unscored</th><th>Failure tags</th></tr></thead>
        <tbody>
          {arms.map((a) => (
            <tr key={a.arm}>
              <td>{a.arm}</td><td>{a.scored} / {a.trials}</td>
              <td>{counts(a.unscored)}</td><td>{counts(a.failure_tags)}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h2>Regression gate (pass^{k})</h2>
      <div className="scroll">
        <table>
          <thead>
            <tr>
              <th>Candidate vs baseline</th><th>Grader</th><th>Delta (points)</th><th>95% CI</th>
              <th>Gate</th><th>Skipped tasks</th>
            </tr>
          </thead>
          <tbody>
            {gates.map((g) => (
              <tr key={`${g.candidate} ${g.grader}`}>
                <td>{g.candidate} vs {g.baseline}</td><td>{g.grader}</td>
                <td>{num(100 * g.delta)}</td><td>{num(100 * g.lo)} to {num(100 * g.hi)}</td>
                <td>{g.passed ? "pass" : "fail"}</td><td>{g.skipped.join(", ") || "none"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h2>Trials</h2>
      <p className="note">
        ✓ pass, ✗ fail ({analysis.grader_primary} grader). A status name means not scored. Each mark
        opens the run.
      </p>
      {arms.map((a) => (
        <div key={a.arm} className="scroll">
          <table>
            <caption>{a.arm}</caption>
            <thead>
              <tr><th>Task</th>{Array.from({ length: k }, (_, i) => <th key={i}>{i + 1}</th>)}</tr>
            </thead>
            <tbody>
              {tasks.map((task) => (
                <tr key={task}>
                  <td>{task}</td>
                  {Array.from({ length: k }, (_, i) => {
                    const t = trials.find((x) => x.arm === a.arm && x.task === task && x.trial === i);
                    if (!t) return <td key={i}>–</td>;
                    const mark = !t.scored ? t.status
                      : t[`passed_${analysis.grader_primary}`] ? "✓" : "✗";
                    return (
                      <td key={i}>
                        <a href={runHref(experiment, t)} title={t.tags.join(", ")}
                          aria-label={`${a.arm} ${task} trial ${i + 1}: ${mark}`}>{mark}</a>
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </>
  );
}
