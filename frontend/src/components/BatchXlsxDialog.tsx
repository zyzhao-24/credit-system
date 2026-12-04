import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { downloadFile, errorMessage } from "@/api/client";
import { uploadBatchXlsx } from "@/api/service";
import type { BatchImportResult } from "@/api/types";
import { Button } from "./ui/button";
import { Dialog, DialogContent } from "./ui/dialog";
import { Input, Select } from "./ui/input";

export function BatchXlsxDialog({ title, endpoint, selectedIds, children, onApplied, onClose }: {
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
  const [ambiguous, setAmbiguous] = useState<NonNullable<BatchImportResult["ambiguous_names"]>>([]);
  const [nameSelections, setNameSelections] = useState<Record<string, string>>({});

  const download = async () => {
    try {
      await downloadFile(endpoint + "/template", title + ".xlsx", selectedIds ? {student_ids:selectedIds} : undefined);
    } catch (error) {
      setErrors([errorMessage(error, "下载模板失败")]);
    }
  };
  const upload = async () => {
    if (!file) return;
    setBusy(true);
    setErrors([]);
    try {
      const result = await uploadBatchXlsx(endpoint, file, selectedIds, ambiguous.length ? nameSelections : undefined);
      if (result.ambiguous_names?.length) {
        setAmbiguous(result.ambiguous_names);
        return;
      }
      if (!result.success) {
        setErrors([result.message || "导入失败", ...(result.errors ?? [])]);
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

  if (ambiguous.length) return <Dialog open onOpenChange={open => { if (!open && !busy) onClose(); }}>
    <DialogContent title="确认重名学生">
      <p className="text-sm text-slate-600">请为每一行选择一名学生。确认后整份表格一起入账。</p>
      {ambiguous.map(row => <label key={row.line} className="mt-3 block text-sm font-medium">
        第 {row.line} 行 · {row.name} · {row.credits} 学分
        <Select disabled={busy} value={nameSelections[row.line] ?? ""}
          onChange={e => setNameSelections({...nameSelections, [row.line]:e.target.value})}>
          <option value="">请选择学号</option>
          {row.student_ids.map(id => <option key={id} value={id}>{id} · {row.name}</option>)}
        </Select>
      </label>)}
      {errors.map(error => <p role="alert" key={error} className="mt-2 text-sm text-danger">{error}</p>)}
      <div className="mt-4 flex gap-2">
        <Button disabled={busy || ambiguous.some(row => !nameSelections[row.line])} onClick={upload}>
          {busy ? "正在导入…" : "确认并导入"}
        </Button>
        <Button variant="secondary" disabled={busy} onClick={onClose}>取消导入</Button>
      </div>
    </DialogContent>
  </Dialog>;

  return <Dialog open onOpenChange={open => { if (!open && !busy) onClose(); }}>
    <DialogContent title={title}>
      <Button variant="secondary" disabled={busy} onClick={download}>下载 XLSX 模板</Button>
      <div className="my-3 space-y-1 text-sm text-slate-600">
        {children}
        <p>从第二行填写，保留全部表头、列顺序和空列。学号列已设为文本，填写后直接保存为 .xlsx 文件。</p>
      </div>
      <label className="block text-sm font-medium">填写好的 XLSX 文件
        <Input key={inputKey} type="file" accept=".xlsx" disabled={busy} onChange={e => {setFile(e.target.files?.[0]); setErrors([]);}}/>
      </label>
      {errors.length > 0 && <ul role="alert" className="mt-3 max-h-32 overflow-auto text-sm text-danger">
        {errors.map((error, i) => <li key={i}>{error}</li>)}
      </ul>}
      <div className="mt-4 flex gap-2"><Button onClick={upload} disabled={!file || busy}>{busy ? "正在导入…" : "上传并导入"}</Button>
        <Button variant="secondary" disabled={busy} onClick={onClose}>取消</Button></div>
    </DialogContent>
  </Dialog>;
}
