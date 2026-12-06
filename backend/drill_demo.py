"""应急插播值班演练：两种场景走同一套真实 HTTP 接口，不硬编码产品模式。

场景一（正常值班）：秦川第 0 秒发起同意，罗斌的同意第 12 秒到达 → 会签达成即开播。
场景二（一人断联）：秦川断联不操作，罗斌、白露第 12 秒完成会签 → 开播；
秦川随后回连补交迟到动作，被共享控制端拒绝，不能覆盖已生效状态。

每个场景都实际打印：人员操作数、各操作时刻、等待时长与播出开始时刻，
并校验播出开始在 3 分钟（180 秒）要求以内。

    .venv/bin/python drill_demo.py            # 真实等待 12 秒间隔
    DRILL_GAP_SEC=2 .venv/bin/python drill_demo.py   # 快速自检
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

PY = sys.executable
GAP = float(os.environ.get("DRILL_GAP_SEC", "12"))
LIMIT_SEC = 180.0  # 3 分钟要求
PASS, FAIL = 0, 0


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
        self.tmp = tempfile.mkdtemp(prefix="newsroom-drill-")
        self.db = os.path.join(self.tmp, "drill.db")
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


def consent(srv, cid, token, bh, intent="start"):
    return srv.call("POST", f"/api/emergency/commands/{cid}/consents", token,
                    {"consent_id": uuid.uuid4().hex, "intent": intent, "body_hash": bh})


def sign_seed_notice(srv):
    code, r = srv.call("POST", "/api/emergency/notices/EN-001/sign", "sign-token")
    assert code == 200, r
    return r["command_id"], r["body_hash"]


def stop_quorum(srv, cid, bh, t1, t2):
    consent(srv, cid, t1, bh, "stop")
    consent(srv, cid, t2, bh, "stop")


def report(title, ops, start_elapsed):
    print(f"  — {title} —")
    for i, (t, who, what) in enumerate(ops, 1):
        print(f"    操作 {i}  T+{t:4.1f}s  {who}：{what}")
    print(f"    人员操作数 {len(ops)} · 等待 {start_elapsed:.1f}s · "
          f"播出开始 T+{start_elapsed:.1f}s（要求 < {LIMIT_SEC:.0f}s）")
    check("播出开始在 3 分钟要求以内", start_elapsed < LIMIT_SEC,
          f"实际 {start_elapsed:.1f}s")


def scenario_normal():
    print("\n== 场景一：正常值班（双人会签，第 0 秒发起、第 12 秒第二份同意）")
    srv = Server(8121).start()
    try:
        cid, bh = sign_seed_notice(srv)
        t0 = time.monotonic()
        ops = []

        consent(srv, cid, "duty1-token", bh)
        ops.append((time.monotonic() - t0, "秦川", "同意开播（会签 1/2）"))

        time.sleep(GAP)
        code, r = consent(srv, cid, "duty2-token", bh)
        started = time.monotonic() - t0
        ops.append((time.monotonic() - t0, "罗斌", "同意开播（会签 2/2）→ 播出开始"))
        check("第二份同意到达即开播", code == 200 and r.get("executed") is True, r)

        ctl = srv.call("GET", "/api/emergency/control", "duty1-token")[1]
        check("三台实际来源均为应急命令",
              all(s["source"] == "emergency" and s["command_id"] == cid
                  for s in ctl["stations"]), ctl)
        report("正常值班", ops, started)
        stop_quorum(srv, cid, bh, "duty1-token", "duty2-token")
    finally:
        srv.stop()


def scenario_disconnect():
    print("\n== 场景二：一人断联（另两人第 12 秒会签开播，原岗回连迟到动作被拒）")
    srv = Server(8122).start()
    try:
        cid, bh = sign_seed_notice(srv)
        t0 = time.monotonic()
        ops = []
        print("    （秦川断联，不执行任何操作）")

        time.sleep(GAP)
        consent(srv, cid, "duty2-token", bh)
        ops.append((time.monotonic() - t0, "罗斌", "同意开播（会签 1/2）"))
        code, r = consent(srv, cid, "duty3-token", bh)
        started = time.monotonic() - t0
        ops.append((time.monotonic() - t0, "白露", "同意开播（会签 2/2）→ 播出开始"))
        check("断联情况下另两人会签即可开播", code == 200 and r.get("executed") is True, r)
        report("一人断联", ops, started)

        time.sleep(min(2.0, GAP))
        code, r = consent(srv, cid, "duty1-token", bh)
        check("原岗回连后的迟到开播动作被拒，不能覆盖已生效状态",
              code == 409, f"code={code} {r}")
        ctl = srv.call("GET", "/api/emergency/control", "duty1-token")[1]
        check("控制端仍只有一路实际来源",
              all(s["source"] == "emergency" and s["command_id"] == cid
                  for s in ctl["stations"]), ctl)
        stop_quorum(srv, cid, bh, "duty2-token", "duty3-token")
    finally:
        srv.stop()


def main():
    print(f"应急插播值班演练（双人会签协议；同意间隔 {GAP:.0f}s，3 分钟要求 = {LIMIT_SEC:.0f}s）")
    scenario_normal()
    scenario_disconnect()
    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
