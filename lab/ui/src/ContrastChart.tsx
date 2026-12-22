// One series, so one hue and no legend: the row label carries identity and a table repeats
// every value.
import type { Contrast } from "./api";

const ROW = 24;
const LEFT = 250;
const PLOT = 520;
const WIDTH = LEFT + PLOT + 20;

export const label = (c: Contrast) => `${c.workload} @ ${c.rate}: ${c.arm} vs ${c.baseline}`;
export const signed = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(1)}%`;

export function ContrastChart(props: {
  rows: Contrast[];
  band: number | null;
  threshold: number | null; // signed % on the difference axis, predicted metric only
}) {
  const { rows, band, threshold } = props;
  const reach = Math.max(
    1,
    band ?? 0,
    Math.abs(threshold ?? 0),
    ...rows.flatMap((r) => r.ci_pct.map(Math.abs)),
  ) * 1.1;
  const x = (v: number) => LEFT + PLOT / 2 + (v / reach) * (PLOT / 2);
  const height = rows.length * ROW + 24;
  return (
    <svg viewBox={`0 0 ${WIDTH} ${height}`} role="img" className="chart"
      aria-label="Median paired difference per condition with 95% confidence interval. The table below has the values.">
      {band !== null && (
        <rect className="band" x={x(-band)} width={x(band) - x(-band)} y={0} height={rows.length * ROW}>
          <title>{`A/A noise band ±${band.toFixed(1)}%`}</title>
        </rect>
      )}
      <line className="zero" x1={x(0)} x2={x(0)} y1={0} y2={rows.length * ROW} />
      {threshold !== null && (
        <line className="threshold" x1={x(threshold)} x2={x(threshold)} y1={0} y2={rows.length * ROW}>
          <title>{`predicted threshold ${signed(threshold)}`}</title>
        </line>
      )}
      {rows.map((r, i) => {
        const y = i * ROW + ROW / 2;
        return (
          <g key={label(r)} className={r.predicted ? "predicted" : undefined}>
            <title>{`${label(r)}: ${signed(r.median_pct)}, CI ${signed(r.ci_pct[0])} to ${signed(r.ci_pct[1])}, ${r.diffs.length} blocks`}</title>
            <rect className="hit" x={0} y={i * ROW} width={WIDTH} height={ROW} />
            <text x={LEFT - 10} y={y + 4} textAnchor="end">
              {r.predicted ? "★ " : ""}{label(r)}
            </text>
            <line className="whisker" x1={x(r.ci_pct[0])} x2={x(r.ci_pct[1])} y1={y} y2={y} />
            <circle cx={x(r.median_pct)} cy={y} r={5} />
          </g>
        );
      })}
      {[-reach / 1.1, 0, reach / 1.1].map((v) => (
        <text key={v} x={x(v)} y={height - 6} textAnchor="middle" className="tick">{signed(v)}</text>
      ))}
    </svg>
  );
}
