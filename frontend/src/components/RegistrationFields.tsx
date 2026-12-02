import { RankedOptions } from "./RankedOptions";

import type { RegistrationSlot } from "@/api/types";
import { completeOrder, slotLabel } from "@/lib/questions";

export function RegistrationFields({ slots, choices, categories, preferences, onChoices, onPreferences, locked = false }: {
  slots: RegistrationSlot[]; choices: string[]; categories: string[]; preferences: string[];
  onChoices: (v: string[]) => void; onPreferences: (v: string[]) => void; locked?: boolean;
}) {
  const labels = Object.fromEntries(slots.map(s => [s.id,slotLabel(s)]));
  return <div className="grid gap-3 sm:grid-cols-2">
    {slots.length > 1 && <section className="registration-question">
      <h3 className="question-label">活动场次</h3>
      {!locked ? <><p>按志愿顺序选择能参加的场次，至少选一项。</p>
        <RankedOptions label="场次志愿" options={slots.map(s => s.id)} labels={labels} value={choices} onChange={onChoices}/></>
        : <p>{choices.map(id => labels[id]).join(" → ") || "待补场次"}</p>}
    </section>}
    {(slots.length > 0 || categories.length > 0) && <section className="registration-question">
      <h3 className="question-label">意向学分类别</h3>
      {categories.length > 1 ? <><p>请为所选场次涉及的所有类别排序，仅供故障时人工统计。</p>
        <RankedOptions full label="意向类别" options={categories} value={completeOrder(categories, preferences)} onChange={onPreferences}/></>
        : <p>{categories[0] || "无适用类别"}</p>}
    </section>}
  </div>;
}
