"""End-to-end walkthrough that drives the real HTTP API on fresh demo databases.

Each scenario boots its own uvicorn process against a throwaway SQLite file, so
the walkthrough is deterministic and leaves the demo database untouched.

    .venv/bin/python e2e_demo.py
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

HARD = 12 * 3600 + 12 * 60
PASS, FAIL = 0, 0
PY = sys.executable


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {label}")
    else:
        FAIL += 1
        print(f"  ✗ {label} {extra}")


class Server:
    def __init__(self, port):
        self.port = port
        self.tmp = tempfile.mkdtemp(prefix="newsroom-e2e-")
        self.db = os.path.join(self.tmp, "e2e.db")
        self.proc = None

    def start(self):
        env = dict(os.environ, NEWSROOM_DB=self.db)
        self.proc = subprocess.Popen(
            [PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(120):
            try:
                self.call("GET", "/api/users")
                return self
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("server did not start")

    def restart(self):
        self.proc.terminate()
        self.proc.wait(timeout=10)
        self.start()

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)

    def call(self, method, path, token=None, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Token"] = token
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}" + path, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")

    def state(self, token="prod-token"):
        return self.call("GET", "/api/state", token)[1]

    def set_clock(self, sec, running=False):
        conn = sqlite3.connect(self.db)
        conn.execute(
            "UPDATE programs SET clock_sec=?, clock_running=?, clock_real_ms=? WHERE id='live-1200'",
            (float(sec), 1 if running else 0, int(time.time() * 1000)))
        conn.commit()
        conn.close()

    def consent(self, cid, token, intent, bh):
        return self.call("POST", f"/api/emergency/commands/{cid}/consents", token,
                         {"consent_id": uuid.uuid4().hex, "intent": intent, "body_hash": bh})

    def quorum(self, cid, bh, intent="start", t1="duty1-token", t2="duty2-token"):
        self.consent(cid, t1, intent, bh)
        return self.consent(cid, t2, intent, bh)

    # helpers ------------------------------------------------------------
    def prepare(self):
        self.call("POST", "/api/segments/S10/script", "rep2-token",
                  {"content": "高温橙色预警，电网启动有序用电。"})
        self.call("POST", "/api/segments/S10/audio", "rep2-token", {"ready": True})
        self.call("POST", "/api/segments/S11/audio", "rep1-token", {"ready": True})
        self.call("POST", "/api/segments/S09/outline/confirm", "host-token",
                  {"text": "压缩版提纲", "points": [
                      {"key": "p2", "label": "补水与休息点", "sec": 60},
                      {"key": "p3", "label": "市民参与方式", "sec": 60}]})
        self.call("POST", "/api/segments/S10/outline/confirm", "host-token",
                  {"text": "压缩版提纲", "points": [
                      {"key": "p1", "label": "预警信息", "sec": 60},
                      {"key": "p2", "label": "电网保供", "sec": 60}]})


def scenario_compress_and_live():
    print("\n== 场景 A：压缩 2/2/2/2、开播门禁、并发开始、迟交稿、暂停、重开续播")
    s = Server(8111).start()
    try:
        st = s.state()
        check("时钟 12:04、距硬点 8:00", st["program"]["now_sec"] == HARD - 480)
        check("8 条已播事实不可改", len(st["facts"]) == 8)
        check("下一条 S09 未就绪（提纲未确认）", st["next"]["id"] == "S09" and not st["next"]["readiness"]["ready"])
        check("截止差额 2:00", st["recovery"]["gap_sec"] == 120)
        p = st["recovery"]["proposal"]
        durs = {i["id"]: (i["from_sec"], i["to_sec"]) for i in p["items"]}
        check("压缩建议 2/2/2/2（四栏目都在场）",
              durs["S09"] == (180, 120) and durs["S10"] == (180, 120)
              and durs["S11"] == (120, 120) and durs["S12"] == (120, 120), durs)
        check("提纲需改 2 处", p["outline_change_count"] == 2)
        check("开场门禁：S09 未确认不能开", s.call("POST", "/api/director/start", "dir1-token",
                                                    {"segment_id": "S09"})[0] == 409)
        check("不能跳过 S09 先开 S11", s.call("POST", "/api/director/start", "dir1-token",
                                               {"segment_id": "S11"})[0] == 409)

        code, _ = s.call("POST", "/api/recovery/approve", "prod-token", {"mode": "compress"})
        check("批准压缩成功", code == 200)
        st = s.state()
        s09 = next(x for x in st["segments"] if x["id"] == "S09")
        check("S09 缩到 2:00 且需主持重新确认",
              s09["duration_sec"] == 120 and s09["outline_status"] == "needs_reconfirm")
        check("提纲 diff 已给出改动位置", len(s09["outline_diff"]) == 1)
        code, _ = s.call("POST", "/api/segments/S09/outline/confirm", "host-token",
                         {"text": "旧提纲", "points": [
                             {"key": "p1", "label": "a", "sec": 60},
                             {"key": "p2", "label": "b", "sec": 60},
                             {"key": "p3", "label": "c", "sec": 60}]})
        check("按旧 3:00 提纲确认被拒", code == 409)
        s.prepare()
        st = s.state()
        check("补稿/音源/新提纲后 S09 可播", st["next"]["readiness"]["ready"] is True)

        results = []
        barrier = threading.Barrier(3)

        def fire(token):
            barrier.wait()
            results.append(s.call("POST", "/api/director/start", token, {"segment_id": "S09"}))

        threads = [threading.Thread(target=fire, args=(t,)) for t in ("dir1-token", "dir2-token")]
        [t.start() for t in threads]
        barrier.wait()
        [t.join() for t in threads]
        codes = sorted(c for c, _ in results)
        check("两导播同时点开始：一成功一冲突", codes == [200, 409], codes)
        st = s.state("dir1-token")
        check("只有 S09 一个正式在播段", st["current"]["id"] == "S09")
        check("只有一条未结束事实", len([f for f in st["facts"] if f["actual_end_sec"] is None]) == 1)
        check("开播时钟自动恢复走动", st["program"]["clock_running"] is True)

        snap = next(f for f in st["facts"] if f["segment_id"] == "S09")["script_snapshot"]
        code, _ = s.call("POST", "/api/segments/S09/script", "rep1-token",
                         {"content": "迟交的新访谈稿，增加一个必问问题。"})
        st = s.state()
        fact = next(f for f in st["facts"] if f["segment_id"] == "S09")
        check("旧稿迟交到已开播段：快照不变", code == 200 and fact["script_snapshot"] == snap)
        check("记录 late_script 事件", any(e["type"] == "late_script" and e["segment_id"] == "S09"
                                            for e in st["events"]))
        code, _ = s.call("POST", "/api/segments/S02/script", "rep2-token",
                         {"content": "要闻补充稿（已播段迟交）"})
        st = s.state()
        check("已播段迟交只归档，不改过去事实",
              code == 200 and next(f for f in st["facts"] if f["segment_id"] == "S02")["script_snapshot"]
              != "要闻补充稿（已播段迟交）")

        check("调整顺序不能移动在播段",
              s.call("POST", "/api/plan/reorder", "prod-token",
                     {"ordered_ids": ["S10", "S11", "S12", "S09"]})[0] == 409)
        check("调整剩余顺序成功",
              s.call("POST", "/api/plan/reorder", "prod-token",
                     {"ordered_ids": ["S11", "S10", "S12"]})[0] == 200)
        st = s.state()
        check("在播段仍为 S09", st["current"]["id"] == "S09")

        code, _ = s.call("POST", "/api/clock/pause", "dir1-token", {"note": "等主持调整"})
        check("导播暂停时钟", code == 200 and s.state()["program"]["clock_running"] is False)
        now_frozen = s.state()["program"]["now_sec"]
        time.sleep(1.5)
        check("暂停期间时钟冻结", s.state()["program"]["now_sec"] == now_frozen)

        s.restart()
        st = s.state("dir2-token")
        check("重开应用后继续当前节目（S09 仍在播）", st["current"] and st["current"]["id"] == "S09")
        check("重开后时钟仍暂停", st["program"]["clock_running"] is False)
        check("重开后事实仍为一条未结束", len([f for f in st["facts"] if f["actual_end_sec"] is None]) == 1)

        code, r = s.call("POST", "/api/director/stop", "dir2-token", {})
        check("结束本段记录实际时间", code == 200 and r["actual_sec"] > 0)
        st = s.state()
        check("S09 转已播且事实封口",
              next(x for x in st["segments"] if x["id"] == "S09")["status"] == "aired"
              and next(f for f in st["facts"] if f["segment_id"] == "S09")["actual_end_sec"] is not None)
        check("暂停期间结束，实际结束时间不晚于暂停时刻",
              next(f for f in st["facts"] if f["segment_id"] == "S09")["actual_end_sec"] <= now_frozen + 1e-6)
    finally:
        s.stop()


def scenario_withdraw():
    print("\n== 场景 B：整段撤出 3/3/2，撤段后仍到达准备消息")
    s = Server(8112).start()
    try:
        st = s.state()
        check("撤出前差额 2:00", st["recovery"]["gap_sec"] == 120)
        check("必播 S12 不可撤", s.call("POST", "/api/recovery/approve", "prod-token",
                                         {"mode": "withdraw", "withdraw_ids": ["S12"]})[0] == 409)
        check("撤出两个非必播段超时也会被拒",
              s.call("POST", "/api/recovery/approve", "prod-token",
                     {"mode": "withdraw", "withdraw_ids": ["S09", "S11"]})[0] == 409)
        code, _ = s.call("POST", "/api/recovery/approve", "prod-token",
                         {"mode": "withdraw", "withdraw_ids": ["S11"]})
        check("撤出服务资讯 S11 成功", code == 200)
        st = s.state()
        planned = [x for x in st["segments"] if x["status"] == "planned"]
        check("撤出后 3/3/2（S09 3:00、S10 3:00、S12 2:00）",
              [(x["id"], x["duration_sec"]) for x in planned]
              == [("S09", 180), ("S10", 180), ("S12", 120)])
        check("撤出后差额归零", st["recovery"]["gap_sec"] == 0)
        s11 = next(x for x in st["segments"] if x["id"] == "S11")
        check("撤段有未播去向与原因", s11["unplayed_reason"] and s11["status"] == "withdrawn")
        check("撤段稿件保留归档", s11["script_version"] >= 1)
        s.call("POST", "/api/segments/S11/script", "rep1-token", {"content": "撤后补交稿"})
        s.call("POST", "/api/segments/S11/audio", "rep1-token", {"ready": True})
        st = s.state()
        check("撤段后仍到达的稿件/音源消息不改排出安排",
              next(x for x in st["segments"] if x["id"] == "S11")["status"] == "withdrawn")
        check("记录 prep_after_withdraw 事件",
              any(e["type"] == "prep_after_withdraw" for e in st["events"]))
        check("撤段后计划合计仍等于剩余时间",
              st["recovery"]["total_sec"] == st["recovery"]["remaining_sec"])
    finally:
        s.stop()


def scenario_late_show_unrecoverable():
    print("\n== 场景 C：前段拖时、无法恢复、导播申请临时处置")
    s = Server(8113).start()
    try:
        s.call("POST", "/api/clock/pause", "dir1-token", {"note": "演示暂停"})
        s.call("POST", "/api/clock/advance", "dir1-token", {"seconds": 180, "note": "采访多拖一分钟"})
        st = s.state()
        check("推进 3:00 后剩余约 5:00", abs(st["program"]["remaining_sec"] - 300) <= 3)
        check("差额增至 5:00", st["recovery"]["gap_sec"] == 300)
        check("仅压缩 2:00 不足，建议标为不可行", st["recovery"]["proposal"]["feasible"] is False)
        check("撤 S11 后仍超时，被拒",
              s.call("POST", "/api/recovery/approve", "prod-token",
                     {"mode": "withdraw", "withdraw_ids": ["S11"]})[0] == 409)
        check("时钟运行时不能演示推进",
              (s.call("POST", "/api/clock/resume", "dir1-token", {})[0] == 200
               and s.call("POST", "/api/clock/advance", "dir1-token", {"seconds": 60})[0] == 409))
        s.call("POST", "/api/clock/pause", "dir1-token", {})
        s.call("POST", "/api/clock/advance", "dir1-token", {"seconds": 185})
        st = s.state()
        check("剩余已低于必播最短 2:00 → 无法恢复",
              st["recovery"]["unrecoverable"] is True,
              f"remaining={st['recovery']['remaining_sec']} must={st['recovery']['must_min_sec']}")
        check("无法恢复时禁止自动批准方案",
              s.call("POST", "/api/recovery/approve", "prod-token", {"mode": "compress"})[0] == 409)
        check("应用不自动删必播：S12 仍在计划内",
              any(x["id"] == "S12" for x in st["segments"] if x["status"] == "planned"))
        check("导播可申请临时处置",
              s.call("POST", "/api/override/request", "dir1-token",
                     {"reason": "必播台号最短 2:00 超过剩余时间，申请临时处置"})[0] == 200)
        check("申请已登记",
              s.state()["program"]["override_requested"] == 1)
        check("制片人受理",
              s.call("POST", "/api/override/ack", "prod-token")[0] == 200)
        check("受理后清除申请标记", s.state()["program"]["override_requested"] == 0)
    finally:
        s.stop()


def scenario_emergency():
    print("\n== 场景 D：应急插播全流程（签发→会签打断→续接恢复→更正→硬点缺播）")
    s = Server(8114).start()
    BASE = 12 * 3600 + 4 * 60
    try:
        st = s.state("duty1-token")
        em = st["emergency"]
        check("种子通知为草稿（未签发）", em["notices"][0]["status"] == "draft")
        check("未签发时没有可执行命令", em["commands"] == [])
        check("未签发不得开播（无命令可同意）",
              s.consent("EC-001", "duty1-token", "start", "x")[0] == 404)

        code, r = s.call("POST", "/api/emergency/notices/EN-001/sign", "sign-token")
        check("签发员签发生成不可改命令", code == 200 and r["command_id"] == "EC-001")
        cid, bh = r["command_id"], r["body_hash"]
        check("已签发通知正文不可改",
              s.call("PUT", "/api/emergency/notices/EN-001", "edit-token",
                     {"region": "滨江区（虚构区域）", "body": "改几个字",
                      "station_ids": ["ST-1"], "valid_from_sec": BASE,
                      "valid_to_sec": BASE + 600, "max_air_sec": 180})[0] == 409)

        st = s.state("prod-token")
        cmd = st["emergency"]["commands"][0]
        check("值班员不在线时明确不可执行",
              cmd["executability"]["ok"] is False
              and any("在线值班员不足" in x for x in cmd["executability"]["reasons"]),
              cmd["executability"])

        # S09 开播，时钟走到 12:05:30（已播 90 秒）
        s.call("POST", "/api/segments/S10/script", "rep2-token",
               {"content": "高温橙色预警，电网启动有序用电。"})
        s.call("POST", "/api/segments/S10/audio", "rep2-token", {"ready": True})
        s.call("POST", "/api/segments/S11/audio", "rep1-token", {"ready": True})
        s.call("POST", "/api/segments/S09/outline/confirm", "host-token",
               {"text": "三问提纲", "points": [{"key": "p1", "label": "三问", "sec": 180}]})
        s.call("POST", "/api/segments/S10/outline/confirm", "host-token",
               {"text": "两条提纲", "points": [{"key": "p1", "label": "两条", "sec": 180}]})
        check("S09 开播", s.call("POST", "/api/director/start", "dir1-token",
                                   {"segment_id": "S09"})[0] == 200)
        s.set_clock(BASE + 90, True)

        # 单人重复批准不计入；第二同意针对另一正文不计入
        s.consent(cid, "duty1-token", "start", bh)
        check("单人重复批准被拒",
              s.call("POST", f"/api/emergency/commands/{cid}/consents", "duty1-token",
                     {"consent_id": uuid.uuid4().hex, "intent": "start", "body_hash": bh})[0] == 409)
        check("针对另一正文的同意不计入",
              s.consent(cid, "duty2-token", "start", "ffffeeee00001111")[0] == 409)
        st = s.state("duty2-token")
        check("会签仍为 1/2，未开播", st["emergency"]["commands"][0]["quorum"]["start"] == 1
              and st["emergency"]["executing_command_id"] is None)

        code, r = s.consent(cid, "duty2-token", "start", bh)
        check("第二人同意后会签开播", code == 200 and r.get("executed") is True)
        st = s.state("dir1-token")
        check("三台来源均为应急", all(x["source"] == "emergency"
                                      for x in st["emergency"]["stations"]))
        check("S09 被打断待安排", st["interrupted"]["id"] == "S09"
              and abs(st["interrupted"]["interrupted_offset_sec"] - 90) < 2)
        check("应急期间常规播出暂停",
              s.call("POST", "/api/director/start", "dir1-token", {"segment_id": "S10"})[0] == 409)
        check("迟到同意幂等查询可用",
              s.call("GET", "/api/emergency/control", "duty1-token")[1]["executing_command_id"] == cid)

        check("主持人确认续接位置",
              s.call("POST", "/api/segments/S09/resume/confirm", "host-token",
                     {"offset_sec": 90, "note": "从第二问继续"})[0] == 200)
        s.quorum(cid, bh, "stop")
        st = s.state("dir1-token")
        check("插播结束各台切回节目", all(x["source"] == "program"
                                          for x in st["emergency"]["stations"]))
        check("每台一段实际插播区间",
              len([i for i in st["emergency"]["intervals"] if i["command_id"] == cid]) == 3)

        code, r = s.call("POST", "/api/director/start", "dir1-token", {"segment_id": "S09"})
        check("从 90 秒处续播 S09", code == 200 and r.get("resumed_from_sec") == 90)
        s.call("POST", "/api/director/stop", "dir1-token", {})
        st = s.state("dir1-token")
        facts = [f for f in st["facts"] if f["segment_id"] == "S09"]
        check("S09 留下打断+续播两条事实", len(facts) == 2
              and facts[0]["interrupted"] == 1 and facts[1]["resumed_from_sec"] == 90)
        check("不自动从头跑串联单：S10 仍待播", st["next"]["id"] == "S10")

        # 更正：重新审核并引用被替代命令；已播区间追加公开更正标记
        code, r = s.call("POST", "/api/emergency/notices/EN-001/corrections", "edit-token",
                         {"body": "【虚构文本】更正后的应急通知正文。",
                          "correction_note": "公开更正：前文管制路段有误。"})
        check("编辑办理更正生成新草稿", code == 200)
        nid2 = r["notice_id"]
        code, r = s.call("POST", f"/api/emergency/notices/{nid2}/sign", "sign-token")
        cid2, bh2 = r["command_id"], r["body_hash"]
        st = s.state("duty1-token")
        cmds = {c["id"]: c for c in st["emergency"]["commands"]}
        check("更正命令引用被替代命令", cmds[cid2]["supersedes_command_id"] == cid)
        check("已播错误区间追加公开更正标记且记录不改写",
              all(i["corrected_by"] == cid2 for i in st["emergency"]["intervals"]
                  if i["command_id"] == cid))
        check("旧通知迟到的同意被拒",
              s.consent(cid, "duty3-token", "start", bh)[0] == 409)

        # 更正命令开播 → 越过硬点 → 台号缺播登记
        s.quorum(cid2, bh2, "start")
        s.call("POST", "/api/clock/pause", "dir1-token", {})
        code, _ = s.call("POST", "/api/clock/advance", "dir1-token",
                         {"seconds": 480, "note": "插播越过硬点"})
        check("应急期间允许演示越过硬点", code == 200)
        st = s.state("dir1-token")
        s12 = next(x for x in st["segments"] if x["id"] == "S12")
        check("硬点错过登记缺播", s12["status"] == "missed" and "缺播" in s12["unplayed_reason"])
        check("超过最长连续播报自动切回",
              st["emergency"]["commands"][1]["end_reason"] == "max_air")
        check("缺播段不能再开播",
              s.call("POST", "/api/director/start", "dir1-token", {"segment_id": "S12"})[0] == 409)
    finally:
        s.stop()


def main():
    for fn in (scenario_compress_and_live, scenario_withdraw, scenario_late_show_unrecoverable,
               scenario_emergency):
        fn()
    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
