import type { QuestionnaireSlot } from "@/api/types";
import { Input, Select } from "./ui/input";
import { Button } from "./ui/button";

export function QuestionnaireSessionEditor({value, onChange, records = [], lockedIds = []}: {
  value: QuestionnaireSlot[]; onChange: (value: QuestionnaireSlot[]) => void;
  records?: {record_id: string; record_name: string}[];
  lockedIds?: string[];
}) {
  const change = (id: string, patch: Partial<QuestionnaireSlot>) =>
    onChange(value.map(s => s.id === id ? {...s, ...patch} : s));
  return <fieldset className="my-3 space-y-3"><legend className="font-semibold">问卷场次</legend>
    {value.map((s,i) => <fieldset key={s.id} disabled={lockedIds.includes(s.id)} className="grid grid-cols-2 gap-2 rounded-lg border border-slate-200 p-3">
      {lockedIds.includes(s.id) && <legend className="text-xs text-slate-600">本场已有学生签到，场次设置已锁定</legend>}
      <label>场次名称<Input value={s.name} placeholder={value.length === 1 ? "未命名场次" : "场次名称"} onChange={e => change(s.id, {name:e.target.value})}/></label>
      <label>最大人数<Input type="number" min={0} value={s.capacity} onChange={e => change(s.id, {capacity:Number(e.target.value)})}/></label>
      <label>场次时间（北京时间）<Input type="datetime-local" value={s.time} onChange={e => change(s.id,{time:e.target.value})}/></label>
      <label>绑定记录<Select value={s.record_id} onChange={e => change(s.id,{record_id:e.target.value})}>
        <option value="">未绑定</option>{records.map(r => <option key={r.record_id} value={r.record_id}>{r.record_name}</option>)}
      </Select></label>
      {value.length > 1 && <Button size="sm" variant="secondary" onClick={() => onChange(value.filter((_,k) => k !== i))}>移除此场</Button>}
    </fieldset>)}
    <p className="text-xs text-slate-600">0 人表示不限。只有一个场次时自动选入；可在创建活动记录后绑定。</p>
    <Button size="sm" variant="secondary" onClick={() => onChange([...value.map(s => s.name || lockedIds.includes(s.id) ? s : {...s,name:"场次 1"}),
      {id:crypto.randomUUID(),name:`场次 ${value.length+1}`,capacity:0,record_id:"",time:""}])}>添加场次</Button>
  </fieldset>;
}
