import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { toast } from "sonner";
import QrScanner from "qr-scanner";
import { errorMessage } from "@/api/client";
import { useAuth } from "@/auth/auth-context";
import {
  cancelQuestionnaire,
  checkinQuestionnaire,
  getAvailableQuestionnaires,
  getMyRegistrations,
  getStudentProfile,
  submitQuestionnaire,
  updateQuestionnaireResponse,
} from "@/api/service";
import type {
  AvailableQuestionnaire,
  CustomAnswers,
  MyRegistration,
  StudentProfile,
} from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { AnswerPanel } from "@/components/AnswerPanel";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { PageHeader } from "@/components/PageHeader";
import { EmptyState } from "@/components/common";
import { predictedBlockers, chosenCategories, completeOrder, slotLabel } from "@/lib/questions";
import { RegistrationFields } from "@/components/RegistrationFields";
import { QuestionDocument } from "@/components/QuestionDocument";
import { RegistrationCapacity } from "@/components/RegistrationCapacity";
import { CheckinBadge, RegistrationBadge } from "@/components/StatusBadge";
import { useWindowRefresh } from "@/lib/useWindowRefresh";
import { bodyOf, validateAnswers } from "@/lib/questions";

interface FillState {
  questionnaire: AvailableQuestionnaire;
  profile: StudentProfile;
  /** 编辑已有报名时为原报名记录 */
  existing?: MyRegistration;
}

/** 签到对话框目标：扫码链接可预填签到码 */
interface CheckinState {
  registration: MyRegistration;
  code: string;
}

/** 学生活动报名页：可报名问卷 + 我的报名。 */
export function ActivityRegistrationPage() {
  const navigate = useNavigate();
  const [available, setAvailable] = useState<AvailableQuestionnaire[]>([]);
  const [registrations, setRegistrations] = useState<MyRegistration[]>([]);
  const [fill, setFill] = useState<FillState | null>(null);
  const [cancelTarget, setCancelTarget] = useState<MyRegistration | null>(null);
  const [checkin, setCheckin] = useState<CheckinState | null>(null);
  const [tab, setTab] = useState("available");
  const [searchParams, setSearchParams] = useSearchParams();
  // 扫码链接只处理一次，处理后清掉地址栏参数
  const scanHandled = useRef(false);

  // 扫码签到链接：?checkin=<问卷ID>&code=<签到码>，自动打开对应报名的签到框
  // （在数据加载回调中处理，URL 参数视为一次性外部输入）
  const handleScanParams = useCallback(
    (regs: MyRegistration[]) => {
      if (scanHandled.current) return;
      const qid = searchParams.get("checkin");
      if (!qid) return;
      scanHandled.current = true;
      const code = searchParams.get("code") ?? "";
      setSearchParams({}, { replace: true });
      const registration = regs.find(
        (item) => item.questionnaire_id === qid && item.status === "active",
      );
      if (!registration) {
        toast.error("没有找到对应的报名记录");
        return;
      }
      setTab("mine");
      if (!registration.checkin_open) {
        toast.warning("该活动的签到尚未开启");
        return;
      }
      if (registration.checkin_state !== "none") {
        toast.info("您已签到，无需重复操作");
        return;
      }
      setCheckin({ registration, code });
    },
    [searchParams, setSearchParams],
  );

  const [refreshAt, setRefreshAt] = useState<number | null>(null);
  const loadData = useCallback(() => {
    getAvailableQuestionnaires()
      .then((data) => {
        if (data.success) {
          setAvailable(data.questionnaires);
          setRefreshAt(data.refresh_in_ms === null ? null : Date.now() + data.refresh_in_ms);
        }
        else toast.error(data.message || "加载可报名问卷失败");
      })
      .catch((error) => toast.error(errorMessage(error, "加载失败")));
    getMyRegistrations()
      .then((data) => {
        if (data.success) {
          setRegistrations(data.registrations);
          handleScanParams(data.registrations);
        }
      })
      .catch((error) => toast.error(errorMessage(error, "加载失败")));
  }, [handleScanParams]);

  useEffect(loadData, [loadData]);
  useWindowRefresh(refreshAt, loadData);

  const openFill = useCallback(async (questionnaire: AvailableQuestionnaire, existing?: MyRegistration) => {
    try {
      const result = await getStudentProfile();
      if (!result.success) throw new Error("加载注册问卷失败");
      if (!result.profile.registration_complete) {
        toast.warning("报名前请补全注册问卷的手机号和微信号");
        navigate("/student/profile?registration=" + encodeURIComponent(questionnaire.questionnaire_id));
        return;
      }
      setFill({ questionnaire, existing, profile: result.profile });
    } catch (error) {
      toast.error(errorMessage(error, "检查报名信息失败"));
    }
  }, [navigate]);

  const resumeId = searchParams.get("registration");
  useEffect(() => {
    if (!resumeId) return;
    const target = available.find((item) => item.questionnaire_id === resumeId);
    if (!target) return;
    const existing = registrations.find((item) => item.questionnaire_id === resumeId && item.status === "active");
    if (target.is_registered && !existing) return;
    let current = true;
    getStudentProfile().then((result) => {
      if (!current) return;
      setSearchParams({}, { replace: true });
      if (result.success && result.profile.registration_complete) {
        setFill({ questionnaire: target, existing, profile: result.profile });
      } else {
        toast.error("注册问卷尚未补全，请重新检查");
      }
    }).catch((error) => current && toast.error(errorMessage(error, "检查报名信息失败")));
    return () => { current = false; };
  }, [available, registrations, resumeId, setSearchParams]);

  const openEdit = (registration: MyRegistration) => {
    const questionnaire = available.find(
      (item) => item.questionnaire_id === registration.questionnaire_id,
    );
    if (!questionnaire) {
      toast.error("问卷不存在或已截止，无法修改");
      return;
    }
    openFill(questionnaire, registration);
  };

  const confirmCancel = async () => {
    if (!cancelTarget) return;
    try {
      const result = await cancelQuestionnaire(cancelTarget.response_id);
      if (result.success) {
        toast.success("取消成功");
        loadData();
      } else {
        toast.error(result.message || "取消失败");
      }
    } catch (error) {
      toast.error(errorMessage(error, "取消失败"));
    }
  };

  return (
    <div className="mx-auto max-w-4xl px-4 py-6">
      <PageHeader title="活动报名" homePath="/student" backTo="/student" />

      <Tabs value={tab} onValueChange={setTab}>
        <div className="flex items-center justify-between gap-2"><TabsList>
          <TabsTrigger value="available">可报名问卷</TabsTrigger>
          <TabsTrigger value="mine">我的报名</TabsTrigger>
        </TabsList><Button size="sm" variant="secondary" onClick={loadData}>刷新名额</Button></div>

        <TabsContent value="available">
          {available.length === 0 ? (
            <EmptyState icon="📋" text="暂无可报名的问卷" />
          ) : (
            available.map((questionnaire) => (
              <AvailableCard
                key={questionnaire.questionnaire_id}
                questionnaire={questionnaire}
                onRegister={() => openFill(questionnaire)}
              />
            ))
          )}
        </TabsContent>

        <TabsContent value="mine">
          {registrations.length === 0 ? (
            <EmptyState icon="📝" text="您还没有报名任何活动" />
          ) : (
            registrations.map((registration) => (
              <RegistrationCard
                key={registration.response_id}
                registration={registration}
                onEdit={() => openEdit(registration)}
                onCancel={() => setCancelTarget(registration)}
                onCheckin={() => setCheckin({ registration, code: "" })}
              />
            ))
          )}
        </TabsContent>
      </Tabs>

      {fill ? (
        <FillDialog
          state={fill}
          onClose={() => setFill(null)}
          onSubmitted={() => {
            setFill(null);
            loadData();
          }}
        />
      ) : null}

      <ConfirmDialog
        open={cancelTarget !== null}
        onOpenChange={(open) => {
          if (!open) setCancelTarget(null);
        }}
        message="确定要取消报名吗？"
        onConfirm={confirmCancel}
      />

      {checkin ? (
        <CheckinDialog
          state={checkin}
          onClose={() => setCheckin(null)}
          onDone={() => {
            setCheckin(null);
            loadData();
          }}
        />
      ) : null}
    </div>
  );
}

function AvailableCard({
  questionnaire,
  onRegister,
}: {
  questionnaire: AvailableQuestionnaire;
  onRegister: () => void;
}) {
  const reasons = questionnaire.is_registered ? questionnaire.allocation_reasons :
    predictedBlockers(questionnaire, questionnaire.sessions.map(slot => slot.id));
  const isFull = reasons.length > 0;

  return (
    <Card className="mb-5">
      <div className="flex items-start justify-between mb-3">
        <h3 className="text-lg font-semibold text-[#1976d2]">📋 {questionnaire.title}</h3>
        {questionnaire.is_registered ? (
          questionnaire.absent ? <Badge variant="ended">已标记缺席</Badge> : questionnaire.allocation_failed ? <Badge variant="unqualified">报名失败</Badge> : questionnaire.needs_session_choices ? <Badge variant="waitlist">待补场次</Badge> : questionnaire.allocation_pending ? <Badge variant="waitlist">待统一分配</Badge> : questionnaire.is_waitlist ? (
            <Badge variant="waitlist">候补</Badge>
          ) : (
            <Badge variant="qualified">成功</Badge>
          )
        ) : isFull ? (
          <Badge variant="waitlist">可候补</Badge>
        ) : null}
      </div>
      <div className="text-sm leading-7 text-[#666]">
        <div>
          <strong>活动：</strong>
          {questionnaire.activity_name}
        </div>
        <div>
          <strong>时间：</strong>
          {questionnaire.start_time} ~ {questionnaire.end_time}
        </div>
        <div>
          <strong>有效报名：</strong>{questionnaire.response_count} 人
        </div>
        <RegistrationCapacity capacity={questionnaire} choices={questionnaire.session_choices} reasons={reasons}
          label={questionnaire.is_registered ? "本轮候补原因" : "当前报名将进入候补"}/>
      </div>
      <div className="mt-4">
        {questionnaire.is_registered ? (
          <Button disabled className="w-full">
            {questionnaire.absent ? "已标记缺席" : questionnaire.allocation_failed ? "报名失败" : questionnaire.needs_session_choices ? "已报名，待补场次" : questionnaire.allocation_pending ? "已提交，待分配" : questionnaire.is_waitlist ? "已加入候补" : "报名成功"}
          </Button>
        ) : (
          <Button className="w-full" onClick={onRegister}>
            {isFull ? "候补报名" : "立即报名"}
          </Button>
        )}
      </div>
    </Card>
  );
}

function RegistrationCard({
  registration,
  onEdit,
  onCancel,
  onCheckin,
}: {
  registration: MyRegistration;
  onEdit: () => void;
  onCancel: () => void;
  onCheckin: () => void;
}) {
  const active = registration.status === "active";
  const canCheckin = active && registration.checkin_open && registration.checkin_state === "none";
  return (
    <Card className="mb-5">
      <div className="flex items-start justify-between mb-3">
        <h3 className="text-lg font-semibold text-[#1976d2]">📋 {registration.questionnaire_title}</h3>
        <div className="flex items-center gap-1.5">
          {active ? (
            <CheckinBadge
              state={registration.checkin_state}
              checkedInAt={registration.checked_in_at}
            />
          ) : null}
          <RegistrationBadge
            status={registration.status}
            absent={registration.absent} failed={registration.allocation_failed} missingChoices={registration.needs_session_choices} pending={registration.allocation_pending}
            isEnded={registration.is_ended}
            isSelected={registration.is_selected}
            isWaitlist={registration.is_waitlist}
          />
        </div>
      </div>
      <div className="text-sm leading-7 text-[#666]">
        <div>
          <strong>活动：</strong>
          {registration.activity_name}
        </div>
        {active && registration.rank > 0 ? (
          <div>
            <strong>报名顺序：</strong>第 {registration.rank} 位
          </div>
        ) : null}
        {registration.assigned_session && <p><strong>分配场次：</strong>{registration.assigned_session} {registration.assigned_session_time.replace("T", " ")}</p>}
        {registration.intended_category ? (
          <div>
            <strong>意向类别：</strong>
            {registration.category_preferences.join(" → ") || registration.intended_category}
          </div>
        ) : null}
        <div>
          <strong>提交时间：</strong>
          {registration.submit_time}
        </div>
      </div>

      {active && <RegistrationCapacity capacity={registration} choices={registration.session_choices}
        reasons={registration.allocation_reasons} label={registration.is_ended ? "报名失败原因" : "本轮候补原因"}/>}
      {registration.is_waitlist && registration.registration_open &&
        <p className="text-sm text-slate-600">截止前会按原报名顺序重新分配。你可以修改可参加的场次和志愿顺序。</p>}

      {active && registration.registration_open ? (
        <div className="mt-4 flex gap-3">
          <Button variant="secondary" className="flex-1" onClick={onEdit}>
            修改
          </Button>
          <Button variant="danger" className="flex-1" onClick={onCancel} disabled={registration.checkin_state !== "none"}>
            取消报名
          </Button>
        </div>
      ) : null}

      {canCheckin ? (
        <div className="mt-4">
          <Button variant="success" className="w-full" onClick={onCheckin}>
            ✓ 签到
          </Button>
        </div>
      ) : null}
      {active && registration.checkin_state === "pending" ? (
        <p className="mt-3 text-xs text-[#ff9800]">签到已记录，待管理员确认后生效</p>
      ) : null}
    </Card>
  );
}

/** 签到对话框：输入本人一次性签到码，或调起摄像头扫管理员出示的二维码。 */
function CheckinDialog({
  state,
  onClose,
  onDone,
}: {
  state: CheckinState;
  onClose: () => void;
  onDone: () => void;
}) {
  const [code, setCode] = useState(state.code);
  const [submitting, setSubmitting] = useState(false);
  const [scanning, setScanning] = useState(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  // 扫描回调可能连续触发，只取第一次成功识别
  const scannedRef = useRef(false);

  const submit = useCallback(
    async (codeOverride?: string) => {
      const trimmed = (codeOverride ?? code).trim();
      if (!/^\d{6}$/.test(trimmed)) {
        toast.error("请输入 6 位数字签到码");
        return;
      }
      setSubmitting(true);
      try {
        const result = await checkinQuestionnaire(
          state.registration.questionnaire_id,
          trimmed,
        );
        if (result.success) {
          toast.success(result.message || "签到成功");
          onDone();
        } else {
          toast.error(result.message || "签到失败");
        }
      } catch (error) {
        toast.error(errorMessage(error, "签到失败"));
      } finally {
        setSubmitting(false);
      }
    },
    [code, state.registration.questionnaire_id, onDone],
  );

  // 摄像头扫码：识别签到二维码链接（或纯 6 位码文本）后自动提交
  useEffect(() => {
    if (!scanning) return;
    const video = videoRef.current;
    if (!video) return;
    const scanner = new QrScanner(
      video,
      (result) => {
        if (scannedRef.current) return;
        const text = result.data.trim();
        let scanned = "";
        if (/^\d{6}$/.test(text)) {
          scanned = text;
        } else {
          try {
            const url = new URL(text);
            const qid = url.searchParams.get("checkin");
            const codeParam = url.searchParams.get("code") ?? "";
            if (qid && qid !== state.registration.questionnaire_id) {
              toast.error("该二维码属于其他活动");
              return;
            }
            if (/^\d{6}$/.test(codeParam)) scanned = codeParam;
          } catch {
            // 非 URL 文本，忽略
          }
        }
        if (!scanned) {
          toast.error("无法识别的二维码");
          return;
        }
        scannedRef.current = true;
        setScanning(false);
        setCode(scanned);
        submit(scanned);
      },
      { returnDetailedScanResult: true, highlightScanRegion: true },
    );
    scanner.start().catch(() => {
      toast.error("无法打开摄像头，请检查浏览器权限后重试");
      setScanning(false);
    });
    return () => {
      scanner.stop();
      scanner.destroy();
    };
  }, [scanning, state.registration.questionnaire_id, submit]);

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent title={`签到 - ${state.registration.questionnaire_title}`} className="max-w-sm">
        <p className="mb-4 text-sm text-[#666]">
          请输入您的 6 位签到码（活动现场向管理员获取，每人一码），或扫管理员出示的二维码
        </p>
        {scanning ? (
          <div className="mb-4 overflow-hidden rounded-md bg-black">
            <video ref={videoRef} className="h-56 w-full object-cover" muted playsInline />
          </div>
        ) : (
          <Input
            value={code}
            onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
            placeholder="6 位签到码"
            inputMode="numeric"
            autoFocus
            className="mb-4 text-center font-mono text-xl tracking-[0.4em]"
            onKeyDown={(event) => {
              if (event.key === "Enter") submit();
            }}
          />
        )}
        <div className="flex gap-3">
          {scanning ? (
            <Button variant="secondary" className="flex-1" onClick={() => setScanning(false)}>
              停止扫码
            </Button>
          ) : (
            <>
              <Button className="flex-1" onClick={() => submit()} disabled={submitting}>
                {submitting ? "签到中..." : "确认签到"}
              </Button>
              <Button variant="secondary" className="flex-1" onClick={() => setScanning(true)}>
                📷 扫码
              </Button>
            </>
          )}
          <Button variant="secondary" className="flex-1" onClick={onClose}>
            取消
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function FillDialog({
  state,
  onClose,
  onSubmitted,
}: {
  state: FillState;
  onClose: () => void;
  onSubmitted: () => void;
}) {
  const { questionnaire, existing, profile } = state;
  const navigate = useNavigate();
  const { user } = useAuth();
  // 意向类别由绑定记录的类别决定：多类别→文内单选槽位（缺省为"无"）；单一类别→静态值
  const slots = questionnaire.sessions;
  const [sessionChoices, setSessionChoices] = useState(slots.length === 1 ? [slots[0].id] : existing?.session_choices ?? []);
  const recordCategories = chosenCategories(slots, sessionChoices, questionnaire.record_categories ?? []);
  const showCategorySlot = recordCategories.length >= 2;
  const [preferences, setPreferences] = useState(() => completeOrder(recordCategories, existing?.category_preferences));
  const changeSlots = (ids: string[]) => {
    setSessionChoices(ids);
    setPreferences(prev => completeOrder(chosenCategories(slots, ids, []), prev));
  };
  const [answers, setAnswers] = useState<CustomAnswers>(existing?.custom_answers ?? {});
  // 正在侧栏作答的题目
  const [submitting, setSubmitting] = useState(false);

  const submit = async () => {
    if (slots.length > 1 && !sessionChoices.length) return toast.error("请至少选择一个可参加的场次");
    for (const question of questionnaire.custom_questions ?? []) {
      if (question.question_type === "description") continue;
      const answer = answers[question.question_id]?.answer;
      const empty =
        answer === undefined ||
        (typeof answer === "string" && !answer.trim()) ||
        (Array.isArray(answer) && answer.length === 0);
      if (question.required && empty) {
        toast.error(`请回答：${question.question_text}`);
        return;
      }
    }
    const answerError = validateAnswers(questionnaire.custom_questions ?? [], answers);
    if (answerError) {
      toast.error(answerError);
      return;
    }

    setSubmitting(true);
    try {
      const payload = {
        questionnaire_id: questionnaire.questionnaire_id,
        intended_category: preferences[0] ?? "",
        category_preferences: preferences,
        session_choices: sessionChoices,
        custom_answers: answers,
      };
      const result = existing
        ? await updateQuestionnaireResponse(existing.response_id, payload)
        : await submitQuestionnaire(payload);
      if (result.success) {
        if (result.is_waitlist || result.allocation_failed) toast.info(result.message);
        else toast.success(result.message || "报名信息已保存");
        onSubmitted();
      } else {
        toast.error(result.message || (existing ? "修改失败" : "报名失败"));
        if (result.profile_required) navigate("/student/profile?registration=" + encodeURIComponent(questionnaire.questionnaire_id));
      }
    } catch (error) {
      toast.error(errorMessage(error, existing ? "修改失败" : "报名失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const effectiveCategory = showCategorySlot
    ? preferences.join(" → ") || "无"
    : recordCategories.length === 1
      ? recordCategories[0]
      : "";
  // 正文信息槽位的取值：个人档案 + 问卷绑定信息
  const letterFields = {
    student_name: user?.name ?? "",
    student_id: user?.sub ?? "",
    phone: profile?.phone ?? "",
    wechat: profile?.wechat ?? "",
    activity_name: questionnaire.activity_id ? questionnaire.activity_name : "",
    record_name: [...new Set(slots.filter(s => sessionChoices.includes(s.id)).map(s => s.record_name).filter(Boolean))].join("、") || questionnaire.record_name || "未绑定",
    category: effectiveCategory || "无适用类别",
    session: sessionChoices.map(id => slots.find(s => s.id === id)).filter(s => !!s).map(slotLabel).join(" → ") || "待选择",
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        title={existing ? `修改报名 - ${questionnaire.title}` : questionnaire.title}
        className="max-w-2xl"
      >
        <div className="space-y-4">
          <RegistrationCapacity capacity={questionnaire} choices={sessionChoices}
            reasons={existing ? [] : predictedBlockers(questionnaire, sessionChoices)} label="按当前名额，提交后将候补"/>
          <RegistrationFields slots={slots} choices={sessionChoices} onChoices={changeSlots}
            categories={recordCategories} preferences={preferences} onPreferences={setPreferences}/>
          <QuestionDocument body={bodyOf(questionnaire)} questions={questionnaire.custom_questions ?? []} answers={answers}
            fields={letterFields} onAnswer={qid => document.getElementById("answer-" + qid)?.scrollIntoView({block:"center"})}/>
          {questionnaire.custom_questions.filter(q => q.question_type !== "description").map(q =>
            <section className="registration-question" id={"answer-" + q.question_id} key={q.question_id}>
              <AnswerPanel question={q} answer={answers[q.question_id]?.answer} onChange={answer => setAnswers(prev => ({...prev,[q.question_id]:{answer}}))}/>
            </section>)}
        </div>

        <div className="flex gap-3 mt-6">
          <Button className="flex-1" onClick={submit} disabled={submitting}>
            {submitting ? "提交中..." : "提交"}
          </Button>
          <Button variant="secondary" className="flex-1" onClick={onClose}>
            取消
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
