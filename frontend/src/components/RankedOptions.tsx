interface RankedOptionsProps {
  options: string[];
  value: string[];
  onChange: (value: string[]) => void;
  label: string;
}

export function RankedOptions({ options, value, onChange, label }: RankedOptionsProps) {
  const move = (index: number, offset: number) => {
    const next = [...value];
    [next[index], next[index + offset]] = [next[index + offset], next[index]];
    onChange(next);
  };
  return <span className="inline-flex max-w-full flex-col gap-1.5 align-middle" aria-label={label}>
    {value.map((option, i) => (
      <span key={option} className="inline-flex items-center gap-2 rounded bg-slate-50 px-2 text-sm">
        <strong>{i + 1}.</strong><span className="flex-1">{option}</span>
        <button type="button" aria-label={`上移 ${option}`} disabled={!i} onClick={() => move(i, -1)}>↑</button>
        <button type="button" aria-label={`下移 ${option}`} disabled={i + 1 === value.length} onClick={() => move(i, 1)}>↓</button>
        <button type="button" aria-label={`移除 ${option}`} onClick={() => onChange(value.filter(v => v !== option))}>×</button>
      </span>
    ))}
    {value.length < options.length && <select aria-label={label} value="" className="rounded border bg-white px-2 py-1 text-sm"
      onChange={e => onChange([...value, e.target.value])}>
      <option value="" disabled>选择第 {value.length + 1} 位选项</option>
      {options.filter(v => !value.includes(v)).map(v => <option key={v}>{v}</option>)}
    </select>}
  </span>;
}
