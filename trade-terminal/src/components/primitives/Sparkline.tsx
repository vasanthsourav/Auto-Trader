interface SparklineProps { data: number[]; color?: string; fill?: boolean; height?: number; stroke?: number; }
export default function Sparkline({ data, color = 'currentColor', fill = false, height = 32, stroke = 1.5 }: SparklineProps) {
  const w = 100;
  const min = Math.min(...data), max = Math.max(...data);
  const range = max - min || 1;
  const pts = data.map((v, i) => [( i / (data.length - 1)) * w, height - ((v - min) / range) * (height - 2) - 1]);
  const d = 'M ' + pts.map(p => p.join(' ')).join(' L ');
  const a = d + ` L ${w} ${height} L 0 ${height} Z`;
  return (
    <svg viewBox={`0 0 ${w} ${height}`} width="100%" height={height} preserveAspectRatio="none">
      {fill && <path d={a} fill={color} opacity="0.12" />}
      <path d={d} fill="none" stroke={color} strokeWidth={stroke} strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  );
}
