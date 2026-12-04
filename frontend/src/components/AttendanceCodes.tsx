import { useEffect, useRef, useState } from "react";
import QrScanner from "qr-scanner";
import { openScanCamera } from "@/lib/scanCamera";
import { scanPhoto } from "@/lib/scanPhoto";
import QRCode from "react-qr-code";
import { toast } from "sonner";
import { errorMessage } from "@/api/client";
import { checkinQuestionnaire, getPersonalTicket, getPublicTicket, verifyPersonalTicket, type ScannedStudent } from "@/api/service";
import type { MyRegistration } from "@/api/types";
import { Button } from "./ui/button";
import { Dialog, DialogContent } from "./ui/dialog";
import { Input } from "./ui/input";

const legacyPersonalPrefix = "credit-checkin:personal:";
const compactPersonal = /^P[1-9A-F][0-9A-F]{0,15}\.[A-Z2-7]{16}$/;
const methodNames: Record<string,string> = {public:"公开扫码", personal:"个人码核验", manual:"管理员手动签到", legacy:"历史签到"};
export function AttendanceInfo({method, at, operator}: {method:string; at:string; operator?:string}) {
  return at ? <span className="text-xs text-slate-600">{methodNames[method] || "历史签到"} · {at}{operator && ` · ${operator}`}</span> : null;
}

function Code({value, label, large = false}: {value:string; label:string; large?:boolean}) {
  // Even the smallest QR matrix (21 modules) has four white modules on each side.
  const size = large ? "min(93vw, 78dvh, 100%)" : "min(440px, 100%)";
  return <div className="mx-auto my-2 grid aspect-square place-items-center bg-white" style={{width:size}} aria-label={label} role="img">
    <QRCode value={value} size={large ? 840 : 390} level="M" shapeRendering="crispEdges"
      style={{width:"72%",height:"auto",display:"block"}}/>
  </div>;
}

function Scanner({onRead, autoCamera=false}: {onRead:(text:string, camera:boolean)=>Promise<void>; autoCamera?:boolean}) {
  const [camera,setCamera] = useState(autoCamera);
  const [frameSize,setFrameSize] = useState("");
  const [device,setDevice] = useState("");
  const [devices,setDevices] = useState<MediaDeviceInfo[]>([]);
  const [visible,setVisible] = useState(!document.hidden);
  const [ready,setReady] = useState(false);
  useEffect(() => {
    const changed = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", changed);
    return () => document.removeEventListener("visibilitychange", changed);
  }, []);
  const [value,setValue] = useState("");
  const [busy,setBusy] = useState(false);
  const video = useRef<HTMLVideoElement>(null);
  const photoInput = useRef<HTMLInputElement>(null);
  const liveCamera = useRef<AbortController | null>(null);
  const photoJob = useRef<AbortController | null>(null);
  const [processingPhoto, setProcessingPhoto] = useState(false);
  useEffect(() => () => photoJob.current?.abort(), []);
  const reading = useRef(false);
  const lastRejected = useRef({text:"", at:0});
  const handler = useRef(onRead);
  useEffect(() => { handler.current = onRead; }, [onRead]);
  async function accept(text:string, fromCamera:boolean) {
    const value = text.trim();
    if (reading.current || !value) return;
    if (fromCamera && lastRejected.current.text === value && performance.now() - lastRejected.current.at < 1500) return;
    reading.current = true;
    setBusy(true);
    try { await handler.current(value,fromCamera); setCamera(false); setValue(""); }
    catch (error) {
      if (fromCamera) lastRejected.current = {text:value, at:performance.now()};
      toast.error(errorMessage(error,"扫码失败"), {id:"attendance-scan-error"});
    }
    finally { reading.current=false; setBusy(false); }
  }
  async function readPhoto(file?: File) {
    if (!file || photoJob.current) return;
    const job = new AbortController();
    photoJob.current = job;
    setProcessingPhoto(true);
    try {
      const text = await scanPhoto(file, job.signal);
      if (!job.signal.aborted) await accept(text, false);
    } catch (error) {
      if (!job.signal.aborted) toast.error(errorMessage(error, "照片识别失败，请重新拍照"));
    } finally {
      photoJob.current = null;
      if (!job.signal.aborted) setProcessingPhoto(false);
    }
  }
  useEffect(() => {
    const element = video.current;
    if (!camera || !visible || !element) return;
    const abort = new AbortController();
    liveCamera.current = abort;
    let engine: Awaited<ReturnType<typeof QrScanner.createQrEngine>> | undefined;
    let timer: number | undefined;
    const canvas = document.createElement("canvas");

    async function start(element: HTMLVideoElement) {
      const info = await openScanCamera(element, device, abort.signal);
      if (abort.signal.aborted) return;
      setFrameSize(`${info.width} × ${info.height}`);
      setReady(true);
      void navigator.mediaDevices.enumerateDevices?.().then(all => {
        if (!abort.signal.aborted) setDevices(all.filter(d => d.kind === "videoinput"));
      }).catch(() => {});
      engine = await QrScanner.createQrEngine();
      if (abort.signal.aborted) {
        if (engine instanceof Worker) engine.terminate();
        return;
      }
      async function scan() {
        if (abort.signal.aborted) return;
        if (element.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) {
          try {
            const result = await QrScanner.scanImage(element, {qrEngine:engine,canvas,returnDetailedScanResult:true});
            if (!abort.signal.aborted) await accept(result.data,true);
          } catch (error) {
            if (!abort.signal.aborted && error !== QrScanner.NO_QR_CODE_FOUND) {
              toast.error("摄像头解码暂时失败，请重试", {id:"attendance-scan-error"});
            }
          }
        }
        if (!abort.signal.aborted) timer = window.setTimeout(scan,100);
      }
      void scan();
    }
    void start(element).catch(() => {
      if (!abort.signal.aborted) {
        toast.error("无法打开摄像头，请检查摄像头权限或切换镜头");
        setCamera(false);
      }
    });
    return () => {
      abort.abort();
      liveCamera.current = null;
      window.clearTimeout(timer);
      if (engine instanceof Worker) engine.terminate();
      setReady(false);
    };
  },[camera,device,visible]);
  return <div className="space-y-3">
    {camera && <>
      <video ref={video} muted playsInline className="max-h-[65dvh] w-full rounded bg-black object-contain"
        onResize={e => {const v=e.currentTarget; setFrameSize(v.videoWidth && v.videoHeight ? `${v.videoWidth} × ${v.videoHeight}` : "");}}/>
      <p className="text-xs text-slate-600" role="status">{ready ? `摄像头实际分辨率：${frameSize}` : "正在协商摄像头最高可用分辨率…"}</p>
    </>}
    {devices.length > 1 && <label className="block text-sm">扫码镜头
      <select className="ml-2 max-w-full rounded border px-2 py-1" value={device} onChange={e => setDevice(e.target.value)}>
        <option value="">自动（优先后置）</option>
        {devices.map((d,i) => <option key={d.deviceId} value={d.deviceId}>{d.label || `摄像头 ${i+1}`}</option>)}
      </select>
    </label>}
    <div className="flex flex-wrap gap-2">
      <Button type="button" disabled={busy || processingPhoto} onClick={() => {
        liveCamera.current?.abort();
        setCamera(false);
        photoInput.current?.click();
      }}>系统相机拍照识码</Button>
      <input hidden ref={photoInput} type="file" accept="image/*" capture="environment" onChange={e => {
        const file = e.currentTarget.files?.[0];
        e.currentTarget.value = "";
        void readPhoto(file);
      }}/>
      <Button type="button" variant="secondary" disabled={busy || processingPhoto}
        onClick={() => setCamera(!camera)}>{camera ? "停止摄像头" : "打开摄像头扫码"}</Button>
    </div>
    {processingPhoto && <p role="status" className="text-sm text-slate-600">正在识别照片中的二维码…</p>}
    <form className="flex gap-2" onSubmit={e => {e.preventDefault(); if (!processingPhoto) void accept(value,false);}}>
      <Input aria-label="扫码枪输入" placeholder="扫码枪输入或粘贴二维码内容" autoFocus={!autoCamera} value={value} onChange={e => setValue(e.target.value)}/>
      <Button type="submit" variant="secondary" disabled={busy || processingPhoto || !value.trim()}>读取</Button>
    </form>
  </div>;
}

export function PublicDisplay({id,slot,title,onClose}:{id:string;slot:string;title:string;onClose:()=>void}) {
  const [url,setUrl] = useState("");
  const [notice,setNotice] = useState("正在获取动态码…");
  useEffect(() => {
    const abort = new AbortController();
    let timer: number | undefined;
    let expiry: number | undefined;
    async function refresh() {
      const start=performance.now();
      try {
        const r=await getPublicTicket(id,slot,abort.signal);
        if (abort.signal.aborted) return;
        if (!r.success) {setUrl("");setNotice(r.message || "公开签到已关闭");return;}
        const remaining=(r.expires_at-r.server_time)*1000-(performance.now()-start);
        if (remaining <= 0) throw new Error("获取超时，正在更新");
        const link = new URL("/s",window.location.origin);
        link.hash = r.token;
        setUrl(link.href);
        window.clearTimeout(expiry);
        expiry=window.setTimeout(() => {setUrl("");setNotice("正在更新动态码…");},remaining);
        timer=window.setTimeout(refresh,Math.max(60, Math.ceil((r.issued_at+1-r.server_time)*1000)));
      } catch {
        if (abort.signal.aborted) return;
        setUrl("");setNotice("连接中断，正在重试…");
        timer=window.setTimeout(refresh,1000);
      }
    }
    void refresh();
    return () => {abort.abort();window.clearTimeout(timer);window.clearTimeout(expiry);};
  },[id,slot]);
  return <Dialog open onOpenChange={open => !open && onClose()}><DialogContent title={title} className="w-[98vw] max-w-none text-center">
    <p>请先在浏览器登录学生账号，再用系统扫一扫扫描公开码，用同一浏览器打开。</p>
    {url ? <Code value={url} label="公开签到动态码" large/> : <p role="status" className="py-10 text-center">{notice}</p>}
    <p className="text-center text-sm text-slate-600">每秒换码 · 每码有效 5 秒</p>
  </DialogContent></Dialog>;
}

export function StaffScan({id,slot,title,onClose,onSaved}:{id:string;slot:string;title:string;onClose:()=>void;onSaved:()=>void}) {
  const [scan,setScan]=useState<{ticket:string;person:ScannedStudent}|null>(null);
  const [busy,setBusy]=useState(false);
  const [autoCamera,setAutoCamera]=useState(false);
  async function read(text:string,camera:boolean) {
    const legacy = text.startsWith(legacyPersonalPrefix);
    if (!legacy && !compactPersonal.test(text)) throw new Error("请扫描学生页面的个人码");
    const ticket = legacy ? text.slice(legacyPersonalPrefix.length) : text;
    const r=await verifyPersonalTicket(id,slot,ticket,false);
    if (!r.success) throw new Error(r.message || "个人码无效");
    setAutoCamera(camera);
    setScan({ticket,person:r});
  }
  async function confirm() {
    if (!scan) return;
    setBusy(true);
    try {
      const r=await verifyPersonalTicket(id,slot,scan.ticket,true);
      if (!r.success) throw new Error(r.message || "确认失败");
      toast.success(r.message);setScan(null);onSaved();
    } catch(error) {toast.error(errorMessage(error,"确认失败"));}
    finally {setBusy(false);}
  }
  return <Dialog open onOpenChange={open => !open && onClose()}><DialogContent title={title}>
    {scan ? <div className="space-y-3">
      <p className="text-lg font-semibold">{scan.person.student_name} · {scan.person.student_id}</p>
      {scan.person.checked_in_at ? <AttendanceInfo method={scan.person.checkin_method} at={scan.person.checked_in_at}/> :
        <><p>请现场核对学生身份后确认。</p><Button disabled={busy} onClick={confirm}>确认到场</Button></>}
      <Button variant="secondary" disabled={busy} onClick={() => setScan(null)}>继续扫码</Button>
    </div> : <Scanner onRead={read} autoCamera={autoCamera}/>}
  </DialogContent></Dialog>;
}

export function StudentAttendance({registration,mode,onClose,onSaved}:{registration:MyRegistration;mode:"public"|"personal";onClose:()=>void;onSaved:()=>void}) {
  const id=registration.questionnaire_id;
  const [token,setToken]=useState("");
  const [message,setMessage]=useState("正在获取个人码…");
  useEffect(() => {
    if(mode!=="personal") return;
    let live=true;
    getPersonalTicket(id).then(r => {
      if(!live) return;
      if(r.success && r.token) setToken(r.token);
      else setMessage(r.already_checked_in ? "您已签到" : r.message || "无法获取个人码");
    }).catch(e => {if(live) setMessage(errorMessage(e,"无法获取个人码"));});
    return () => {live=false;};
  },[id,mode]);
  async function read(text:string) {
    let link:URL;
    try {link=new URL(text);} catch {throw new Error("请扫描本场大屏上的公开码");}
    const compact = link.pathname === "/s" && /^[0-9][A-Z2-7]{16}$/.test(link.hash.slice(1));
    const ticket = compact ? link.hash.slice(1) : new URLSearchParams(link.hash.slice(1)).get("public");
    if (!ticket || (!compact && link.searchParams.get("checkin")!==id)) throw new Error("请扫描本问卷的公开码");
    const r=await checkinQuestionnaire(id,ticket);
    if(!r.success) throw new Error(r.message || "签到失败");
    toast.success(r.message);onSaved();
  }
  return <Dialog open onOpenChange={open => !open && onClose()}><DialogContent title={mode==="public" ? "扫现场公开码" : "出示个人签到码"}>
    <p className="mb-3">{registration.questionnaire_title} · {registration.assigned_session}</p>
    {mode==="public" ? <Scanner onRead={read}/> : token ? <>
      <Code value={token} label="个人签到码"/><p className="text-center">请向本场工作人员出示，由工作人员扫码核验。</p>
    </> : <p role="status">{message}</p>}
  </DialogContent></Dialog>;
}
