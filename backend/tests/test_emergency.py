"""应急插播场景测试。

覆盖任务要求的验证点：未签发不播、权限不过期复活、每台来源唯一、
被打断内容有明确后续；以及旧通知迟到、单人重复批准、第二同意针对另一正文、
撤销与开播同刻、接管后原岗回连等边界。
"""

import os
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("NEWSROOM_DB", "/tmp/placeholder.db")

from app import db as dbmod
from app.main import create_app

HARD = 12 * 3600 + 12 * 60
BASE = 12 * 3600 + 4 * 60  # 12:04:00


@pytest.fixture()
def client(tmp_path, monkeypatch):
    path = str(tmp_path / "test.db")
    monkeypatch.setenv("NEWSROOM_DB", path)
    with TestClient(create_app()) as c:
        c.db_path = path
        yield c


def h(token):
    return {"X-Token": token}


def state(c, token="duty1-token"):
    return c.get("/api/state", headers=h(token)).json()


def set_clock(c, sec, running=False):
    conn = dbmod.connect(c.db_path)
    dbmod.set_clock(conn, sec, running)
    conn.close()


def sign_seed(c):
    """签发种子通知 EN-001，返回 (command_id, body_hash)。"""
    r = c.post("/api/emergency/notices/EN-001/sign", headers=h("sign-token"))
    assert r.status_code == 200, r.text
    return r.json()["command_id"], r.json()["body_hash"]


def consent(c, cid, token, cid_prefix, intent="start", body_hash=None):
    return c.post(f"/api/emergency/commands/{cid}/consents", headers=h(token),
                  json={"consent_id": cid_prefix, "intent": intent,
                        "body_hash": body_hash or ""})


def quorum_start(c, cid, bh, t1="duty1-token", t2="duty2-token"):
    r1 = consent(c, cid, t1, f"{cid}-a-{t1}", "start", bh)
    assert r1.status_code == 200 and r1.json()["executed"] is False, r1.text
    r2 = consent(c, cid, t2, f"{cid}-b-{t2}", "start", bh)
    assert r2.status_code == 200 and r2.json()["executed"] is True, r2.text


def quorum_stop(c, cid, bh, t1="duty1-token", t2="duty2-token"):
    consent(c, cid, t1, f"{cid}-s-{t1}", "stop", bh)
    r2 = consent(c, cid, t2, f"{cid}-t-{t2}", "stop", bh)
    assert r2.status_code == 200 and r2.json()["executed"] is True, r2.text


def prepare_all(c):
    c.post("/api/segments/S10/script", headers=h("rep2-token"),
           json={"content": "高温橙色预警，供电负荷创新高。"})
    for sid in ("S10", "S11"):
        c.post(f"/api/segments/{sid}/audio", headers=h("rep2-token"), json={"ready": True})
    c.post("/api/segments/S09/outline/confirm", headers=h("host-token"),
           json={"text": "确认", "points": [{"key": "p1", "label": "三问", "sec": 180}]})
    c.post("/api/segments/S10/outline/confirm", headers=h("host-token"),
           json={"text": "确认", "points": [{"key": "p1", "label": "两条", "sec": 180}]})


def start_s09_and_interrupt(c, cid, bh, offset_sec=90):
    """S09 开播后把时钟推到 offset，再会签开播应急命令。"""
    prepare_all(c)
    assert c.post("/api/director/start", headers=h("dir1-token"),
                  json={"segment_id": "S09"}).status_code == 200
    set_clock(c, BASE + offset_sec, True)
    quorum_start(c, cid, bh)


# ---------------------------------------------------------------- 签发与撤销
def test_unsigned_notice_cannot_air(client):
    st = state(client)
    notice = st["emergency"]["notices"][0]
    assert notice["status"] == "draft"
    assert "未签发" in notice["executable_note"]
    assert st["emergency"]["commands"] == []
    # 未签发没有命令，任何开播同意都无处提交
    r = consent(client, "EC-001", "duty1-token", "x-00000001", "start", "whatever")
    assert r.status_code == 404
    # 角色不对也不能签发
    assert client.post("/api/emergency/notices/EN-001/sign",
                       headers=h("dir1-token")).status_code == 403


def test_revoked_notice_cannot_air(client):
    cid, bh = sign_seed(client)
    r = client.post(f"/api/emergency/commands/{cid}/revoke", headers=h("sign-token"),
                    json={"reason": "区域情况解除（虚构演练）"})
    assert r.status_code == 200
    r = consent(client, cid, "duty1-token", "x-00000002", "start", bh)
    assert r.status_code == 409 and "不得开播" in r.json()["detail"] or "不再受理" in r.json()["detail"]
    st = state(client)
    assert st["emergency"]["commands"][0]["status"] == "revoked"
    assert all(s["source"] == "program" for s in st["emergency"]["stations"])


def test_signed_notice_body_is_immutable(client):
    sign_seed(client)
    r = client.put("/api/emergency/notices/EN-001", headers=h("edit-token"), json={
        "region": "滨江区（虚构区域）", "body": "只改几个字的正文",
        "station_ids": ["ST-1"], "valid_from_sec": BASE, "valid_to_sec": BASE + 600,
        "max_air_sec": 180})
    assert r.status_code == 409 and "不可改" in r.json()["detail"]
    # 导播更不能改通知
    assert client.put("/api/emergency/notices/EN-001", headers=h("dir1-token"), json={
        "region": "x", "body": "y", "station_ids": ["ST-1"],
        "valid_from_sec": BASE, "valid_to_sec": BASE + 600,
        "max_air_sec": 180}).status_code == 403


def test_sign_requires_materials_and_second_person(client):
    # 材料未齐不能签发：生效区间倒置
    r = client.post("/api/emergency/notices", headers=h("edit-token"), json={
        "region": "虚构区", "body": "虚构正文", "station_ids": ["ST-1"],
        "valid_from_sec": BASE + 600, "valid_to_sec": BASE, "max_air_sec": 180})
    assert r.status_code == 422
    # 未知台站
    r = client.post("/api/emergency/notices", headers=h("edit-token"), json={
        "region": "虚构区", "body": "虚构正文", "station_ids": ["ST-9"],
        "valid_from_sec": BASE, "valid_to_sec": BASE + 600, "max_air_sec": 180})
    assert r.status_code == 422
    # 拟稿与签发不能是同一人（构造签发员自拟的草稿）
    conn = dbmod.connect(client.db_path)
    conn.execute(
        "INSERT INTO emergency_notices (id,region,body,stations_json,valid_from_sec,"
        "valid_to_sec,max_air_sec,status,created_by,created_at_sec)"
        " VALUES ('EN-900','虚构区','虚构正文','[\"ST-1\"]',?,?,?,'draft','sign-1',?)",
        (BASE, BASE + 600, 180, BASE))
    conn.close()
    r = client.post("/api/emergency/notices/EN-900/sign", headers=h("sign-token"))
    assert r.status_code == 409 and "两人" in r.json()["detail"]


# ---------------------------------------------------------------- 会签执行
def test_single_officer_duplicate_approval_not_counted(client):
    cid, bh = sign_seed(client)
    assert consent(client, cid, "duty1-token", "x-00000011", "start", bh).status_code == 200
    r = consent(client, cid, "duty1-token", "x-00000012", "start", bh)
    assert r.status_code == 409 and "重复批准" in r.json()["detail"]
    st = state(client)
    cmd = st["emergency"]["commands"][0]
    assert cmd["status"] == "signed"
    assert cmd["quorum"]["start"] == 1  # 同一人的第二份不计入


def test_second_consent_for_other_body_rejected(client):
    cid, bh = sign_seed(client)
    assert consent(client, cid, "duty1-token", "x-00000021", "start", bh).status_code == 200
    # 第二份同意针对另一正文指纹：不计入、不开播
    r = consent(client, cid, "duty2-token", "x-00000022", "start", "ffffeeee00001111")
    assert r.status_code == 409 and "不一致" in r.json()["detail"]
    st = state(client)
    cmd = st["emergency"]["commands"][0]
    assert cmd["status"] == "signed" and cmd["quorum"]["start"] == 1
    assert all(s["source"] == "program" for s in st["emergency"]["stations"])


def test_quorum_start_and_stop(client):
    cid, bh = sign_seed(client)
    quorum_start(client, cid, bh)
    st = state(client)
    assert st["emergency"]["executing_command_id"] == cid
    assert all(s["source"] == "emergency" and s["command_id"] == cid
               for s in st["emergency"]["stations"])
    quorum_stop(client, cid, bh)
    st = state(client)
    assert st["emergency"]["executing_command_id"] is None
    assert all(s["source"] == "program" for s in st["emergency"]["stations"])
    cmd = st["emergency"]["commands"][0]
    assert cmd["status"] == "completed" and cmd["end_reason"] == "stop"


def test_unique_source_per_station_and_single_execution(client):
    cid, bh = sign_seed(client)
    # 第二条通知也签发，尝试与在播命令并存
    client.post("/api/emergency/notices", headers=h("edit-token"), json={
        "region": "峡口区（虚构）", "body": "【虚构文本】另一条应急通知。",
        "station_ids": ["ST-2", "ST-3"], "valid_from_sec": BASE,
        "valid_to_sec": BASE + 900, "max_air_sec": 120})
    r = client.post("/api/emergency/notices/EN-002/sign", headers=h("sign-token"))
    cid2, bh2 = r.json()["command_id"], r.json()["body_hash"]
    quorum_start(client, cid, bh)
    # 第二条命令此时不能开播：共享控制端只保留一路
    r = consent(client, cid2, "duty1-token", "x-00000031", "start", bh2)
    assert r.status_code == 409 and "只保留一路" in r.json()["detail"]
    conn = sqlite3.connect(client.db_path)
    rows = conn.execute(
        "SELECT station_id, COUNT(*) n FROM station_intervals WHERE end_sec IS NULL"
        " GROUP BY station_id").fetchall()
    conn.close()
    assert len(rows) == 3 and all(n == 1 for _, n in rows)
    st = state(client)
    assert len([i for i in st["emergency"]["intervals"] if i["end_sec"] is None]) == 3


def test_idempotent_consent_and_query_before_retry(client):
    cid, bh = sign_seed(client)
    r1 = consent(client, cid, "duty1-token", "x-00000041", "start", bh)
    assert r1.status_code == 200
    # 回复未知：先查同意号，已生效则不必重提
    r = client.get("/api/emergency/consents/x-00000041", headers=h("duty1-token"))
    assert r.status_code == 200 and r.json()["consent"]["id"] == "x-00000041"
    # 同一同意号重试：幂等返回，不产生副作用
    r2 = consent(client, cid, "duty1-token", "x-00000041", "start", bh)
    assert r2.status_code == 200 and r2.json()["deduplicated"] is True
    st = state(client)
    assert st["emergency"]["commands"][0]["quorum"]["start"] == 1
    # 控制端查询当前命令与实际来源
    ctl = client.get("/api/emergency/control", headers=h("duty1-token")).json()
    assert ctl["executing_command_id"] is None
    assert {s["id"]: s["source"] for s in ctl["stations"]} == {
        "ST-1": "program", "ST-2": "program", "ST-3": "program"}


def test_reconnect_after_quorum_late_action_rejected(client):
    """接管后原岗回连：另两人已会签开播，第三人的迟到动作不能覆盖。"""
    cid, bh = sign_seed(client)
    quorum_start(client, cid, bh, t1="duty2-token", t2="duty3-token")
    r = consent(client, cid, "duty1-token", "x-00000051", "start", bh)
    assert r.status_code == 409 and "不再受理" in r.json()["detail"]
    st = state(client)
    assert len([i for i in st["emergency"]["intervals"] if i["end_sec"] is None]) == 3
    assert st["emergency"]["commands"][0]["quorum"]["start"] == 2


def test_permission_not_revived_after_expiry(client):
    cid, bh = sign_seed(client)
    assert consent(client, cid, "duty1-token", "x-00000061", "start", bh).status_code == 200
    # 时钟越过生效区间末尾（种子通知到 12:30），sweep 置过期
    set_clock(client, 12 * 3600 + 31 * 60, False)
    st = state(client)
    assert st["emergency"]["commands"][0]["status"] == "expired"
    # 既有的一份同意不能复活权限，新的同意也被拒
    r = consent(client, cid, "duty2-token", "x-00000062", "start", bh)
    assert r.status_code == 409
    assert state(client)["emergency"]["executing_command_id"] is None


def test_revoke_and_start_same_moment(client):
    """撤销与开播同刻：事务串行后必居其一，状态保持一致。"""
    cid, bh = sign_seed(client)
    assert consent(client, cid, "duty1-token", "x-00000071", "start", bh).status_code == 200
    results = {}
    barrier = threading.Barrier(3)

    def do_revoke():
        barrier.wait()
        results["revoke"] = client.post(
            f"/api/emergency/commands/{cid}/revoke", headers=h("sign-token"),
            json={"reason": "签发员撤销（虚构演练）"}).status_code

    def do_consent():
        barrier.wait()
        results["consent"] = consent(client, cid, "duty2-token",
                                     "x-00000072", "start", bh).status_code

    threads = [threading.Thread(target=do_revoke), threading.Thread(target=do_consent)]
    [t.start() for t in threads]
    barrier.wait()
    [t.join() for t in threads]
    st = state(client)
    cmd = st["emergency"]["commands"][0]
    open_intervals = [i for i in st["emergency"]["intervals"] if i["end_sec"] is None]
    if results["consent"] == 200:
        # 开播先生效，撤销随后结束插播：区间全部封口且命令已撤销
        assert results["revoke"] == 200
        assert cmd["status"] == "revoked" and cmd["end_reason"] == "revoked"
        assert open_intervals == []
        assert len(st["emergency"]["intervals"]) == 3
    else:
        # 撤销先生效，迟到的开播同意被拒
        assert results["consent"] == 409
        assert cmd["status"] == "revoked"
        assert open_intervals == [] and st["emergency"]["intervals"] == []


# ---------------------------------------------------------------- 更正
def test_correction_rereview_replaces_and_late_old_notice_loses(client):
    cid, bh = sign_seed(client)
    # 旧命令上先集到一份同意
    assert consent(client, cid, "duty1-token", "x-00000081", "start", bh).status_code == 200
    # 编辑办理更正：引用被替代通知，需重新签发
    r = client.post("/api/emergency/notices/EN-001/corrections", headers=h("edit-token"),
                    json={"body": "【虚构文本】更正后的应急通知正文。",
                          "correction_note": "更正：前文管制路段有误，以此为准。"})
    assert r.status_code == 200
    nid2 = r.json()["notice_id"]
    r = client.post(f"/api/emergency/notices/{nid2}/sign", headers=h("sign-token"))
    assert r.status_code == 200
    cid2, bh2 = r.json()["command_id"], r.json()["body_hash"]
    assert cid2 != cid and bh2 != bh
    st = state(client)
    cmds = {c["id"]: c for c in st["emergency"]["commands"]}
    assert cmds[cid]["status"] == "superseded"
    assert cmds[cid2]["supersedes_command_id"] == cid
    # 旧通知迟到：针对旧命令的同意被拒，旧命令不能挤掉已获准的更正
    r = consent(client, cid, "duty2-token", "x-00000082", "start", bh)
    assert r.status_code == 409
    assert st["emergency"]["executing_command_id"] is None
    # 旧命令上的一份同意不转移到新命令
    assert cmds[cid2]["quorum"]["start"] == 0
    # 更正命令需重新会签才能开播
    quorum_start(client, cid2, bh2)
    assert state(client)["emergency"]["executing_command_id"] == cid2


def test_correction_of_aired_command_appends_public_mark(client):
    cid, bh = sign_seed(client)
    quorum_start(client, cid, bh)
    quorum_stop(client, cid, bh)
    before = state(client)["emergency"]["intervals"]
    assert len(before) == 3 and all(i["end_sec"] is not None for i in before)
    r = client.post("/api/emergency/notices/EN-001/corrections", headers=h("edit-token"),
                    json={"body": "【虚构文本】对已播通知的公开更正。",
                          "correction_note": "公开更正：此前播出内容有误。"})
    nid2 = r.json()["notice_id"]
    r = client.post(f"/api/emergency/notices/{nid2}/sign", headers=h("sign-token"))
    cid2 = r.json()["command_id"]
    after = state(client)["emergency"]["intervals"]
    # 已播区间原样保留（起止不变），只追加公开更正标记
    by_id_before = {i["id"]: i for i in before}
    for i in after:
        b = by_id_before[i["id"]]
        assert i["start_sec"] == b["start_sec"] and i["end_sec"] == b["end_sec"]
        assert i["corrected_by"] == cid2
    cmds = {c["id"]: c for c in state(client)["emergency"]["commands"]}
    assert cmds[cid]["status"] == "completed"
    assert cmds[cid]["superseded_by_command_id"] == cid2


def test_correction_chain_must_use_latest(client):
    sign_seed(client)
    r = client.post("/api/emergency/notices/EN-001/corrections", headers=h("edit-token"),
                    json={"body": "【虚构文本】第一次更正。", "correction_note": "第一次更正"})
    nid2 = r.json()["notice_id"]
    client.post(f"/api/emergency/notices/{nid2}/sign", headers=h("sign-token"))
    # 对已被替代的旧通知再办更正：拒绝，须基于最新版本
    r = client.post("/api/emergency/notices/EN-001/corrections", headers=h("edit-token"),
                    json={"body": "【虚构文本】基于旧通知的再次更正。",
                          "correction_note": "试图绕过最新更正"})
    assert r.status_code == 409


# ---------------------------------------------------------------- 打断与恢复
def test_interrupted_talk_segment_resume_flow(client):
    cid, bh = sign_seed(client)
    start_s09_and_interrupt(client, cid, bh, offset_sec=90)
    st = state(client, "dir1-token")
    intr = st["interrupted"]
    assert intr["id"] == "S09" and intr["resume_class"] == "talk"
    assert intr["interrupted_offset_sec"] == pytest.approx(90, abs=2)
    assert intr["readiness"]["ready"] is False
    # 应急期间常规播出控制暂停
    r = client.post("/api/director/start", headers=h("dir1-token"), json={"segment_id": "S09"})
    assert r.status_code == 409 and "应急插播进行中" in r.json()["detail"]
    # 未确认续接位置前不能续播
    quorum_stop(client, cid, bh)
    r = client.post("/api/director/start", headers=h("dir1-token"), json={"segment_id": "S09"})
    assert r.status_code == 409 and "续接" in r.json()["detail"]
    # 主持人确认续接位置
    r = client.post("/api/segments/S09/resume/confirm", headers=h("host-token"),
                    json={"offset_sec": 90, "note": "从第二问继续"})
    assert r.status_code == 200
    # 续播：从 90 秒处继续，剩余 90 秒
    r = client.post("/api/director/start", headers=h("dir1-token"), json={"segment_id": "S09"})
    assert r.status_code == 200 and r.json()["resumed_from_sec"] == 90
    st = state(client, "dir1-token")
    facts = [f for f in st["facts"] if f["segment_id"] == "S09"]
    assert len(facts) == 2
    assert facts[0]["interrupted"] == 1 and facts[0]["actual_end_sec"] is not None
    assert facts[1]["resumed_from_sec"] == 90
    assert facts[1]["plan_end_sec"] - facts[1]["plan_start_sec"] == pytest.approx(90, abs=1)
    client.post("/api/director/stop", headers=h("dir1-token"), json={})
    st = state(client, "dir1-token")
    # 不自动把停掉的串联单从头跑：S10 仍是待播，需人工继续
    assert st["current"] is None
    assert st["next"]["id"] == "S10"
    assert not [f for f in st["facts"] if f["segment_id"] == "S10"]


def test_interrupted_prerecorded_safe_point_replay(client):
    cid, bh = sign_seed(client)
    # 直接构造 S11（预录段）在播：事实从 12:04 开始，时钟走到 12:04:30
    conn = dbmod.connect(client.db_path)
    conn.execute("UPDATE segments SET status='airing' WHERE id='S11'")
    conn.execute(
        "INSERT INTO facts (segment_id,plan_start_sec,plan_end_sec,actual_start_sec,"
        "script_snapshot,script_version,outline_snapshot,outline_version,started_by)"
        " VALUES ('S11',?,?,?,'',1,'',1,'dir-1')", (BASE, BASE + 120, BASE))
    conn.close()
    set_clock(client, BASE + 30, True)
    quorum_start(client, cid, bh)
    st = state(client, "prod-token")
    intr = st["interrupted"]
    assert intr["id"] == "S11" and intr["resume_class"] == "prerecorded"
    assert intr["interrupted_offset_sec"] == pytest.approx(30, abs=2)
    quorum_stop(client, cid, bh)
    # 主持人确认对预录段不适用
    r = client.post("/api/segments/S11/resume/confirm", headers=h("host-token"),
                    json={"offset_sec": 0})
    assert r.status_code == 409
    # 未标记的起点不能用
    r = client.post("/api/segments/S11/resume/safe-point", headers=h("prod-token"),
                    json={"offset_sec": 30})
    assert r.status_code == 409 and "安全起点" in r.json()["detail"]
    # 选择事先标记的安全起点重播
    r = client.post("/api/segments/S11/resume/safe-point", headers=h("prod-token"),
                    json={"offset_sec": 60})
    assert r.status_code == 200
    r = client.post("/api/director/start", headers=h("dir1-token"), json={"segment_id": "S11"})
    assert r.status_code == 200 and r.json()["resumed_from_sec"] == 60
    st = state(client, "dir1-token")
    fact = [f for f in st["facts"] if f["segment_id"] == "S11"][-1]
    assert fact["resumed_from_sec"] == 60
    assert fact["plan_end_sec"] - fact["plan_start_sec"] == pytest.approx(60, abs=1)


def test_abandon_resume_unblocks_queue(client):
    cid, bh = sign_seed(client)
    start_s09_and_interrupt(client, cid, bh, offset_sec=45)
    quorum_stop(client, cid, bh)
    r = client.post("/api/segments/S09/resume/abandon", headers=h("prod-token"),
                    json={"reason": "剩余时间不足，访谈不再续播"})
    assert r.status_code == 200
    st = state(client, "dir1-token")
    s09 = next(s for s in st["segments"] if s["id"] == "S09")
    assert s09["status"] == "interrupted" and s09["disposition"] == "not_resumed"
    assert s09["unplayed_reason"]
    # 队列继续：下一条是 S10，可正常开播
    assert st["next"]["id"] == "S10"
    r = client.post("/api/director/start", headers=h("dir1-token"), json={"segment_id": "S10"})
    assert r.status_code == 200


def test_missed_hardpoint_registered_not_replayed(client):
    cid, bh = sign_seed(client)
    start_s09_and_interrupt(client, cid, bh, offset_sec=90)
    # 应急期间允许演示时钟越过硬点（演练错过硬点）
    client.post("/api/clock/pause", headers=h("dir1-token"), json={})
    r = client.post("/api/clock/advance", headers=h("dir1-token"),
                    json={"seconds": 480, "note": "插播持续越过硬点"})
    assert r.status_code == 200
    st = state(client, "dir1-token")
    s12 = next(s for s in st["segments"] if s["id"] == "S12")
    assert s12["status"] == "missed"
    assert "缺播" in s12["unplayed_reason"]
    assert any(e["type"] == "segment_missed" for e in st["events"])
    # 越过硬点时插播已超过最长连续播报时长，控制端已自动切回
    assert st["emergency"]["commands"][0]["status"] == "completed"
    assert st["emergency"]["commands"][0]["end_reason"] == "max_air"
    # 缺播段不再出现在计划内，也不能再开播
    assert "S12" not in [s["id"] for s in st["schedule"]]
    r = client.post("/api/director/start", headers=h("dir1-token"), json={"segment_id": "S12"})
    assert r.status_code == 409


def test_max_air_auto_stop(client):
    cid, bh = sign_seed(client)
    quorum_start(client, cid, bh)
    # 时钟推到开播 181 秒之后（种子最长连续播报 180 秒）
    set_clock(client, BASE + 181, True)
    st = state(client)
    cmd = st["emergency"]["commands"][0]
    assert cmd["status"] == "completed" and cmd["end_reason"] == "max_air"
    assert all(s["source"] == "program" for s in st["emergency"]["stations"])
    assert any(e["type"] == "emergency_auto_stop" for e in st["events"])


def test_executability_is_explicit(client):
    st = state(client)
    assert st["emergency"]["notices"][0]["status"] == "draft"
    cid, bh = sign_seed(client)
    # 此时没有值班员在线：明确不可执行
    st = state(client, "prod-token")
    cmd = st["emergency"]["commands"][0]
    assert cmd["executability"]["ok"] is False
    assert any("在线值班员不足" in r for r in cmd["executability"]["reasons"])
    # 两名值班员上线后可执行
    state(client, "duty1-token")
    st = state(client, "duty2-token")
    cmd = st["emergency"]["commands"][0]
    assert cmd["executability"]["ok"] is True, cmd["executability"]
    # 生效区间外不可执行
    set_clock(client, BASE - 60, False)
    st = state(client, "duty2-token")
    cmd = st["emergency"]["commands"][0]
    assert cmd["executability"]["ok"] is False
    assert any("生效区间" in r for r in cmd["executability"]["reasons"])


def test_interrupted_materials_frozen_and_late_script_archived(client):
    cid, bh = sign_seed(client)
    start_s09_and_interrupt(client, cid, bh, offset_sec=60)
    # 被打断段的提纲/音源不可回写
    assert client.post("/api/segments/S09/outline/confirm", headers=h("host-token"),
                       json={"text": "x", "points": [{"key": "p", "label": "a", "sec": 180}]}
                       ).status_code == 409
    assert client.post("/api/segments/S09/audio", headers=h("rep1-token"),
                       json={"ready": False}).status_code == 409
    # 迟交稿只归档，不改开播快照
    snap = [f for f in state(client)["facts"] if f["segment_id"] == "S09"][0]["script_snapshot"]
    r = client.post("/api/segments/S09/script", headers=h("rep1-token"),
                    json={"content": "打断期间迟交的稿子"})
    assert r.status_code == 200
    fact = [f for f in state(client)["facts"] if f["segment_id"] == "S09"][0]
    assert fact["script_snapshot"] == snap
