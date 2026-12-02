import { Markdown } from "@/components/Markdown";

/** 全文渲染：正文段落按 Markdown 渲染（含公式），组合后即为连贯的文档。 */
export function LetterPreview({ paragraphs }: { paragraphs: string[] }) {
  return (
    <div className="questionnaire-paper">
      <Markdown text={paragraphs.join("\n\n")} />
    </div>
  );
}
