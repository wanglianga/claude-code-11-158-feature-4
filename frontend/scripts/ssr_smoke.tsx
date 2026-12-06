/**
 * SSR 冒烟：用真实 /api/state 数据渲染全部页面组件，确认无报错。
 *
 * 用法：先启动后端（:8000），再执行
 *   ../node_modules/.bin/tsx scripts/ssr_smoke.tsx
 */
import React from "react";
import { renderToString } from "react-dom/server";
import type { AppState } from "../src/types";
import Rundown from "../src/components/Rundown";
import ProducerDesk from "../src/components/ProducerDesk";
import ReporterDesk from "../src/components/ReporterDesk";
import HostDesk from "../src/components/HostDesk";
import DirectorDesk from "../src/components/DirectorDesk";
import EmergencyDesk from "../src/components/EmergencyDesk";
import DutyDesk from "../src/components/DutyDesk";
import RecoveryDesk from "../src/components/RecoveryDesk";
import FactsPanel from "../src/components/FactsPanel";
import Handover from "../src/components/Handover";

const BASE = process.env.API_BASE ?? "http://127.0.0.1:8000";
const run = async () => null;

let passed = 0;
let failed = 0;

async function api(path: string, token: string, method = "GET", body?: unknown) {
  const res = await fetch(BASE + path, {
    method,
    headers: { "Content-Type": "application/json", "X-Token": token },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${method} ${path} -> ${res.status}`);
  return res.json();
}

function render(label: string, el: React.ReactElement) {
  try {
    const html = renderToString(el);
    if (!html || html.length < 20) throw new Error("输出过短");
    passed += 1;
    console.log(`  ✓ ${label}`);
  } catch (e) {
    failed += 1;
    console.log(`  ✗ ${label}: ${(e as Error).message}`);
  }
}

function renderAll(state: AppState, tag: string) {
  render(`[${tag}] 串联单`, <Rundown state={state} />);
  render(`[${tag}] 制片编排`, <ProducerDesk state={state} run={run} />);
  render(`[${tag}] 记者稿件`, <ReporterDesk state={state} run={run} />);
  render(`[${tag}] 主持提纲`, <HostDesk state={state} run={run} />);
  render(`[${tag}] 导播控制`, <DirectorDesk state={state} run={run} />);
  render(`[${tag}] 应急办理`, <EmergencyDesk state={state} run={run} />);
  render(`[${tag}] 应急值班`, <DutyDesk state={state} run={run} />);
  render(`[${tag}] 恢复编排`, <RecoveryDesk state={state} run={run} />);
  render(`[${tag}] 播出记录`, <FactsPanel state={state} />);
  render(`[${tag}] 交班待办`, <Handover state={state} run={run} />);
}

async function main() {
  console.log("SSR 冒烟（真实 /api/state 数据）");
  // 1) 初始状态（含应急草稿、无命令）
  const st1 = (await api("/api/state", "prod-token")) as AppState;
  renderAll(st1, "初始");

  // 2) 签发 + 会签开播（打断 S09）：先让 S09 具备开播条件并开播
  await api("/api/segments/S10/script", "rep2-token", "POST", { content: "演练稿" });
  await api("/api/segments/S10/audio", "rep2-token", "POST", { ready: true });
  await api("/api/segments/S11/audio", "rep1-token", "POST", { ready: true });
  await api("/api/segments/S09/outline/confirm", "host-token", "POST", {
    text: "确认", points: [{ key: "p1", label: "三问", sec: 180 }],
  });
  await api("/api/segments/S10/outline/confirm", "host-token", "POST", {
    text: "确认", points: [{ key: "p1", label: "两条", sec: 180 }],
  });
  await api("/api/director/start", "dir1-token", "POST", { segment_id: "S09" });
  const signed = await api("/api/emergency/notices/EN-001/sign", "sign-token", "POST");
  const cid = signed.command_id as string;
  const bh = signed.body_hash as string;
  const consent = (token: string, intent: string) =>
    api(`/api/emergency/commands/${cid}/consents`, token, "POST", {
      consent_id: crypto.randomUUID(), intent, body_hash: bh,
    });
  await consent("duty1-token", "start");
  await consent("duty2-token", "start");
  const st2 = (await api("/api/state", "duty1-token")) as AppState;
  if (!st2.emergency.executing_command_id) throw new Error("应急未开播");
  renderAll(st2, "插播中");

  // 3) 主持确认续接 + 会签停播 → 恢复编排分支
  await api("/api/segments/S09/resume/confirm", "host-token", "POST", { offset_sec: 30 });
  await consent("duty2-token", "stop");
  await consent("duty3-token", "stop");
  const st3 = (await api("/api/state", "prod-token")) as AppState;
  if (!st3.interrupted) throw new Error("应有被打断待安排段");
  renderAll(st3, "恢复编排");

  console.log(`\n结果：${passed} 通过 / ${failed} 失败`);
  process.exit(failed === 0 ? 0 : 1);
}

main();
