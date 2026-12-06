"""应急插播：通知拟稿/签发/撤销/更正、2-of-3 值班会签执行、共享音源控制端。

实现选择（任务要求二选一）：同一三人值班组任意两人对同一签发命令及开播动作
共同同意后提交（双人会签协议）。不实现主备租约方案。

共享控制端（本模块 + station_intervals 唯一索引）职责：
  - 保证每台同一时刻只有一个实际音源（节目 / 应急命令）；
  - 拒绝过期（生效区间外、已撤销、已被更正替代）或重复生效（幂等同意、重复批准）的动作；
  - 提供查询当前命令与实际来源的端点，回复未知时先查再用同一同意号重试，不换号叠播。
"""

from __future__ import annotations

import hashlib
import json
import time

from fastapi import APIRouter, Depends, HTTPException

from .db import (
    HARD_POINT_SEC, PROGRAM_ID, add_todo, bump_version, clock_now, connect, log_event,
    write_tx,
)
from .models import (
    ConsentIn, CorrectionIn, NoticeIn, RevokeIn, current_user, require,
)
from .recovery import fmt, fmt_mmss
from .serialize import current_airing, load_segment

QUORUM = 2                     # 双人会签：任意两名值班员共同同意
ONLINE_WINDOW_MS = 20_000      # 值班员在线判定窗口（实时心跳）
DUTY_OFFICERS = ("duty-1", "duty-2", "duty-3")

COMMAND_STATUS_LABEL = {
    "signed": "已签发待执行",
    "executing": "插播中",
    "completed": "已完成",
    "revoked": "已撤销",
    "superseded": "已被更正替代",
    "expired": "已过生效区间",
}

NOTICE_STATUS_LABEL = {
    "draft": "草稿（未签发）",
    "signed": "已签发",
    "revoked": "已撤销",
    "superseded": "已被更正替代",
}

END_REASON_LABEL = {
    "stop": "会签停播",
    "revoked": "签发撤销",
    "max_air": "超过最长连续播报时长自动切回",
    "superseded": "被更正命令替代",
}

router = APIRouter(prefix="/api/emergency", tags=["emergency"])


# ------------------------------------------------------------------ helpers
def body_hash(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def next_id(conn, table: str, prefix: str) -> str:
    row = conn.execute(f"SELECT id FROM {table} ORDER BY id DESC LIMIT 1").fetchone()
    n = int(row["id"].split("-")[1]) + 1 if row else 1
    return f"{prefix}-{n:03d}"


def load_notice(row) -> dict:
    d = dict(row)
    d["station_ids"] = json.loads(d.pop("stations_json") or "[]")
    return d


def load_command(row) -> dict:
    d = dict(row)
    d["station_ids"] = json.loads(d.pop("stations_json") or "[]")
    return d


def get_notice(conn, nid: str) -> dict | None:
    row = conn.execute("SELECT * FROM emergency_notices WHERE id=?", (nid,)).fetchone()
    return load_notice(row) if row else None


def get_command(conn, cid: str) -> dict | None:
    row = conn.execute("SELECT * FROM emergency_commands WHERE id=?", (cid,)).fetchone()
    return load_command(row) if row else None


def command_of_notice(conn, nid: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM emergency_commands WHERE notice_id=? ORDER BY signed_at_sec DESC LIMIT 1",
        (nid,),
    ).fetchone()
    return load_command(row) if row else None


def executing_command(conn) -> dict | None:
    row = conn.execute(
        "SELECT * FROM emergency_commands WHERE status='executing' ORDER BY started_at_sec DESC LIMIT 1"
    ).fetchone()
    return load_command(row) if row else None


def online_officers(conn) -> list[dict]:
    cutoff = int(time.time() * 1000) - ONLINE_WINDOW_MS
    rows = conn.execute(
        "SELECT id,name,last_seen_ms FROM users WHERE role='duty' ORDER BY id"
    ).fetchall()
    return [
        {"id": r["id"], "name": r["name"], "last_seen_ms": r["last_seen_ms"],
         "online": bool(r["last_seen_ms"] >= cutoff)}
        for r in rows
    ]


def unresolved_interrupted(conn) -> dict | None:
    row = conn.execute(
        "SELECT * FROM segments WHERE program_id=? AND status='interrupted' AND disposition IS NULL",
        (PROGRAM_ID,),
    ).fetchone()
    return load_segment(row) if row else None


# ------------------------------------------------------------------ execution
def execute_start(conn, cmd: dict, now: float, actors: list[str]):
    """开播动作生效：打断在播段、逐台切入应急来源。调用方须持写事务并完成校验。"""
    airing = current_airing(conn)
    if airing:
        fact = conn.execute(
            "SELECT * FROM facts WHERE segment_id=? AND actual_end_sec IS NULL ORDER BY id DESC",
            (airing["id"],),
        ).fetchone()
        # 段可能曾被续播：已消耗时长 = 上次续接起点 + 本轮已播
        offset = 0.0
        if fact:
            offset = float(fact["resumed_from_sec"] or 0.0) + max(
                0.0, now - float(fact["actual_start_sec"]))
        if fact:
            conn.execute(
                "UPDATE facts SET actual_end_sec=?, interrupted=1, stopped_by='emergency', note=?"
                " WHERE id=?",
                (now, f"被应急命令 {cmd['id']} 打断", fact["id"]),
            )
        conn.execute(
            "UPDATE segments SET status='interrupted', interrupted_offset_sec=?,"
            " resume_offset_sec=NULL, resume_note=NULL, resume_by=NULL WHERE id=?",
            (offset, airing["id"]),
        )
        log_event(
            conn, now, None, "segment_interrupted",
            f"「{airing['title']}」在 {fmt_mmss(offset)} 处被应急插播 {cmd['id']} 打断，"
            "待插播结束后按段类型安排续接",
            airing["id"],
        )
        if airing["resume_class"] == "talk":
            add_todo(conn, now, f"「{airing['title']}」被应急插播打断，请主持人确认续接位置",
                     airing["id"], "host-1")
        elif airing["resume_class"] == "prerecorded":
            add_todo(conn, now, f"「{airing['title']}」被应急插播打断，请制片人选择安全起点重播",
                     airing["id"], "prod-1")
        else:
            add_todo(conn, now, f"「{airing['title']}」被应急插播打断，注意硬点是否错过",
                     airing["id"], "prod-1")
    for stid in cmd["station_ids"]:
        conn.execute(
            "INSERT INTO station_intervals (station_id,command_id,start_sec) VALUES (?,?,?)",
            (stid, cmd["id"], now),
        )
    conn.execute(
        "UPDATE emergency_commands SET status='executing', started_at_sec=? WHERE id=?",
        (now, cmd["id"]),
    )
    conn.execute(
        "INSERT INTO emergency_actions (command_id,type,at_sec,actors_json) VALUES (?,?,?,?)",
        (cmd["id"], "start", now, json.dumps(actors, ensure_ascii=False)),
    )
    log_event(
        conn, now, None, "emergency_start",
        f"应急命令 {cmd['id']} 经 {len(actors)} 名值班员会签开播：区域「{cmd['region']}」，"
        f"适用 {len(cmd['station_ids'])} 台，最长连续播报 {fmt_mmss(cmd['max_air_sec'])}",
        detail=json.dumps({"actors": actors, "stations": cmd["station_ids"]}, ensure_ascii=False),
    )
    add_todo(conn, now, f"应急插播 {cmd['id']} 进行中：结束后安排被打断内容续接或登记缺播",
             None, "prod-1")


def end_command(conn, cmd: dict, now: float, actors: list[str], reason: str, final_status: str):
    """结束插播：逐台切回节目来源。调用方须持写事务。"""
    conn.execute(
        "UPDATE station_intervals SET end_sec=?, end_reason=? WHERE command_id=? AND end_sec IS NULL",
        (now, reason, cmd["id"]),
    )
    conn.execute(
        "UPDATE emergency_commands SET status=?, ended_at_sec=?, end_reason=? WHERE id=?",
        (final_status, now, reason, cmd["id"]),
    )
    conn.execute(
        "INSERT INTO emergency_actions (command_id,type,at_sec,actors_json) VALUES (?,?,?,?)",
        (cmd["id"], reason if reason in ("stop",) else f"end_{reason}", now,
         json.dumps(actors, ensure_ascii=False)),
    )
    label = END_REASON_LABEL.get(reason, reason)
    log_event(conn, now, None, "emergency_stop",
              f"应急命令 {cmd['id']} 结束插播（{label}），各台切回节目来源")
    intr = unresolved_interrupted(conn)
    if intr:
        add_todo(conn, now,
                 f"插播结束：被打断的「{intr['title']}」待安排续接或登记不再续播",
                 intr["id"], "prod-1")


def sweep(conn):
    """时间驱动的状态迁移；调用方须持写事务。

    - 插播超过最长连续播报时长 → 自动切回；
    - 已签发命令超过生效区间末尾 → 置为过期，不得再开播（权限不过期复活）；
    - 越过 12:12 硬点仍未播的硬点段 → 登记缺播，不自动补播。
    """
    now, _ = clock_now(conn)
    for row in conn.execute(
        "SELECT * FROM emergency_commands WHERE status='executing'"
    ).fetchall():
        cmd = load_command(row)
        if cmd["started_at_sec"] is not None and now > cmd["started_at_sec"] + cmd["max_air_sec"]:
            end_command(conn, cmd, now, ["系统"], "max_air", "completed")
            log_event(conn, now, None, "emergency_auto_stop",
                      f"应急命令 {cmd['id']} 已连续播报超过 {fmt_mmss(cmd['max_air_sec'])}，"
                      "共享控制端自动切回节目来源")
    for row in conn.execute(
        "SELECT * FROM emergency_commands WHERE status='signed'"
    ).fetchall():
        cmd = load_command(row)
        if now > cmd["valid_to_sec"]:
            conn.execute("UPDATE emergency_commands SET status='expired' WHERE id=?", (cmd["id"],))
            log_event(conn, now, None, "emergency_expired",
                      f"应急命令 {cmd['id']} 已过生效区间末尾 {fmt(cmd['valid_to_sec'])}，"
                      "置为过期，既有同意随之失效，不得再开播")
    if now > HARD_POINT_SEC:
        for seg in conn.execute(
            "SELECT * FROM segments WHERE program_id=? AND resume_class='hardpoint'"
            " AND status IN ('planned','interrupted')",
            (PROGRAM_ID,),
        ).fetchall():
            conn.execute(
                "UPDATE segments SET status='missed', disposition='missed',"
                " unplayed_reason=? WHERE id=?",
                (f"超过 12:12 硬点（当前 {fmt(now)}）仍未播出，登记缺播，不自动补播", seg["id"]),
            )
            log_event(conn, now, None, "segment_missed",
                      f"「{seg['title']}」错过 12:12 硬点，登记缺播", seg["id"])
            add_todo(conn, now, f"「{seg['title']}」硬点缺播已登记，制片人确认后续安排",
                     seg["id"], "prod-1")


def sweep_if_needed(conn):
    """读路径上的轻量 sweep：先探测，确有需要再开写事务。"""
    now, _ = clock_now(conn)
    need = False
    if now > HARD_POINT_SEC:
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM segments WHERE program_id=? AND resume_class='hardpoint'"
            " AND status IN ('planned','interrupted')", (PROGRAM_ID,),
        ).fetchone()["n"]
        need = need or n > 0
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM emergency_commands WHERE"
        " (status='executing' AND ? > started_at_sec + max_air_sec)"
        " OR (status='signed' AND ? > valid_to_sec)",
        (now, now),
    ).fetchone()
    need = need or row["n"] > 0
    if not need:
        return
    with write_tx(conn):
        sweep(conn)
        bump_version(conn)


# ------------------------------------------------------------------ views
def consent_rows(conn, command_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM emergency_consents WHERE command_id=? ORDER BY created_ms", (command_id,)
    ).fetchall()
    return [dict(r) for r in rows]


def executability(conn, cmd: dict, now: float, officers: list[dict]) -> dict:
    """明确不可执行的原因列表；无人有权操作或材料未齐时逐条说明。"""
    reasons: list[str] = []
    status = cmd["status"]
    label = COMMAND_STATUS_LABEL.get(status, status)
    if status == "signed":
        if now < cmd["valid_from_sec"]:
            reasons.append(f"未到生效区间起点 {fmt(cmd['valid_from_sec'])}")
        if now > cmd["valid_to_sec"]:
            reasons.append(f"已过生效区间末尾 {fmt(cmd['valid_to_sec'])}")
        other = executing_command(conn)
        if other and other["id"] != cmd["id"]:
            reasons.append(f"已有应急命令 {other['id']} 在插播中，共享控制端只保留一路实际音源")
    elif status != "executing":
        reasons.append(f"命令状态为「{label}」，不得开播")
    online = [o for o in officers if o["online"]]
    if len(online) < QUORUM:
        reasons.append(
            f"在线值班员不足 {QUORUM} 人（当前 {len(online)} 人在线），无法会签，不可执行；"
            "不承诺任意故障下都必达"
        )
    return {"ok": not reasons, "reasons": reasons}


def command_view(conn, cmd: dict, now: float, officers: list[dict]) -> dict:
    consents = consent_rows(conn, cmd["id"])
    start_consents = [c for c in consents if c["intent"] == "start"]
    stop_consents = [c for c in consents if c["intent"] == "stop"]
    view = {
        **{k: cmd[k] for k in (
            "id", "notice_id", "region", "body", "station_ids", "valid_from_sec",
            "valid_to_sec", "max_air_sec", "body_hash", "status", "signed_by",
            "signed_at_sec", "supersedes_command_id", "superseded_by_command_id",
            "correction_note", "started_at_sec", "ended_at_sec", "end_reason",
            "revoked_reason",
        )},
        "status_label": COMMAND_STATUS_LABEL.get(cmd["status"], cmd["status"]),
        "end_reason_label": END_REASON_LABEL.get(cmd["end_reason"]) if cmd["end_reason"] else None,
        "consents": [
            {"intent": c["intent"], "officer_id": c["officer_id"],
             "officer_name": c["officer_name"], "at_sec": c["at_sec"],
             "created_ms": c["created_ms"], "consent_id": c["id"]}
            for c in consents
        ],
        "quorum": {
            "need": QUORUM,
            "start": len({c["officer_id"] for c in start_consents}),
            "stop": len({c["officer_id"] for c in stop_consents}),
        },
        "executability": executability(conn, cmd, now, officers),
    }
    if cmd["status"] == "executing" and cmd["started_at_sec"] is not None:
        elapsed = max(0.0, now - cmd["started_at_sec"])
        view["elapsed_air_sec"] = elapsed
        view["remaining_air_sec"] = max(0.0, cmd["max_air_sec"] - elapsed)
    signer = conn.execute("SELECT name FROM users WHERE id=?", (cmd["signed_by"],)).fetchone()
    view["signed_by_name"] = signer["name"] if signer else cmd["signed_by"]
    return view


def notice_view(conn, notice: dict, user_names: dict[str, str]) -> dict:
    cmd = command_of_notice(conn, notice["id"])
    return {
        **{k: notice[k] for k in (
            "id", "region", "body", "station_ids", "valid_from_sec", "valid_to_sec",
            "max_air_sec", "version", "status", "created_by", "created_at_sec",
            "signed_by", "signed_at_sec", "supersedes_notice_id",
            "superseded_by_notice_id", "correction_note", "revoked_reason",
        )},
        "status_label": NOTICE_STATUS_LABEL.get(notice["status"], notice["status"]),
        "created_by_name": user_names.get(notice["created_by"], notice["created_by"]),
        "signed_by_name": user_names.get(notice["signed_by"], notice["signed_by"])
        if notice["signed_by"] else None,
        "command_id": cmd["id"] if cmd else None,
        "executable_note": None if notice["status"] != "draft"
        else "未签发，不得开播；签发后正文不可改",
    }


def emergency_state(conn) -> dict:
    now, _ = clock_now(conn)
    officers = online_officers(conn)
    user_names = {r["id"]: r["name"] for r in conn.execute("SELECT id,name FROM users")}
    notices = [notice_view(conn, load_notice(r), user_names) for r in conn.execute(
        "SELECT * FROM emergency_notices ORDER BY created_at_sec, id"
    )]
    commands = [command_view(conn, load_command(r), now, officers) for r in conn.execute(
        "SELECT * FROM emergency_commands ORDER BY signed_at_sec, id"
    )]
    stations = []
    open_rows = {
        r["station_id"]: r for r in conn.execute(
            "SELECT * FROM station_intervals WHERE end_sec IS NULL"
        )
    }
    for r in conn.execute("SELECT * FROM stations ORDER BY id"):
        op = open_rows.get(r["id"])
        stations.append({
            "id": r["id"], "name": r["name"], "freq": r["freq"],
            "source": "emergency" if op else "program",
            "command_id": op["command_id"] if op else None,
            "since_sec": op["start_sec"] if op else None,
        })
    intervals = []
    for r in conn.execute(
        "SELECT i.*, s.name AS station_name, s.freq AS station_freq FROM station_intervals i"
        " JOIN stations s ON s.id=i.station_id ORDER BY i.id DESC LIMIT 60"
    ):
        d = dict(r)
        d["end_reason_label"] = END_REASON_LABEL.get(d["end_reason"]) if d["end_reason"] else None
        intervals.append(d)
    actions = []
    for r in conn.execute(
        "SELECT * FROM emergency_actions ORDER BY id DESC LIMIT 40"
    ):
        d = dict(r)
        d["actors"] = json.loads(d.pop("actors_json") or "[]")
        actions.append(d)
    executing = executing_command(conn)
    return {
        "now_sec": now,
        "quorum": QUORUM,
        "officers": officers,
        "online_officer_count": len([o for o in officers if o["online"]]),
        "stations": stations,
        "notices": notices,
        "commands": commands,
        "intervals": intervals,
        "actions": actions,
        "executing_command_id": executing["id"] if executing else None,
        "interrupted_segment_id": (unresolved_interrupted(conn) or {}).get("id"),
    }


# ------------------------------------------------------------------ endpoints
@router.get("/control")
def control_state(user=Depends(current_user)):
    """共享控制端查询：当前命令与各台实际来源。回复未知时先查这里再重试。"""
    conn = connect()
    try:
        sweep_if_needed(conn)
        state = emergency_state(conn)
        return {
            "now_sec": state["now_sec"],
            "executing_command_id": state["executing_command_id"],
            "stations": state["stations"],
            "online_officer_count": state["online_officer_count"],
            "quorum": state["quorum"],
        }
    finally:
        conn.close()


@router.get("/consents/{consent_id}")
def consent_lookup(consent_id: str, user=Depends(current_user)):
    """按同意号查询：提交回复未知时先查，确认是否已生效，再用同一同意号重试。"""
    conn = connect()
    try:
        row = conn.execute(
            "SELECT * FROM emergency_consents WHERE id=?", (consent_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "同意号不存在，可用同一同意号重新提交")
        cmd = get_command(conn, row["command_id"])
        return {
            "consent": dict(row),
            "command_status": cmd["status"] if cmd else None,
            "command_id": row["command_id"],
        }
    finally:
        conn.close()


@router.post("/notices")
def create_notice(body: NoticeIn, user=Depends(require("editor"))):
    conn = connect()
    try:
        with write_tx(conn):
            now, _ = clock_now(conn)
            _validate_notice(conn, body)
            nid = next_id(conn, "emergency_notices", "EN")
            conn.execute(
                """INSERT INTO emergency_notices (id,region,body,stations_json,valid_from_sec,
                valid_to_sec,max_air_sec,status,created_by,created_at_sec)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (nid, body.region, body.body, json.dumps(body.station_ids, ensure_ascii=False),
                 body.valid_from_sec, body.valid_to_sec, body.max_air_sec, "draft",
                 user["id"], now),
            )
            log_event(conn, now, user, "emergency_draft",
                      f"应急编辑草拟通知 {nid}（{body.region}，虚构文本），适用 "
                      f"{len(body.station_ids)} 台，待签发；未签发不得开播")
            bump_version(conn)
            return {"ok": True, "notice_id": nid}
    finally:
        conn.close()


@router.put("/notices/{nid}")
def edit_notice(nid: str, body: NoticeIn, user=Depends(require("editor"))):
    conn = connect()
    try:
        with write_tx(conn):
            now, _ = clock_now(conn)
            notice = get_notice(conn, nid)
            if not notice:
                raise HTTPException(404, "通知不存在")
            if notice["status"] != "draft":
                raise HTTPException(
                    409, "已签发通知正文不可改；如需修改请办理更正并重新签发，"
                    "不能改几个字仍沿旧签发")
            _validate_notice(conn, body)
            conn.execute(
                """UPDATE emergency_notices SET region=?, body=?, stations_json=?,
                valid_from_sec=?, valid_to_sec=?, max_air_sec=?, version=version+1 WHERE id=?""",
                (body.region, body.body, json.dumps(body.station_ids, ensure_ascii=False),
                 body.valid_from_sec, body.valid_to_sec, body.max_air_sec, nid),
            )
            log_event(conn, now, user, "emergency_draft",
                      f"应急编辑修改草稿 {nid}（第 {notice['version'] + 1} 版），仍需签发后生效")
            bump_version(conn)
            return {"ok": True}
    finally:
        conn.close()


@router.post("/notices/{nid}/corrections")
def create_correction(nid: str, body: CorrectionIn, user=Depends(require("editor"))):
    """对已签发通知办理更正：生成引用被替代通知的新草稿，需重新审核签发。"""
    conn = connect()
    try:
        with write_tx(conn):
            now, _ = clock_now(conn)
            src = get_notice(conn, nid)
            if not src:
                raise HTTPException(404, "通知不存在")
            if src["status"] == "draft":
                raise HTTPException(409, "通知尚未签发，直接编辑草稿即可，无需更正")
            if src["status"] != "signed":
                raise HTTPException(409, "该通知已被更正替代或撤销，请基于最新版本办理更正")
            src_cmd = command_of_notice(conn, nid)
            if not src_cmd:
                raise HTTPException(409, "该通知没有已签发命令，无需更正")
            station_ids = body.station_ids if body.station_ids else src["station_ids"]
            valid_from = body.valid_from_sec if body.valid_from_sec is not None else src["valid_from_sec"]
            valid_to = body.valid_to_sec if body.valid_to_sec is not None else src["valid_to_sec"]
            max_air = body.max_air_sec if body.max_air_sec is not None else src["max_air_sec"]
            _validate_values(conn, src["region"], body.body, station_ids, valid_from, valid_to, max_air)
            nid_new = next_id(conn, "emergency_notices", "EN")
            conn.execute(
                """INSERT INTO emergency_notices (id,region,body,stations_json,valid_from_sec,
                valid_to_sec,max_air_sec,status,created_by,created_at_sec,supersedes_notice_id,
                correction_note)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (nid_new, src["region"], body.body, json.dumps(station_ids, ensure_ascii=False),
                 valid_from, valid_to, max_air, "draft", user["id"], now, nid,
                 body.correction_note),
            )
            log_event(conn, now, user, "emergency_correction_draft",
                      f"应急编辑对 {nid} 办理更正，生成草稿 {nid_new}（引用被替代通知，"
                      f"需重新签发）：{body.correction_note}")
            add_todo(conn, now, f"更正草稿 {nid_new}（替代 {nid}）待签发员审核签发",
                     None, "sign-1")
            bump_version(conn)
            return {"ok": True, "notice_id": nid_new}
    finally:
        conn.close()


@router.post("/notices/{nid}/sign")
def sign_notice(nid: str, user=Depends(require("signatory"))):
    conn = connect()
    try:
        with write_tx(conn):
            sweep(conn)
            now, _ = clock_now(conn)
            notice = get_notice(conn, nid)
            if not notice:
                raise HTTPException(404, "通知不存在")
            if notice["status"] != "draft":
                raise HTTPException(409, "只有草稿可签发；已签发通知内容不可改，如需修改请办理更正")
            if notice["created_by"] == user["id"]:
                raise HTTPException(409, "拟稿与签发须为两人，不能单人重复批准")
            _validate_values(conn, notice["region"], notice["body"], notice["station_ids"],
                             notice["valid_from_sec"], notice["valid_to_sec"],
                             notice["max_air_sec"])
            cid = next_id(conn, "emergency_commands", "EC")
            supersedes_cmd = None
            src_notice = None
            src_cmd = None
            if notice["supersedes_notice_id"]:
                src_notice = get_notice(conn, notice["supersedes_notice_id"])
                if not src_notice or src_notice["status"] != "signed":
                    raise HTTPException(
                        409, "被替代通知已失效（可能已被其他更正替代），请基于最新版本重新办理更正")
                src_cmd = command_of_notice(conn, src_notice["id"])
                supersedes_cmd = src_cmd["id"] if src_cmd else None
            conn.execute(
                """INSERT INTO emergency_commands (id,notice_id,region,body,stations_json,
                valid_from_sec,valid_to_sec,max_air_sec,body_hash,status,signed_by,signed_at_sec,
                supersedes_command_id,correction_note)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cid, nid, notice["region"], notice["body"],
                 json.dumps(notice["station_ids"], ensure_ascii=False),
                 notice["valid_from_sec"], notice["valid_to_sec"], notice["max_air_sec"],
                 body_hash(notice["body"]), "signed", user["id"], now,
                 supersedes_cmd, notice["correction_note"]),
            )
            conn.execute(
                "UPDATE emergency_notices SET status='signed', signed_by=?, signed_at_sec=? WHERE id=?",
                (user["id"], now, nid),
            )
            log_event(conn, now, user, "emergency_signed",
                      f"签发员签发通知 {nid}，生成不可改正文的命令 {cid}"
                      f"（正文指纹 {body_hash(notice['body'])}，生效 "
                      f"{fmt(notice['valid_from_sec'])}–{fmt(notice['valid_to_sec'])}，"
                      f"最长连续播报 {fmt_mmss(notice['max_air_sec'])}）")
            if src_cmd:
                # 停止尚未播的旧内容；已播错误只追加公开更正标记，不改写记录
                if src_cmd["status"] == "executing":
                    end_command(conn, src_cmd, now, [user["name"]], "superseded", "superseded")
                elif src_cmd["status"] == "signed":
                    conn.execute(
                        "UPDATE emergency_commands SET status='superseded' WHERE id=?",
                        (src_cmd["id"],))
                else:
                    conn.execute(
                        "UPDATE emergency_commands SET superseded_by_command_id=? WHERE id=?",
                        (cid, src_cmd["id"]),
                    )
                conn.execute(
                    "UPDATE emergency_commands SET superseded_by_command_id=? WHERE id=? AND status='superseded'",
                    (cid, src_cmd["id"]),
                )
                conn.execute(
                    "UPDATE station_intervals SET corrected_by=? WHERE command_id=?",
                    (cid, src_cmd["id"]),
                )
                conn.execute(
                    "UPDATE emergency_notices SET status='superseded', superseded_by_notice_id=?"
                    " WHERE id=?",
                    (nid, src_notice["id"]),
                )
                log_event(conn, now, user, "emergency_superseded",
                          f"命令 {src_cmd['id']} 被更正命令 {cid} 替代：未播旧内容停止，"
                          "已播区间追加公开更正标记，记录保持原样")
            bump_version(conn)
            return {"ok": True, "command_id": cid, "body_hash": body_hash(notice["body"])}
    finally:
        conn.close()


@router.post("/commands/{cid}/revoke")
def revoke_command(cid: str, body: RevokeIn, user=Depends(require("signatory"))):
    conn = connect()
    try:
        with write_tx(conn):
            sweep(conn)
            now, _ = clock_now(conn)
            cmd = get_command(conn, cid)
            if not cmd:
                raise HTTPException(404, "命令不存在")
            if cmd["status"] == "executing":
                end_command(conn, cmd, now, [user["name"]], "revoked", "revoked")
            elif cmd["status"] == "signed":
                conn.execute(
                    "UPDATE emergency_commands SET status='revoked', revoked_reason=? WHERE id=?",
                    (body.reason, cid),
                )
            else:
                raise HTTPException(
                    409, f"命令状态为「{COMMAND_STATUS_LABEL.get(cmd['status'])}」，无需撤销")
            conn.execute(
                "UPDATE emergency_commands SET revoked_reason=? WHERE id=?", (body.reason, cid))
            conn.execute(
                "UPDATE emergency_notices SET status='revoked', revoked_reason=? WHERE id=?",
                (body.reason, cmd["notice_id"]),
            )
            log_event(conn, now, user, "emergency_revoked",
                      f"签发员撤销应急命令 {cid}：{body.reason}；已撤销通知不得开播")
            bump_version(conn)
            return {"ok": True}
    finally:
        conn.close()


@router.post("/commands/{cid}/consents")
def consent(cid: str, body: ConsentIn, user=Depends(require("duty"))):
    """值班员同意（开播/停播）。同一命令同一意图集齐任意两名值班员即生效。

    幂等：同意号已存在时直接返回原记录，不产生副作用；回复未知时先查再按原号重试。
    """
    conn = connect()
    try:
        with write_tx(conn):
            sweep(conn)
            now, _ = clock_now(conn)
            existing = conn.execute(
                "SELECT * FROM emergency_consents WHERE id=?", (body.consent_id,)
            ).fetchone()
            if existing:
                return {"ok": True, "deduplicated": True,
                        "consent": dict(existing), "command_id": existing["command_id"]}
            cmd = get_command(conn, cid)
            if not cmd:
                raise HTTPException(404, "命令不存在（通知未签发时没有可执行命令）")
            if body.intent == "start":
                if cmd["status"] != "signed":
                    raise HTTPException(
                        409, f"命令状态为「{COMMAND_STATUS_LABEL.get(cmd['status'])}」，"
                        "开播同意不再受理；过期或迟到的同意不能复活权限")
                if now < cmd["valid_from_sec"] or now > cmd["valid_to_sec"]:
                    raise HTTPException(
                        409, f"当前 {fmt(now)} 不在命令生效区间 "
                        f"{fmt(cmd['valid_from_sec'])}–{fmt(cmd['valid_to_sec'])} 内，不得开播")
                other = executing_command(conn)
                if other:
                    raise HTTPException(
                        409, f"已有应急命令 {other['id']} 在插播中，共享控制端只保留一路实际音源")
            else:
                if cmd["status"] != "executing":
                    raise HTTPException(409, "命令不在插播中，停播同意不受理")
            if body.body_hash != cmd["body_hash"]:
                raise HTTPException(
                    409, "同意针对的正文与命令正文指纹不一致，不计入会签；"
                    "对另一正文的同意不能用于本命令")
            dup = conn.execute(
                "SELECT id FROM emergency_consents WHERE command_id=? AND intent=? AND officer_id=?",
                (cid, body.intent, user["id"]),
            ).fetchone()
            if dup:
                raise HTTPException(
                    409, "同一值班员不能重复批准同一意图，会签须为两名不同值班员")
            conn.execute(
                """INSERT INTO emergency_consents (id,command_id,intent,body_hash,officer_id,
                officer_name,at_sec,created_ms) VALUES (?,?,?,?,?,?,?,?)""",
                (body.consent_id, cid, body.intent, cmd["body_hash"], user["id"], user["name"],
                 now, int(time.time() * 1000)),
            )
            rows = conn.execute(
                "SELECT DISTINCT officer_id, officer_name FROM emergency_consents"
                " WHERE command_id=? AND intent=? AND body_hash=?",
                (cid, body.intent, cmd["body_hash"]),
            ).fetchall()
            have = len(rows)
            executed = False
            if have >= QUORUM:
                actors = [r["officer_name"] for r in rows]
                if body.intent == "start":
                    execute_start(conn, cmd, now, actors)
                else:
                    end_command(conn, cmd, now, actors, "stop", "completed")
                executed = True
            log_event(conn, now, user, "emergency_consent",
                      f"值班员 {user['name']} 同意{'开播' if body.intent == 'start' else '停播'}"
                      f"命令 {cid}（会签 {have}/{QUORUM}）"
                      + ("，会签达成，动作生效" if executed else "，等待另一人同意"))
            bump_version(conn)
            return {"ok": True, "executed": executed,
                    "quorum": {"have": have, "need": QUORUM}, "command_id": cid}
    finally:
        conn.close()


def _validate_notice(conn, body: NoticeIn):
    _validate_values(conn, body.region, body.body, body.station_ids,
                     body.valid_from_sec, body.valid_to_sec, body.max_air_sec)


def _validate_values(conn, region, body, station_ids, valid_from, valid_to, max_air):
    known = {r["id"] for r in conn.execute("SELECT id FROM stations")}
    unknown = [s for s in station_ids if s not in known]
    if unknown:
        raise HTTPException(422, f"未知台站：{'、'.join(unknown)}")
    if not region.strip() or not body.strip():
        raise HTTPException(422, "签发材料未齐：区域与正文不能为空")
    if not station_ids:
        raise HTTPException(422, "签发材料未齐：适用台集合不能为空")
    if valid_to <= valid_from:
        raise HTTPException(422, "签发材料未齐：生效区间末尾须晚于起点")
    if max_air <= 0:
        raise HTTPException(422, "签发材料未齐：最长连续播报时长须为正数")
