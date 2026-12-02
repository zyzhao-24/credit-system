import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { downloadFile, errorMessage } from "@/api/client";
import { uploadBatchTsv } from "@/api/service";
import type { BatchImportResult } from "@/api/types";
import { Button } from "./ui/button";
import { Dialog, DialogContent } from "./ui/dialog";
import { Input } from "./ui/input";

export function BatchTsvDialog({ title, endpoint, selectedIds, children, onApplied, onClose }: {
  title: string;
  endpoint: string;
  selectedIds?: string[];
  children: ReactNode;
  onApplied: (result: BatchImportResult) => void;
  onClose: () => void;
}) {
  const [file, setFile] = useState<File>();
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const [inputKey, setInputKey] = useState(0);

  const download = async () => {
    try {
      await downloadFile(endpoint + "/template", title + ".tsv", selectedIds ? {student_ids:selectedIds} : undefined);
    } catch (error) {
      setErrors([errorMessage(error, "下载模板失败")]);
    }
  };
  const upload = async () => {
    if (!file) return;
    setBusy(true);
    setErrors([]);
    try {
      const result = await uploadBatchTsv(endpoint, file, selectedIds);
      if (!result.success) {
        setErrors([result.message || "导入失败"]);
        return;
      }
      const skipped = result.errors ?? [];
      toast.info(result.message || `新增 ${result.added}，更新 ${result.updated}，跳过 ${skipped.length} 行`);
      onApplied(result);
      if (!skipped.length) onClose();
      else {
        setErrors(skipped);
        setFile(undefined);
        setInputKey(k => k + 1);
      }
    } catch (error) {
      setErrors([errorMessage(error, "上传失败")]);
    } finally {
      setBusy(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open && !busy) onClose(); }}>
    <DialogContent title={title}>
      <Button variant="secondary" disabled={busy} onClick={download}>下载 TSV 模板</Button>
      <div className="my-3 space-y-1 text-sm text-slate-600">
        {children}
        <p>从第二行填写，保留全部表头、列顺序和空列。用 Excel 打开时将学号列设为文本，保存为制表符分隔的 .tsv 文件。</p>
      </div>
      <label className="block text-sm font-medium">填写好的 TSV 文件
        <Input key={inputKey} type="file" accept=".tsv" disabled={busy} onChange={e => {setFile(e.target.files?.[0]); setErrors([]);}}/>
      </label>
      {errors.length > 0 && <ul role="alert" className="mt-3 max-h-32 overflow-auto text-sm text-danger">
        {errors.map((error, i) => <li key={i}>{error}</li>)}
      </ul>}
      <div className="mt-4 flex gap-2"><Button onClick={upload} disabled={!file || busy}>{busy ? "正在导入…" : "上传并导入"}</Button>
        <Button variant="secondary" disabled={busy} onClick={onClose}>取消</Button></div>
    </DialogContent>
  </Dialog>;
}
