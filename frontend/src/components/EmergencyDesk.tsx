import { useState } from "react";
import type { AppState, EmergencyCommand, EmergencyNotice } from "../types";
import { fmt, mmss, toTimeInput, fromTimeInput } from "../format";

type Run = <T = any>(path: string, body?: unknown, method?: string) => Promise<T | null>;

interface DraftForm {
  region: string;
  body: string;
  station_ids: string[];
  valid_from: string;
  valid_to: string;
  max_air_sec: number;
}

function emptyForm(state: AppState): DraftForm {
  const now = state.program.now_sec;
  return {
    region: "",
    body: "",
    station_ids: state.emergency.stations.map((s) => s.id),
    valid_from: toTimeInput(now),
    valid_to: toTimeInput(now + 1800),
    max_air_sec: 180,
  };
}

export default function EmergencyDesk({ state, run }: { state: AppState; run: Run }) {
  const role = state.user.role;
  const em = state.emergency;
  const [form, setForm] = useState<DraftForm>(() => emptyForm(state));
  const [editingId, setEditingId] = useState<string | null>(null);
  const [correcting, setCorrecting] = useState<EmergencyNotice | null>(null);
  const [correctionBody, setCorrectionBody] = useState("");
  const [correctionNote, setCorrectionNote] = useState("");
  const [revoking, setRevoking] = useState<EmergencyCommand | null>(null);
  const [revokeReason, setRevokeReason] = useState("");

  const stationName = (id: string) => {
    const s = em.stations.find((x) => x.id === id);
    return s ? `${s.name} ${s.freq}` : id;
  };

  function payloadOf(f: DraftForm) {
    return {
      region: f.region,
      body: f.body,
      station_ids: f.station_ids,
      valid_from_sec: fromTimeInput(f.valid_from) ?? 0,
      valid_to_sec: fromTimeInput(f.valid_to) ?? 0,
      max_air_sec: Number(f.max_air_sec) || 0,
    };
  }

  async function submitDraft() {
    const body = payloadOf(form);
    const path = editingId ? `/api/emergency/notices/${editingId}` : "/api/emergency/notices";
    const r = await run(path, body, editingId ? "PUT" : "POST");
    if (r) {
      setForm(emptyForm(state));
      setEditingId(null);
    }
  }

  function startEdit(n: EmergencyNotice) {
    setEditingId(n.id);
    setForm({
      region: n.region,
      body: n.body,
      station_ids: n.station_ids,
      valid_from: toTimeInput(n.valid_from_sec),
      valid_to: toTimeInput(n.valid_to_sec),
      max_air_sec: n.max_air_sec,
    });
  }

  async function submitCorrection() {
    if (!correcting) return;
    const r = await run<{ notice_id?: string }>(
      `/api/emergency/notices/${correcting.id}/corrections`,
      { body: correctionBody, correction_note: correctionNote },
    );
    if (r) {
      setCorrecting(null);
      setCorrectionBody("");
      setCorrectionNote("");
    }
  }

  async function submitRevoke() {
    if (!revoking) return;
    const r = await run(`/api/emergency/commands/${revoking.id}/revoke`, { reason: revokeReason });
    if (r) {
      setRevoking(null);
      setRevokeReason("");
    }
  }

  const drafts = em.notices.filter((n) => n.status === "draft");
  const signedNotices = em.notices.filter((n) => n.status !== "draft");

  return (
    <div className="emergency">
      <section className="card">
        <div className="card-head">
          <h2>应急通知办理（全部文本均为虚构，不对接真实预警系统）</h2>
          <span className="pill muted">{role === "editor" ? "应急编辑" : role === "signatory" ? "签发员" : "只读"}</span>
        </div>
        <p className="muted small">
          编辑提交正文、适用台集合、生效区间与最长连续播报时长；另一名签发员确认后生成
          <b>不可改正文</b>的命令。未签发及已撤销通知不得开播；更正须重新审核并引用被替代命令。
        </p>
      </section>

      {role === "editor" && (
        <section className="card">
          <div className="card-head">
            <h2>{editingId ? `编辑草稿 ${editingId}` : "新建应急通知草稿"}</h2>
            {editingId && (
              <button className="btn btn-ghost" onClick={() => { setEditingId(null); setForm(emptyForm(state)); }}>
                放弃编辑
              </button>
            )}
          </div>
          <div className="form-grid">
            <label>
              区域
              <input className="input" placeholder="例如：滨江区（虚构区域）"
                     value={form.region} onChange={(e) => setForm({ ...form, region: e.target.value })} />
            </label>
            <label>
              正文（虚构文本）
              <textarea className="textarea" rows={4} placeholder="应急通知正文，全部虚构"
                        value={form.body} onChange={(e) => setForm({ ...form, body: e.target.value })} />
            </label>
            <div className="row gap wrap">
              {em.stations.map((s) => (
                <label key={s.id} className="check">
                  <input
                    type="checkbox"
                    checked={form.station_ids.includes(s.id)}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        station_ids: e.target.checked
                          ? [...form.station_ids, s.id]
                          : form.station_ids.filter((x) => x !== s.id),
                      })
                    }
                  />
                  {s.name} {s.freq}
                </label>
              ))}
            </div>
            <div className="row gap wrap">
              <label>
                生效起点
                <input className="input" type="time" step={1} value={form.valid_from}
                       onChange={(e) => setForm({ ...form, valid_from: e.target.value })} />
              </label>
              <label>
                生效末尾
                <input className="input" type="time" step={1} value={form.valid_to}
                       onChange={(e) => setForm({ ...form, valid_to: e.target.value })} />
              </label>
              <label>
                最长连续播报（秒）
                <input className="input num" type="number" min={10} max={3600} value={form.max_air_sec}
                       onChange={(e) => setForm({ ...form, max_air_sec: Number(e.target.value) })} />
              </label>
            </div>
            <div className="row gap">
              <button
                className="btn btn-primary"
                disabled={!form.region.trim() || !form.body.trim() || form.station_ids.length === 0}
                onClick={submitDraft}
              >
                {editingId ? "保存草稿" : "提交草稿（待签发）"}
              </button>
              <span className="muted small">草稿未签发不得开播；签发后正文不可再改。</span>
            </div>
          </div>
        </section>
      )}

      <section className="card">
        <div className="card-head">
          <h2>通知列表（{em.notices.length}）</h2>
          <span className="muted small">签发员在此核对区域与正文后签发</span>
        </div>
        {em.notices.length === 0 && <div className="empty">还没有应急通知。</div>}
        {drafts.map((n) => (
          <NoticeCard key={n.id} n={n} stationName={stationName}>
            {role === "editor" && (
              <>
                <button className="btn" onClick={() => startEdit(n)}>编辑草稿</button>
              </>
            )}
            {role === "signatory" && (
              <button
                className="btn btn-primary"
                onClick={() => run(`/api/emergency/notices/${n.id}/sign`, {})}
              >
                审核无误，签发成命令
              </button>
            )}
          </NoticeCard>
        ))}
        {signedNotices.map((n) => (
          <NoticeCard key={n.id} n={n} stationName={stationName}>
            {role === "editor" && n.status === "signed" && (
              <button
                className="btn"
                onClick={() => {
                  setCorrecting(n);
                  setCorrectionBody(n.body);
                  setCorrectionNote("");
                }}
              >
                办理更正（重新审核）
              </button>
            )}
            {role === "signatory" && n.command_id && (() => {
              const cmd = em.commands.find((c) => c.id === n.command_id);
              return cmd && (cmd.status === "signed" || cmd.status === "executing") ? (
                <button className="btn btn-danger" onClick={() => { setRevoking(cmd); setRevokeReason(""); }}>
                  撤销命令
                </button>
              ) : null;
            })()}
          </NoticeCard>
        ))}
      </section>

      {correcting && (
        <section className="card">
          <div className="card-head">
            <h2>办理更正：替代 {correcting.id}</h2>
            <button className="btn btn-ghost" onClick={() => setCorrecting(null)}>取消</button>
          </div>
          <p className="muted small">
            更正生成新草稿并需重新签发；签发后旧命令被替代、未播旧内容停止，
            已播错误只追加公开更正标记，记录不会改成从未播过。
          </p>
          <label>
            更正后正文（虚构文本）
            <textarea className="textarea" rows={4} value={correctionBody}
                      onChange={(e) => setCorrectionBody(e.target.value)} />
          </label>
          <label>
            公开更正说明（必填）
            <input className="input" placeholder="例如：前文管制路段有误，以此为准"
                   value={correctionNote} onChange={(e) => setCorrectionNote(e.target.value)} />
          </label>
          <div className="row gap">
            <button
              className="btn btn-primary"
              disabled={!correctionBody.trim() || !correctionNote.trim()}
              onClick={submitCorrection}
            >
              提交更正草稿（待签发）
            </button>
          </div>
        </section>
      )}

      {revoking && (
        <section className="card">
          <div className="card-head">
            <h2>撤销命令 {revoking.id}</h2>
            <button className="btn btn-ghost" onClick={() => setRevoking(null)}>取消</button>
          </div>
          <p className="muted small">
            撤销后通知不得开播；若正在插播，各台立即切回节目来源。撤销与开播同刻提交时以先落账者为准。
          </p>
          <input className="input" placeholder="撤销原因（必填）"
                 value={revokeReason} onChange={(e) => setRevokeReason(e.target.value)} />
          <div className="row gap">
            <button className="btn btn-danger" disabled={!revokeReason.trim()} onClick={submitRevoke}>
              确认撤销
            </button>
          </div>
        </section>
      )}

      <section className="card">
        <div className="card-head">
          <h2>已签发命令（{em.commands.length}）</h2>
          <span className="muted small">命令正文为签发时快照，不可改</span>
        </div>
        {em.commands.length === 0 && <div className="empty">还没有已签发命令。</div>}
        {em.commands.map((c) => (
          <div key={c.id} className={`notice-card cmd-${c.status}`}>
            <div className="row spread">
              <b>{c.id}</b>
              <span className={`pill ${c.status === "executing" ? "live" : c.status === "signed" ? "ok" : "muted"}`}>
                {c.status_label}
              </span>
            </div>
            <div className="kv"><span>区域</span><b>{c.region}</b></div>
            <pre className="notice-body">{c.body}</pre>
            <div className="kv"><span>正文指纹</span><span className="mono">{c.body_hash}</span></div>
            <div className="kv">
              <span>生效区间</span>
              <span>{fmt(c.valid_from_sec)} – {fmt(c.valid_to_sec)} · 最长连续 {mmss(c.max_air_sec)}</span>
            </div>
            <div className="kv">
              <span>适用台</span>
              <span>{c.station_ids.map(stationName).join("、")}</span>
            </div>
            <div className="kv">
              <span>签发</span>
              <span>{c.signed_by_name} · {fmt(c.signed_at_sec)}</span>
            </div>
            {c.supersedes_command_id && (
              <div className="kv"><span>替代命令</span><span>{c.supersedes_command_id}（更正需重新审核）</span></div>
            )}
            {c.superseded_by_command_id && (
              <div className="kv"><span>被替代</span><span>由 {c.superseded_by_command_id} 更正</span></div>
            )}
            {c.correction_note && <div className="kv"><span>公开更正</span><span>{c.correction_note}</span></div>}
            {c.revoked_reason && <div className="kv"><span>撤销原因</span><span>{c.revoked_reason}</span></div>}
            {c.end_reason_label && (
              <div className="kv">
                <span>结束</span>
                <span>{fmt(c.ended_at_sec)} · {c.end_reason_label}</span>
              </div>
            )}
            {!c.executability.ok && c.status === "signed" && (
              <div className="block-list">
                {c.executability.reasons.map((r, i) => (
                  <div key={i} className="block-item">✕ {r}</div>
                ))}
              </div>
            )}
          </div>
        ))}
      </section>
    </div>
  );
}

function NoticeCard({
  n, stationName, children,
}: { n: EmergencyNotice; stationName: (id: string) => string; children?: React.ReactNode }) {
  return (
    <div className={`notice-card st-${n.status}`}>
      <div className="row spread">
        <b>{n.id}</b>
        <span className={`pill ${n.status === "draft" ? "warn" : n.status === "signed" ? "ok" : "muted"}`}>
          {n.status_label}
        </span>
      </div>
      <div className="kv"><span>区域</span><b>{n.region}</b></div>
      <pre className="notice-body">{n.body}</pre>
      <div className="kv">
        <span>适用台</span>
        <span>{n.station_ids.map(stationName).join("、")}</span>
      </div>
      <div className="kv">
        <span>生效区间</span>
        <span>{fmt(n.valid_from_sec)} – {fmt(n.valid_to_sec)} · 最长连续 {mmss(n.max_air_sec)}</span>
      </div>
      <div className="kv">
        <span>拟稿</span>
        <span>{n.created_by_name} · v{n.version} · {fmt(n.created_at_sec)}</span>
      </div>
      {n.signed_by_name && (
        <div className="kv"><span>签发</span><span>{n.signed_by_name} · {fmt(n.signed_at_sec)}</span></div>
      )}
      {n.supersedes_notice_id && (
        <div className="kv"><span>替代通知</span><span>{n.supersedes_notice_id}</span></div>
      )}
      {n.superseded_by_notice_id && (
        <div className="kv"><span>被替代</span><span>由 {n.superseded_by_notice_id} 更正</span></div>
      )}
      {n.correction_note && <div className="kv"><span>公开更正</span><span>{n.correction_note}</span></div>}
      {n.revoked_reason && <div className="kv"><span>撤销原因</span><span>{n.revoked_reason}</span></div>}
      {n.command_id && <div className="kv"><span>命令</span><span>{n.command_id}</span></div>}
      {n.executable_note && <div className="mini bad">{n.executable_note}</div>}
      {children && <div className="row gap">{children}</div>}
    </div>
  );
}
