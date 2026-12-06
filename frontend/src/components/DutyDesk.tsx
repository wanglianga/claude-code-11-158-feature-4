import { useRef } from "react";
import type { AppState, EmergencyCommand } from "../types";
import { fmt, mmss } from "../format";

type Run = <T = any>(path: string, body?: unknown, method?: string) => Promise<T | null>;

export default function DutyDesk({ state, run }: { state: AppState; run: Run }) {
  const em = state.emergency;
  const isDuty = state.user.role === "duty";
  // 每个 (命令, 意图) 固定一个同意号：回复未知时先查状态，再用同一同意号重试，不换号叠播
  const consentIds = useRef<Record<string, string>>({});

  function consentIdFor(cmdId: string, intent: string) {
    const key = `${cmdId}:${intent}`;
    if (!consentIds.current[key]) {
      consentIds.current[key] = crypto.randomUUID();
    }
    return consentIds.current[key];
  }

  async function sendConsent(cmd: EmergencyCommand, intent: "start" | "stop") {
    const id = consentIdFor(cmd.id, intent);
    const r = await run(`/api/emergency/commands/${cmd.id}/consents`, {
      consent_id: id,
      intent,
      body_hash: cmd.body_hash,
    });
    if (r) delete consentIds.current[`${cmd.id}:${intent}`];
  }

  const executable = em.commands.filter((c) => c.status === "signed" || c.status === "executing");
  const executing = em.commands.find((c) => c.status === "executing");
  const history = em.commands.filter((c) => !["signed", "executing"].includes(c.status));

  return (
    <div className="duty">
      <section className="card">
        <div className="card-head">
          <h2>值班组（三人值班 · 任意 {em.quorum} 人会签生效）</h2>
          <span className={`pill ${em.online_officer_count >= em.quorum ? "ok" : "danger"}`}>
            在线 {em.online_officer_count}/{em.officers.length}
          </span>
        </div>
        <div className="officers">
          {em.officers.map((o) => (
            <div key={o.id} className={`officer ${o.online ? "online" : ""}`}>
              <span className={`dot ${o.online ? "on" : ""}`} />
              <b>{o.name}</b>
              <span className="mini muted">{o.online ? "在线" : "离线"}</span>
              {o.id === state.user.id && <span className="tag soft">我</span>}
            </div>
          ))}
        </div>
        <p className="muted small">
          双人会签协议：任意两名值班员对同一签发命令及同一动作（开播/停播）共同同意后生效；
          无人有权操作或签发材料未齐时明确不可执行，不承诺任意故障下都必达。
          同意提交后若回复未知，先到「当前命令与实际来源」查询，再用同一同意号重试，不换动作号叠播。
        </p>
      </section>

      {executing && (
        <section className="card executing">
          <div className="card-head">
            <h2>应急插播中 · {executing.id}</h2>
            <span className="pill live">插播中</span>
          </div>
          <div className="kv"><span>区域</span><b>{executing.region}</b></div>
          <pre className="notice-body">{executing.body}</pre>
          <div className="kv">
            <span>已播 / 最长</span>
            <b className={(executing.remaining_air_sec ?? 1) <= 15 ? "bad" : ""}>
              {mmss(executing.elapsed_air_sec ?? 0)} / {mmss(executing.max_air_sec)}
            </b>
          </div>
          <div className="kv">
            <span>开播</span>
            <span>{fmt(executing.started_at_sec)} · 超过最长连续播报将自动切回</span>
          </div>
          <StationStrip state={state} />
          <QuorumBox
            cmd={executing}
            intent="stop"
            isDuty={isDuty}
            myId={state.user.id}
            onConsent={sendConsent}
          />
        </section>
      )}

      {executable.filter((c) => c.status === "signed").map((c) => (
        <section key={c.id} className="card">
          <div className="card-head">
            <h2>待执行命令 · {c.id}</h2>
            <span className={`pill ${c.executability.ok ? "ok" : "danger"}`}>
              {c.executability.ok ? "可执行" : "不可执行"}
            </span>
          </div>
          <div className="kv"><span>区域</span><b>{c.region}</b></div>
          <pre className="notice-body">{c.body}</pre>
          <div className="kv">
            <span>生效区间</span>
            <span>{fmt(c.valid_from_sec)} – {fmt(c.valid_to_sec)} · 最长连续 {mmss(c.max_air_sec)}</span>
          </div>
          <div className="kv">
            <span>正文指纹</span>
            <span className="mono">{c.body_hash}（同意按此指纹计票）</span>
          </div>
          {!c.executability.ok && (
            <div className="block-list">
              {c.executability.reasons.map((r, i) => (
                <div key={i} className="block-item">✕ {r}</div>
              ))}
            </div>
          )}
          <QuorumBox cmd={c} intent="start" isDuty={isDuty} myId={state.user.id} onConsent={sendConsent} />
        </section>
      ))}

      {executable.length === 0 && !executing && (
        <section className="card">
          <div className="empty">当前没有待执行或进行中的应急命令。</div>
        </section>
      )}

      <section className="card">
        <div className="card-head">
          <h2>各台实际来源与插播区间</h2>
          <span className="muted small">共享控制端保证每台同一时刻只有一路实际来源</span>
        </div>
        <StationStrip state={state} />
        {em.intervals.length === 0 ? (
          <div className="empty">还没有实际插播区间。</div>
        ) : (
          <table className="table compact">
            <thead>
              <tr>
                <th>台</th>
                <th>命令</th>
                <th>插播开始</th>
                <th>插播结束</th>
                <th>时长</th>
                <th>结束方式</th>
                <th>更正标记</th>
              </tr>
            </thead>
            <tbody>
              {em.intervals.map((i) => (
                <tr key={i.id}>
                  <td><b>{i.station_name}</b> <span className="mini muted">{i.station_freq}</span></td>
                  <td>{i.command_id}</td>
                  <td>{fmt(i.start_sec)}</td>
                  <td>{i.end_sec === null ? <span className="live-text">进行中</span> : fmt(i.end_sec)}</td>
                  <td>{mmss((i.end_sec ?? em.now_sec) - i.start_sec)}</td>
                  <td>{i.end_reason_label ?? "—"}</td>
                  <td>
                    {i.corrected_by
                      ? <span className="tag hard">已由 {i.corrected_by} 公开更正</span>
                      : <span className="muted">—</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {history.length > 0 && (
        <section className="card">
          <div className="card-head">
            <h2>命令执行记录</h2>
            <span className="muted small">人员操作数、等待与播出开始</span>
          </div>
          {history.map((c) => (
            <div key={c.id} className="notice-card">
              <div className="row spread">
                <b>{c.id}</b>
                <span className="pill muted">{c.status_label}</span>
              </div>
              <div className="kv"><span>区域</span><span>{c.region}</span></div>
              <ConsentTimeline cmd={c} />
              {c.end_reason_label && (
                <div className="kv">
                  <span>结束</span>
                  <span>{fmt(c.ended_at_sec)} · {c.end_reason_label}</span>
                </div>
              )}
            </div>
          ))}
        </section>
      )}
    </div>
  );
}

function StationStrip({ state }: { state: AppState }) {
  return (
    <div className="station-strip">
      {state.emergency.stations.map((s) => (
        <div key={s.id} className={`station ${s.source}`}>
          <div className="station-name">
            <b>{s.name}</b> <span className="mini muted">{s.freq}</span>
          </div>
          <div className={`station-source ${s.source}`}>
            {s.source === "emergency" ? `应急 · ${s.command_id}` : "节目"}
          </div>
          {s.since_sec !== null && <div className="mini muted">自 {fmt(s.since_sec)}</div>}
        </div>
      ))}
    </div>
  );
}

function QuorumBox({
  cmd, intent, isDuty, myId, onConsent,
}: {
  cmd: EmergencyCommand;
  intent: "start" | "stop";
  isDuty: boolean;
  myId: string;
  onConsent: (cmd: EmergencyCommand, intent: "start" | "stop") => void;
}) {
  const label = intent === "start" ? "开播" : "停播";
  const consents = cmd.consents.filter((c) => c.intent === intent);
  const count = cmd.quorum[intent];
  const mine = consents.find((c) => c.officer_id === myId);
  const blocked = !cmd.executability.ok && intent === "start";
  return (
    <div className="quorum-box">
      <div className="row spread">
        <span>
          {label}会签 <b>{count}/{cmd.quorum.need}</b>
          {consents.length > 0 && (
            <span className="mini muted">（{consents.map((c) => c.officer_name).join("、")}）</span>
          )}
        </span>
        {isDuty && !mine && (
          <button
            className={`btn ${intent === "start" ? "btn-primary" : "btn-danger"}`}
            disabled={blocked}
            onClick={() => onConsent(cmd, intent)}
          >
            我同意{label}
          </button>
        )}
        {isDuty && mine && <span className="pill ok">我已同意（{fmt(mine.at_sec)}）</span>}
        {!isDuty && <span className="muted small">值班员专用操作</span>}
      </div>
      {blocked && <div className="mini bad">当前不可执行，见上方原因。</div>}
    </div>
  );
}

function ConsentTimeline({ cmd }: { cmd: EmergencyCommand }) {
  const starts = cmd.consents.filter((c) => c.intent === "start");
  if (starts.length === 0 || cmd.started_at_sec === null) {
    return (
      <div className="kv">
        <span>会签</span>
        <span>{cmd.consents.length} 份同意 · 未开播</span>
      </div>
    );
  }
  const sorted = [...starts].sort((a, b) => a.created_ms - b.created_ms);
  const first = sorted[0];
  const decisive = sorted[sorted.length - 1];
  const wait = Math.max(0, (decisive.created_ms - first.created_ms) / 1000);
  return (
    <div className="timeline">
      <div className="tl-item">
        <span className="tl-time">{fmt(first.at_sec)}</span>
        首份同意（{first.officer_name}）
      </div>
      <div className="tl-item">
        <span className="tl-time">{fmt(decisive.at_sec)}</span>
        会签达成（{decisive.officer_name}）· 等待 {wait.toFixed(0)}s · 人员操作 {starts.length} 次
      </div>
      <div className="tl-item">
        <span className="tl-time">{fmt(cmd.started_at_sec)}</span>
        <b>播出开始</b>
      </div>
    </div>
  );
}
