import { useEffect, useState } from "react";
import { api } from "../api";
import type { User } from "../types";

const ROLE_HINT: Record<string, string> = {
  producer: "编排串联单、批准恢复方案、退回稿件、安排被打断内容续接",
  reporter: "提交稿件、标记音源就绪、查看退回意见",
  host: "确认提纲、压缩后重新确认提纲、确认被打断段续接位置",
  director: "开始/结束播出、暂停时钟、记录实际、续播被打断段",
  editor: "草拟应急通知（虚构文本）、办理更正",
  signatory: "核对区域与正文后签发命令、必要时撤销",
  duty: "三人值班组：任意两人会签执行应急开播/停播",
};

export default function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [users, setUsers] = useState<User[]>([]);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api<{ users: User[] }>("/api/users")
      .then((r) => setUsers(r.users))
      .catch((e) => setErr(e.message));
  }, []);

  return (
    <div className="login card">
      <div className="login-head">
        <h1>广播直播编务协作台</h1>
        <p>午间新闻 12:00 档 · 12:12 整点联播硬点前收口 · 含应急插播办理（虚构文本演练）</p>
        <p className="muted">选择演示身份进入。本应用不连接真实电台设备，音源为本地模拟。</p>
      </div>
      {err && <div className="login-error">{err}</div>}
      <div className="login-grid">
        {users.map((u) => (
          <button key={u.id} className={`login-user role-${u.role}`} onClick={() => onLogin(u)}>
            <span className="lu-name">
              {u.name} <em>{u.title}</em>
            </span>
            <span className="lu-hint">{ROLE_HINT[u.role]}</span>
            <span className="lu-id">{u.id}</span>
          </button>
        ))}
        {users.length === 0 && !err && <div className="muted">正在加载演示账号…</div>}
      </div>
      <div className="login-foot muted">
        令牌保存在本机，可随时切换身份；同一时间只有一个节目、一个正式在播段。
      </div>
    </div>
  );
}
