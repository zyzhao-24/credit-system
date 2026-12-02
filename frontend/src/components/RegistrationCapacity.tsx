import type { CapacityReason, StudentCapacity } from "@/api/types";
import { slotLabel } from "@/lib/questions";

const reasonLabels: Record<CapacityReason, string> = {
  total_full: "活动总名额已满",
  choices_full: "所选场次均已满",
};

function usage(assigned: number, limit: number) {
  return limit === 0 ? `已占 ${assigned} 人 · 不限人数` :
    `已占 ${assigned}/${limit} 人 · 剩余 ${Math.max(0, limit - assigned)} 人`;
}

export function RegistrationCapacity({ capacity, choices = [], reasons = [], label }: {
  capacity: StudentCapacity; choices?: string[]; reasons?: CapacityReason[]; label?: string;
}) {
  return <section className="my-3 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-700">
    <p className="flex flex-wrap justify-between gap-x-4"><strong>活动总名额</strong><span>{usage(capacity.assigned_count, capacity.max_participants)}</span></p>
    <ul className="mt-1 border-t border-slate-200 pt-1">
      {capacity.sessions.map(slot => {
        const preference = choices.indexOf(slot.id);
        return <li key={slot.id} className="flex flex-wrap justify-between gap-x-4 py-0.5">
          <span>{slotLabel(slot)}{preference >= 0 && <small className="ml-2 text-slate-500">第 {preference + 1} 志愿</small>}</span>
          <span>{usage(slot.assigned, slot.capacity)}</span>
        </li>;
      })}
    </ul>
    {reasons.length > 0 && <p className="mt-2 font-medium text-amber-800" role="status">
      {label}：{reasons.map(r => r === "choices_full" && !choices.length ? "全部场次均已满" : reasonLabels[r]).join("；")}。
    </p>}
  </section>;
}
