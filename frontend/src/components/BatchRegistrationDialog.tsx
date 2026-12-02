import { useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/api/client";
import { batchRegistrations } from "@/api/service";
import type { AdminQuestionnaireTemplate, CustomAnswers } from "@/api/types";
import { AnswerPanel } from "./AnswerPanel";
import { RankedOptions } from "./RankedOptions";
import { Button } from "./ui/button";
import { Dialog, DialogContent } from "./ui/dialog";
import { Input, Select, Textarea } from "./ui/input";

interface Details {
  submit_time?: string;
  category_preferences?: string[];
  custom_answers?: CustomAnswers;
}

export function BatchRegistrationDialog({ template, onClose, onSaved }: {
  template: AdminQuestionnaireTemplate; onClose: () => void; onSaved: () => void;
}) {
  const [text, setText] = useState("");
  const [selected, setSelected] = useState("");
  const [details, setDetails] = useState<Record<string, Details>>({});
  const [busy, setBusy] = useState(false);
  const ids = text.trim().split(/\s+/).filter(Boolean);
  const id = ids.includes(selected) ? selected : ids[0] ?? "";
  const row = details[id] ?? {};
  const patch = (change: Details) => setDetails(prev => ({...prev, [id]: {...prev[id], ...change}}));
  const submit = async () => {
    if (!ids.length || new Set(ids).size !== ids.length) return toast.error("请输入学号并移除重复项");
    setBusy(true);
    try {
      const result = await batchRegistrations(template.questionnaire_id, ids.map(student_id => ({student_id, ...details[student_id]})));
      if (!result.success) return toast.error(result.message || "补录失败");
      toast.success(result.message);
      onSaved();
    } catch (error) { toast.error(errorMessage(error, "补录失败")); }
    finally { setBusy(false); }
  };
  return <Dialog open onOpenChange={open => { if (!open && !busy) onClose(); }}>
    <DialogContent title="批量补录报名" className="max-w-xl">
      <label>学生学号（每行一个，可粘贴一列）<Textarea rows={4} value={text} onChange={e => setText(e.target.value)} /></label>
      <p className="my-2 text-sm text-slate-600">{template.is_ended ? "已截止。本批统一使用录入时间。" : "报名时间留空时使用录入时间，填写时间按北京时间解释。"} 问卷答案可留空。缺少场次的报名标为“待补场次”，后续编辑时保留原报名时间。</p>
      {id && <details className="rounded border p-3"><summary>逐人补充时间与答案</summary>
        <Select aria-label="选择补录学生" value={id} onChange={e => setSelected(e.target.value)}>
          {Array.from(new Set(ids)).map(i => <option key={i}>{i}</option>)}
        </Select>
        {!template.is_ended && <label>报名时间<Input type="datetime-local" value={row.submit_time ?? ""} onChange={e => patch({submit_time:e.target.value})} /></label>}
        {template.record_categories.length > 1 && <div className="my-3">意向类别 <RankedOptions label="意向类别" options={template.record_categories} value={row.category_preferences ?? []} onChange={v => patch({category_preferences:v})} /></div>}
        {template.custom_questions.filter(q => q.question_type !== "description").map(q => <div key={q.question_id} className="my-3">
          <AnswerPanel question={{...q, required:false}} answer={row.custom_answers?.[q.question_id]?.answer} onChange={answer => {
            const answers = {...row.custom_answers};
            if (!answer.length) delete answers[q.question_id]; else answers[q.question_id] = {answer};
            patch({custom_answers:answers});
          }} />
        </div>)}
      </details>}
      <div className="mt-4 flex gap-2"><Button disabled={busy || !ids.length} onClick={submit}>补录 {ids.length} 人</Button>
        <Button variant="secondary" onClick={onClose} disabled={busy}>取消</Button></div>
    </DialogContent>
  </Dialog>;
}
