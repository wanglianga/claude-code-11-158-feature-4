import { useState } from "react";
import type { AppState, Segment } from "../types";
import { fmt, mmss, RESUME_CLASS_LABEL } from "../format";

type Run = <T = any>(path: string, body?: unknown, method?: string) => Promise<T | null>;

export default function RecoveryDesk({ state, run }: { state: AppState; run: Run }) {
  const intr = state.interrupted;
  const missed = state.segments.filter((s) => s.status === "missed");
  const notResumed = state.segments.filter(
    (s) => s.status === "interrupted" && s.disposition === "not_resumed",
  );
  const executing = state.emergency.executing_command_id !== null;

  return (
    <div className="recovery">
      <section className="card">
        <div className="card-head">
          <h2>插播后的节目恢复编排</h2>
          {executing && <span className="pill live">应急插播中</span>}
        </div>
        <p className="muted small">
          结束或撤销插播后，原节目按段类型处理：已中断的访谈由主持人确认续接位置；
          预录段按事先标记的安全起点重播；错过的硬点登记缺播。
          系统不会自动把停掉的串联单从头跑，恢复由这里逐项安排。
        </p>
      </section>

      {!intr && missed.length === 0 && notResumed.length === 0 && (
        <section className="card">
          <div className="empty">当前没有被打断待安排或缺播的内容。</div>
        </section>
      )}

      {intr && <InterruptedCard seg={intr} state={state} run={run} />}

      {missed.length > 0 && (
        <section className="card">
          <div className="card-head">
            <h2>硬点缺播登记</h2>
            <span className="pill danger">缺播</span>
          </div>
          {missed.map((s) => (
            <div key={s.id} className="notice-card">
              <div className="row spread">
                <b>{s.id} {s.title}</b>
                <span className="pill danger">硬点缺播</span>
              </div>
              <div className="kv"><span>未播原因</span><span>{s.unplayed_reason}</span></div>
              <div className="kv"><span>原计划</span><span>{fmt(s.baseline_start_sec)} – {fmt(s.baseline_end_sec)}</span></div>
            </div>
          ))}
        </section>
      )}

      {notResumed.length > 0 && (
        <section className="card">
          <div className="card-head">
            <h2>已登记不再续播</h2>
          </div>
          {notResumed.map((s) => (
            <div key={s.id} className="notice-card">
              <div className="row spread">
                <b>{s.id} {s.title}</b>
                <span className="pill muted">不再续播</span>
              </div>
              <div className="kv"><span>去向</span><span>{s.unplayed_reason}</span></div>
            </div>
          ))}
        </section>
      )}
    </div>
  );
}

function InterruptedCard({ seg, state, run }: { seg: Segment; state: AppState; run: Run }) {
  const [safePoint, setSafePoint] = useState<number | null>(
    seg.safe_points.length ? seg.safe_points[0].sec : null,
  );
  const [abandonReason, setAbandonReason] = useState("");
  const [confirmAbandon, setConfirmAbandon] = useState(false);
  const arranged = seg.resume_offset_sec !== null;
  const offset = seg.interrupted_offset_sec ?? 0;

  return (
    <section className="card">
      <div className="card-head">
        <h2>被打断待安排 · {seg.id} {seg.title}</h2>
        <span className={`pill ${arranged ? "ok" : "warn"}`}>
          {arranged ? "已安排续接" : "待安排"}
        </span>
      </div>
      <div className="kv"><span>段类型</span><span>{RESUME_CLASS_LABEL[seg.resume_class]}（{seg.kind}）</span></div>
      <div className="kv">
        <span>被打断于</span>
        <b>{mmss(offset)}</b>
        <span className="mini muted"> / 段长 {mmss(seg.duration_sec)}</span>
      </div>
      {arranged && (
        <div className="info-box">
          已安排从 {mmss(seg.resume_offset_sec)} 处续播（剩余{" "}
          {mmss(seg.duration_sec - (seg.resume_offset_sec ?? 0))}）
          {seg.resume_note ? `：${seg.resume_note}` : ""}。导播在「导播控制」执行续播。
        </div>
      )}
      {!arranged && seg.resume_class === "talk" && (
        <div className="warn-box">
          访谈/直播类：等待主持人林岚在「主持提纲」页确认续接位置后才能续播。
        </div>
      )}
      {!arranged && seg.resume_class === "prerecorded" && (
        <div>
          <p className="muted small">预录段：选择事先标记的安全起点重播。</p>
          <div className="row gap wrap">
            {seg.safe_points.map((p) => (
              <label key={p.sec} className="check">
                <input
                  type="radio"
                  name={`sp-${seg.id}`}
                  checked={safePoint === p.sec}
                  onChange={() => setSafePoint(p.sec)}
                />
                {mmss(p.sec)}（{p.label}）
              </label>
            ))}
          </div>
          <div className="row gap">
            <button
              className="btn btn-primary"
              disabled={safePoint === null}
              onClick={() => run(`/api/segments/${seg.id}/resume/safe-point`, { offset_sec: safePoint })}
            >
              按安全起点安排重播
            </button>
          </div>
        </div>
      )}
      {!arranged && seg.resume_class === "hardpoint" && (
        <div className="warn-box">
          硬点段：若已越过 12:12 硬点将自动登记缺播；未越过时可由主持人确认续接。
        </div>
      )}
      {!arranged && (
        <div className="row gap">
          {!confirmAbandon ? (
            <button className="btn btn-ghost" onClick={() => setConfirmAbandon(true)}>
              登记不再续播…
            </button>
          ) : (
            <>
              <input
                className="input grow"
                placeholder="不再续播的原因（必填）"
                value={abandonReason}
                onChange={(e) => setAbandonReason(e.target.value)}
              />
              <button
                className="btn btn-danger"
                disabled={!abandonReason.trim()}
                onClick={async () => {
                  const r = await run(`/api/segments/${seg.id}/resume/abandon`, { reason: abandonReason });
                  if (r) {
                    setConfirmAbandon(false);
                    setAbandonReason("");
                  }
                }}
              >
                确认不再续播
              </button>
              <button className="btn btn-ghost" onClick={() => setConfirmAbandon(false)}>取消</button>
            </>
          )}
        </div>
      )}
    </section>
  );
}
