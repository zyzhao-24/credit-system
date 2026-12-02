interface RankedOptionsProps {
  options: string[];
  value: string[];
  onChange: (value: string[]) => void;
  label: string;
  full?: boolean;
  labels?: Record<string, string>;
}

export function RankedOptions({ options, value, onChange, label, full, labels = {} }: RankedOptionsProps) {
  const move = (index: number, offset: number) => {
    const next = [...value];
    [next[index], next[index + offset]] = [next[index + offset], next[index]];
    onChange(next);
  };
  return <span className="ranked-options mt-2 inline-flex w-full flex-col gap-1.5 align-middle" aria-label={label}>
    {value.map((option, i) => (
      <span key={option} className="inline-flex min-h-9 items-center gap-1 rounded-md border border-slate-200 bg-slate-50 px-2 text-sm">
        <strong className="mr-1 text-xs tabular-nums text-slate-500">{i + 1}</strong><span className="flex-1">{labels[option] ?? option}</span>
        <button type="button" aria-label={`上移 ${labels[option] ?? option}`} disabled={!i} onClick={() => move(i, -1)}>↑</button>
        <button type="button" aria-label={`下移 ${labels[option] ?? option}`} disabled={i + 1 === value.length} onClick={() => move(i, 1)}>↓</button>
        {!full && <button type="button" aria-label={`移除 ${labels[option] ?? option}`} onClick={() => onChange(value.filter(v => v !== option))}>×</button>}
      </span>
    ))}
    {!full && value.length < options.length && <select aria-label={label} value="" className="rounded border bg-white px-2 py-1 text-sm"
      onChange={e => onChange([...value, e.target.value])}>
      <option value="" disabled>选择第 {value.length + 1} 位选项</option>
      {options.filter(v => !value.includes(v)).map(v => <option key={v} value={v}>{labels[v] ?? v}</option>)}
    </select>}
  </span>;
}
