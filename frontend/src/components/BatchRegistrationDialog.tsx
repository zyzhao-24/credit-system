import type { AdminQuestionnaireTemplate } from "@/api/types";
import { datetimeExample, slotLabel } from "@/lib/questions";
import { BatchXlsxDialog } from "./BatchXlsxDialog";

export function BatchRegistrationDialog({ template, onClose, onSaved }: {
  template: AdminQuestionnaireTemplate; onClose: () => void; onSaved: () => void;
}) {
  const questions = template.custom_questions.filter(q => q.question_type !== "description");
  return <BatchXlsxDialog title="批量补录报名" endpoint={`/api/admin/questionnaire/${template.questionnaire_id}/registrations/batch`}
    onClose={onClose} onApplied={onSaved}>
    <p>问卷：{template.title}。每行一名学生，学号必填。{template.is_ended ?
      "已截止，统一按录入时间补录。" : "报名时间按北京时间填写，例如 2026-12-02 09:30；留空使用录入时间。"}</p>
    {template.sessions.length > 1 && <p>在能参加的场次列内按意愿填写 1、2……，其余留空；全部留空标记为“待补场次”。</p>}
    {template.sessions.length === 1 && <p>唯一场次“{slotLabel(template.sessions[0])}”会自动选入。</p>}
    {template.record_categories.length > 0 && <p>如填写类别顺位，请为所选场次涉及的全部类别连续编号。全部留空时使用默认顺序。</p>}
    {questions.length > 0 && <details><summary>问卷答案填写方式（可留空）</summary><ul className="list-disc pl-5">
      {questions.map(q => <li key={q.question_id}>{q.question_text}：{q.question_type === "datetime" ?
        datetimeExample(q) : q.question_type === "yes_no" ? "是 / 否" : q.options?.length ?
        q.options.join("、") + (["ranking","multiple_choice"].includes(q.question_type) ? "（多个值用顿号分隔，顺序即所填顺位）" : "") :
        q.question_type === "rating" ? `1 至 ${q.max_rating}` : q.question_type === "date" ? "YYYY-MM-DD" : "填写答案"}</li>)}
    </ul></details>}
  </BatchXlsxDialog>;
}
