import type { ReactNode } from "react";
import { RankedOptions } from "./RankedOptions";
import type { CustomAnswers, CustomQuestion, QuestionnaireBody } from "@/api/types";
import { Markdown, MarkdownInline } from "@/components/Markdown";
import { answerDisplayText } from "@/lib/letter";
import type { LetterFields } from "@/lib/letter";
import { cn } from "@/lib/utils";

interface QuestionDocumentProps {
  body: QuestionnaireBody;
  questions: CustomQuestion[];
  answers: CustomAnswers;
  /** 点击题目槽位（弹出侧栏作答） */
  onAnswer: (questionId: string) => void;
  /** 当前正在侧栏作答的题目 */
  activeQid?: string | null;
  /** 信息槽位的静态取值（姓名/学号/联系方式/活动/记录等） */
  fields?: LetterFields;
  /** 意向类别槽位：多类别记录时为文内单选；否则显示 fields.category 静态值 */
  categorySlot?: {
    options: string[];
    value: string[];
    onChange: (value: string[]) => void;
  } | null;
}

/**
 * 学生填写视图：正文始终按 Markdown 渲染为连贯文档，
 * 题目槽位显示渲染后的作答（未作答显示可点击的空白），点击槽位弹出侧栏作答。
 */
export function QuestionDocument({
  body,
  questions,
  answers,
  onAnswer,
  activeQid,
  fields,
  categorySlot,
}: QuestionDocumentProps) {
  const questionMap = new Map(questions.map((question) => [question.question_id, question]));

  const renderField = (field: string) => {
    if (field === "category" && categorySlot) {
      return <RankedOptions label="意向学分类别" {...categorySlot} />;
    }
    const value = fields?.[field as keyof LetterFields]?.trim();
    return (
      <span className="mx-1 inline-block border-b-2 border-[#b0b0b0] px-1 font-medium">
        {value || "＿＿＿＿"}
      </span>
    );
  };

  const renderQuestionSlot = (question: CustomQuestion) => {
    const display = answerDisplayText(question, answers);
    return (
      <button
        type="button"
        onClick={() => onAnswer(question.question_id)}
        title={`点击作答：${question.question_text}`}
        className={cn(
          "mx-0.5 inline max-w-full cursor-pointer rounded px-1 text-left align-baseline transition-colors",
          activeQid === question.question_id
            ? "bg-[#e3f2fd] outline outline-1 outline-primary"
            : "hover:bg-[#f0f7ff]",
          display ? "border-b-2 border-[#9ec9ef]" : "border-b-2 border-dashed border-[#bbb]",
        )}
      >
        {display ? (
          <MarkdownInline text={display} />
        ) : (
          <span className="text-[#999]">＿{question.question_text || "点击作答"}＿</span>
        )}
        {question.required ? <span className="text-danger">*</span> : null}
      </button>
    );
  };

  const slots = new Map<string, ReactNode>();
  const source = body.map(paragraph => paragraph.map(part => {
    if (part.type === "text") return part.text;
    const key = `#questionnaire-slot-${slots.size}`;
    const question = part.type === "question" ? questionMap.get(part.question_id) : null;
    slots.set(key, part.type === "field" ? renderField(part.field) : question ? renderQuestionSlot(question) : null);
    return `[填写](${key})`;
  }).join("")).join("\n\n");
  const hasCategory = body.some(parts => parts.some(p => p.type === "field" && p.field === "category"));
  return (
    <div className="questionnaire-paper">
      <Markdown text={source} components={{a: ({href, children}) => href && slots.has(href)
        ? <>{slots.get(href)}</> : <a href={href}>{children}</a>}} />
      {categorySlot && !hasCategory && <div className="mt-4">意向学分类别 {renderField("category")}</div>}
    </div>
  );
}
