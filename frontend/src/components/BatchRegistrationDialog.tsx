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
      "已截止，统一按录入时间补录。" : "报名时间按北京时间填写，例如 2026-12-02T09:30:00，也可用 Excel 日期时间单元格；留空使用录入时间。"}</p>
    {template.sessions.length > 1 && <p>“场次志愿”只占一列。按意愿填写可参加场次的 JSON 数组，可用唯一场次名或 ID；留空标记为“待补场次”。表头批注列有本问卷可填的值。</p>}
    {template.sessions.length === 1 && <p>唯一场次“{slotLabel(template.sessions[0])}”会自动选入。</p>}
    {template.record_categories.length > 0 && <p>“意向学分类别”按顺序填写所选场次涉及的全部类别，留空使用默认顺序。</p>}
    <p>每题一格。选中填写单元格可查看规则，“可选项”工作表列出各题的选项。单值题直接填写；多选和排序使用 JSON 数组，例如 <code>{'["选项乙", "选项甲"]'}</code>。</p>
    {questions.length > 0 && <details><summary>问卷答案填写方式（可留空）</summary><ul className="list-disc pl-5">
      {questions.map(q => <li key={q.question_id}>{q.question_text}：{q.question_type === "datetime" ?
        datetimeExample({...q, datetime_style:"native"}) : q.question_type === "yes_no" ? "是 / 否" : q.options?.length ?
        (["ranking","multiple_choice"].includes(q.question_type) ? JSON.stringify(q.options) : q.options.join("、")) :
        q.question_type === "rating" ? `1 至 ${q.max_rating}` : q.question_type === "date" ? "YYYY-MM-DD" : "填写答案"}</li>)}
    </ul></details>}
  </BatchXlsxDialog>;
}
