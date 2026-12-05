"""补传窗混合批推送：整批原子口径（唯一听法）。

口径约定（本拍只落这一侧，不提供逐笔提交切换）：
- 一次“推送补传”以补传辰(chen)立批，批次范围 = 该端当前全部 status='待补' 行，
  按 seq,id 排序。
- 失败判定完全确定性、可稳定复现：载荷命中 FAIL_MARKERS 中任一标记的行判为云端失败；
  其余全部成功。无随机、无时间相关判定。
- 整批原子：只要有任一笔失败，本批数据变更全部不落——
  buffer_rows 不动（残留集合与推送前指纹逐行一致）、不插任何 acks（回执增量为 0）、
  断线签积压与在线语境保持推送前；仅把该补传辰的批次结论（整批回滚）写入
  replay_batches 与事件，作为可冷加载、可切端复读的验收凭据。
- 全部成功才收口：逐行置 '已发' 并写回执（回执带同一补传辰），随后清该端断线签
  积压/断线起时并置在线。空批（无待补）记 outcome='empty'，做对照空补。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException

from app.services.common import now

#: 确定性云端失败标记：载荷包含任一子串即判该笔可失败。
#: 验收造数用「补传失败」打头的载荷即可稳定标出预计失败子集；
#: 裸「失败」同样命中，便于外部对拍脚本用最自然的坏点措辞造混合批。
FAIL_MARKERS = ("补传失败", "失败", "云拒", "REPLAY_FAIL", "坏帧")

REPLAY_MODE = "atomic"  # 整批原子；全应用唯一补传提交口径，再推不翻听


def new_chen() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"CHEN-{stamp}-{uuid.uuid4().hex[:6]}"


def fingerprint(rows) -> str:
    """待补集合指纹：按 id 排序的 id:seq 规范串取 sha1 前 12 位。"""
    ordered = sorted(rows, key=lambda r: r["id"])
    canon = "|".join(f"{r['id']}:{r['seq']}" for r in ordered)
    return hashlib.sha1(canon.encode("utf-8")).hexdigest()[:12]


def classify(row: sqlite3.Row) -> tuple[bool, str]:
    """返回 (是否成功, 原因)。纯函数、确定性。"""
    payload = row["payload"] or ""
    for marker in FAIL_MARKERS:
        if marker in payload:
            return False, f"云端拒推(命中失败标记:{marker})"
    return True, "云端接收"


def _device_backlog(conn: sqlite3.Connection, device_id: int) -> int:
    row = conn.execute(
        "SELECT COALESCE(pending,0) AS c FROM disconnects WHERE device_id=?",
        (device_id,),
    ).fetchone()
    return int(row["c"] or 0) if row else 0


def _device_ack_count(conn: sqlite3.Connection, device_id: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM acks WHERE device_id=?", (device_id,)
    ).fetchone()
    return int(row["c"] or 0)


def _pending_rows(conn: sqlite3.Connection, device_id: int):
    return conn.execute(
        "SELECT * FROM buffer_rows WHERE device_id=? AND status='待补' ORDER BY seq, id",
        (device_id,),
    ).fetchall()


def _batch_row_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    for key in ("success_seqs", "failed_seqs", "failed_detail"):
        try:
            d[key + "_list"] = json.loads(d.get(key) or "[]")
        except (ValueError, TypeError):
            d[key + "_list"] = []
    return d


def list_batches(conn: sqlite3.Connection, device_id: int | None = None, limit: int = 50):
    if device_id is None:
        rows = conn.execute(
            "SELECT b.*, d.name AS device_name FROM replay_batches b "
            "JOIN devices d ON d.id=b.device_id ORDER BY b.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT b.*, d.name AS device_name FROM replay_batches b "
            "JOIN devices d ON d.id=b.device_id WHERE b.device_id=? "
            "ORDER BY b.id DESC LIMIT ?",
            (device_id, limit),
        ).fetchall()
    return [_batch_row_dict(r) for r in rows]


def window_fingerprint(conn: sqlite3.Connection) -> dict:
    """补传窗全局与分端指纹，供两帧/切端对拍。"""
    rows = conn.execute(
        "SELECT b.id, b.seq, b.device_id, d.name AS device_name "
        "FROM buffer_rows b JOIN devices d ON d.id=b.device_id "
        "WHERE b.status='待补' ORDER BY b.id"
    ).fetchall()
    by_device: dict[int, dict] = {}
    for r in conn.execute("SELECT id, name FROM devices ORDER BY id").fetchall():
        by_device[int(r["id"])] = {
            "device_id": int(r["id"]),
            "device_name": r["name"],
            "count": 0,
            "fp": fingerprint([]),
        }
    grouped: dict[int, list] = {}
    for r in rows:
        grouped.setdefault(int(r["device_id"]), []).append(r)
    for did, grp in grouped.items():
        by_device[did] = {
            "device_id": did,
            "device_name": grp[0]["device_name"],
            "count": len(grp),
            "fp": fingerprint(grp),
        }
    return {
        "fingerprint": fingerprint(rows),
        "pending_count": len(rows),
        "by_device": [by_device[k] for k in sorted(by_device)],
    }


def push_replay(conn: sqlite3.Connection, device_id: int) -> dict:
    dev = conn.execute("SELECT id, name FROM devices WHERE id=?", (device_id,)).fetchone()
    if not dev:
        raise HTTPException(status_code=404, detail="无此端")

    rows = _pending_rows(conn, device_id)
    pre_fp = fingerprint(rows)
    pre_count = len(rows)
    backlog_before = _device_backlog(conn, device_id)
    ack_before = _device_ack_count(conn, device_id)
    chen = new_chen()
    at = now()

    evaluated = [(r, *classify(r)) for r in rows]  # (row, ok, reason)
    failed = [item for item in evaluated if not item[1]]
    succeeded = [item for item in evaluated if item[1]]
    success_seqs = [int(r["seq"]) for r, _ok, _why in succeeded]
    failed_seqs = [int(r["seq"]) for r, _ok, _why in failed]
    failed_detail = [
        {"id": int(r["id"]), "seq": int(r["seq"]), "payload": r["payload"], "reason": why}
        for r, _ok, why in failed
    ]

    # ---- 空补对照袋：无待补，不碰任何缓冲/回执，仅立空批凭据并维持上线语境 ----
    if not rows:
        conn.execute(
            "UPDATE disconnects SET pending=0, since=NULL WHERE device_id=?",
            (device_id,),
        )
        conn.execute(
            "UPDATE devices SET online='是', last_seen=? WHERE id=?",
            (at, device_id),
        )
        post_fp = fingerprint([])
        conn.execute(
            """
            INSERT INTO replay_batches(chen, device_id, mode, outcome, total, committed,
              failed_n, success_seqs, failed_seqs, failed_detail, pre_fp, post_fp,
              pre_count, post_count, backlog_before, backlog_after, ack_before, ack_after, at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                chen, device_id, REPLAY_MODE, "empty", 0, 0, 0,
                json.dumps([], ensure_ascii=False), json.dumps([], ensure_ascii=False),
                json.dumps([], ensure_ascii=False),
                pre_fp, post_fp, 0, 0,
                backlog_before, 0, ack_before, ack_before, at,
            ),
        )
        conn.execute(
            "INSERT INTO events(device_id, kind, detail, at) VALUES (?,?,?,?)",
            (device_id, "补传", f"辰={chen}|口径={REPLAY_MODE}|outcome=empty|待补=0", at),
        )
        from app.services.telem import refresh_verify

        refresh_verify(conn)
        return {
            "ok": True,
            "chen": chen,
            "device_id": device_id,
            "device_name": dev["name"],
            "mode": REPLAY_MODE,
            "outcome": "empty",
            "total": 0,
            "committed": 0,
            "sent": 0,
            "failed_n": 0,
            "success_seqs": [],
            "failed_seqs": [],
            "failed": [],
            "pre": {"count": 0, "fp": pre_fp, "ids": []},
            "post": {"count": 0, "fp": post_fp, "ids": []},
            "backlog": {"before": backlog_before, "after": 0, "delta": 0 - backlog_before},
            "acks": {"before": ack_before, "after": ack_before, "delta": 0},
            "message": "空补：该端无待补行，未推送任何批次数据",
        }

    # ---- 混合批出现任一失败：整批原子回滚到推送前 ----
    if failed:
        # 关键：此处不执行任何 buffer_rows / acks / devices / disconnects 变更。
        post_rows = _pending_rows(conn, device_id)
        post_fp = fingerprint(post_rows)
        post_count = len(post_rows)
        backlog_after = _device_backlog(conn, device_id)
        ack_after = _device_ack_count(conn, device_id)
        conn.execute(
            """
            INSERT INTO replay_batches(chen, device_id, mode, outcome, total, committed,
              failed_n, success_seqs, failed_seqs, failed_detail, pre_fp, post_fp,
              pre_count, post_count, backlog_before, backlog_after, ack_before, ack_after, at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                chen, device_id, REPLAY_MODE, "rolled_back", pre_count, 0, len(failed),
                json.dumps(success_seqs, ensure_ascii=False),
                json.dumps(failed_seqs, ensure_ascii=False),
                json.dumps(failed_detail, ensure_ascii=False),
                pre_fp, post_fp, pre_count, post_count,
                backlog_before, backlog_after, ack_before, ack_after, at,
            ),
        )
        conn.execute(
            "INSERT INTO events(device_id, kind, detail, at) VALUES (?,?,?,?)",
            (
                device_id, "补传回滚",
                f"辰={chen}|口径={REPLAY_MODE}|混合批{pre_count}笔失败{len(failed)}笔|"
                f"失败序={','.join(map(str, failed_seqs))}|整批回滚|残留={post_count}|"
                f"积压={backlog_after}|回执增量=0",
                at,
            ),
        )
        from app.services.telem import refresh_verify

        refresh_verify(conn)
        return {
            "ok": True,
            "chen": chen,
            "device_id": device_id,
            "device_name": dev["name"],
            "mode": REPLAY_MODE,
            "outcome": "rolled_back",
            "rolled_back": True,
            "total": pre_count,
            "committed": 0,
            "sent": 0,
            "failed_n": len(failed),
            "success_seqs": success_seqs,
            "failed_seqs": failed_seqs,
            "failed": failed_detail,
            "pre": {"count": pre_count, "fp": pre_fp, "ids": [int(r["id"]) for r in rows]},
            "post": {
                "count": post_count,
                "fp": post_fp,
                "ids": [int(r["id"]) for r in post_rows],
            },
            "backlog": {
                "before": backlog_before,
                "after": backlog_after,
                "delta": backlog_after - backlog_before,
            },
            "acks": {"before": ack_before, "after": ack_after, "delta": ack_after - ack_before},
            "message": (
                f"混合批 {pre_count} 笔中 {len(failed)} 笔确定性失败（序 {','.join(map(str, failed_seqs))}）："
                "按整批原子口径全部回滚，待补残留、积压、回执均与推送前一致"
            ),
        }

    # ---- 全部可成功：整批收口，逐行落已发 + 回执（同辰），再清断线语境 ----
    for r, _ok, _why in succeeded:
        cur = conn.execute(
            "UPDATE buffer_rows SET status='已发' WHERE id=? AND status='待补'",
            (r["id"],),
        )
        if cur.rowcount != 1:  # 并发/状态漂移保护：绝不让半批静默落账
            raise RuntimeError(f"补传行 {r['id']} 状态漂移，整批中止")
        conn.execute(
            "INSERT INTO acks(device_id, seq, cloud_ref, chen, at) VALUES (?,?,?,?,?)",
            (r["device_id"], r["seq"], f"补传-{r['seq']}", chen, at),
        )
    conn.execute(
        "UPDATE disconnects SET pending=0, since=NULL WHERE device_id=?",
        (device_id,),
    )
    conn.execute(
        "UPDATE devices SET online='是', last_seen=? WHERE id=?",
        (at, device_id),
    )
    post_rows = _pending_rows(conn, device_id)
    post_fp = fingerprint(post_rows)
    post_count = len(post_rows)
    backlog_after = _device_backlog(conn, device_id)
    ack_after = _device_ack_count(conn, device_id)
    conn.execute(
        """
        INSERT INTO replay_batches(chen, device_id, mode, outcome, total, committed,
          failed_n, success_seqs, failed_seqs, failed_detail, pre_fp, post_fp,
          pre_count, post_count, backlog_before, backlog_after, ack_before, ack_after, at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            chen, device_id, REPLAY_MODE, "committed", pre_count, pre_count, 0,
            json.dumps(success_seqs, ensure_ascii=False), json.dumps([], ensure_ascii=False),
            json.dumps([], ensure_ascii=False),
            pre_fp, post_fp, pre_count, post_count,
            backlog_before, backlog_after, ack_before, ack_after, at,
        ),
    )
    conn.execute(
        "INSERT INTO events(device_id, kind, detail, at) VALUES (?,?,?,?)",
        (
            device_id, "补传",
            f"辰={chen}|口径={REPLAY_MODE}|outcome=committed|sent={pre_count}|window_keep",
            at,
        ),
    )
    from app.services.telem import refresh_verify

    refresh_verify(conn)
    return {
        "ok": True,
        "chen": chen,
        "device_id": device_id,
        "device_name": dev["name"],
        "mode": REPLAY_MODE,
        "outcome": "committed",
        "total": pre_count,
        "committed": pre_count,
        "sent": pre_count,
        "failed_n": 0,
        "success_seqs": success_seqs,
        "failed_seqs": [],
        "failed": [],
        "pre": {"count": pre_count, "fp": pre_fp, "ids": [int(r["id"]) for r in rows]},
        "post": {"count": post_count, "fp": post_fp, "ids": []},
        "backlog": {
            "before": backlog_before,
            "after": backlog_after,
            "delta": backlog_after - backlog_before,
        },
        "acks": {"before": ack_before, "after": ack_after, "delta": ack_after - ack_before},
        "message": f"整批 {pre_count} 笔全部成功并收口：待补清零，回执 +{pre_count}",
    }
