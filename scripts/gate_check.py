#!/usr/bin/env python3
"""遥测脊 · 混合批补传「六门」验收脚本（stdlib  only，无需 pytest）。

按任务走法逐门对拍，所有造数都走与界面相同的公开 API：
  G-MAIN 主袋补传辰  ：甲离线 → 造 7 笔混合待补（第 4 笔载荷带确定性失败标记）
                       → 抄指纹/条数/积压/回执旁读 → 点一次推送 → 原子口径全套对拍
                       → 再推一笔不翻听
  G-EMPTY 空补15甲   ：甲在线造 15 条在缓（无待补）→ 推送为空补对照，另袋
  G-ALL   全成15乙   ：乙离线 → 15 笔普通待补 → 整批全成，回执 +15，另袋
  G-HALF  补传半15   ：甲离线 → 15 笔中第 8 笔（半程）带失败标记 → 整批回滚掐在未确认
  G-COLD  冷加载     ：主袋服务器进程杀掉、同库重启 → 残留/积压/回执/批次账口径仍齐
  G-SWITCH 切端      ：重启后先读乙语境再切回甲，甲侧混合批结论不丢

贯穿断言：
  - 唯一口径 mode=atomic，批次结果只能是 committed / rolled_back / empty 之一；
  - 原子侧 rolled_back：残留集合指纹前后逐行相等、积压差=0、回执增量=0、
    回执核不得出现成功子集回执行、断线签语境保持；
  - 全成侧 committed：待补清零、积压清零、回执按序 +N 且带同一补传辰；
  - 连续两帧 / 冷加载 / 切端后指纹一致；
  - 策略冻结保持「否」、背压「丢弃」、稀样 N=3；全程不碰半缓途/急抛钮/策略写。

用法：
  python3 scripts/gate_check.py                 # 自动建临时库、起 uvicorn、跑完即收
  GATE_PYTHON=/path/to/python python3 ...       # 指定带 fastapi/uvicorn 的解释器
  GATE_BACKEND_DIR=/workspace/backend python3 ...
  python3 scripts/gate_check.py --report /tmp/gate-report.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
BACKEND_DIR = Path(os.environ.get("GATE_BACKEND_DIR", str(WORKSPACE / "backend")))
PYTHON = os.environ.get("GATE_PYTHON") or (
    "/tmp/telem-venv/bin/python" if Path("/tmp/telem-venv/bin/python").exists() else sys.executable
)
MARK_FAIL = "补传失败"  # 与 backend/app/services/replay.py 的 FAIL_MARKERS 对应


class GateFatal(RuntimeError):
    """缺补传窗/断线签等前提端点时立即停拍。"""


class Checks:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.passed = 0
        self.failed = 0

    def check(self, gate: str, name: str, cond: bool, detail: str = "") -> bool:
        ok = bool(cond)
        self.rows.append({"gate": gate, "name": name, "ok": ok, "detail": str(detail)[:500]})
        if ok:
            self.passed += 1
            print(f"  [PASS] {gate} · {name}" + (f" — {detail}" if detail else ""))
        else:
            self.failed += 1
            print(f"  [FAIL] {gate} · {name}" + (f" — {detail}" if detail else ""))
        return ok

    def require(self, gate: str, name: str, cond: bool, detail: str = "") -> None:
        if not self.check(gate, name, cond, detail):
            raise GateFatal(f"{gate} 前提/断言失败：{name} {detail}")


def fp_of(rows: list[dict]) -> str:
    """与服务端 replay.fingerprint 同一规范：按 id 排序的 id:seq sha1 前 12 位。"""
    canon = "|".join(f"{r['id']}:{r['seq']}" for r in sorted(rows, key=lambda r: r["id"]))
    return hashlib.sha1(canon.encode("utf-8")).hexdigest()[:12]


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")

    def call(self, path: str, body=None, method: str | None = None):
        url = self.base + "/api" + urllib.parse.quote(path, safe="/?=&")
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        if method is None:
            method = "POST" if data is not None else "GET"
        req = urllib.request.Request(
            url, data=data, method=method,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            raise GateFatal(f"{method} {path} -> HTTP {e.code}: {detail[:300]}") from e


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Server:
    def __init__(self, db_path: Path, tag: str) -> None:
        self.db_path = db_path
        self.tag = tag
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.log_path = db_path.parent / f"server-{tag}.log"
        self.log_f = open(self.log_path, "wb")
        env = dict(os.environ)
        env["TELEMRIDGE_DB"] = str(db_path)
        env["PYTHONPATH"] = str(BACKEND_DIR)
        self.proc = subprocess.Popen(
            [PYTHON, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(self.port)],
            cwd=str(BACKEND_DIR), env=env, stdout=self.log_f, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self._wait_healthy()

    def _wait_healthy(self, timeout: float = 40.0) -> None:
        deadline = time.time() + timeout
        last = ""
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise GateFatal(f"[{self.tag}] 服务器进程提前退出，日志见 {self.log_path}:\n"
                                + self.log_path.read_text(errors="replace")[-2000:])
            try:
                c = Client(self.base)
                h = c.call("/健康")
                if h.get("ok"):
                    return
            except Exception as e:  # 启动中
                last = str(e)
                time.sleep(0.4)
        raise GateFatal(f"[{self.tag}] 等待健康检查超时：{last}\n日志：{self.log_path.read_text(errors='replace')[-2000:]}")

    def stop(self) -> None:
        if self.proc.poll() is None:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
            except ProcessLookupError:
                self.proc.terminate()
            try:
                self.proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                self.proc.wait(timeout=8)
        self.log_f.close()


def device_pending(win: dict, device_id: int) -> list[dict]:
    return [r for r in win["pending"] if r["device_id"] == device_id]


def disconnect_row(disc: list[dict], device_id: int) -> dict:
    for r in disc:
        if r["device_id"] == device_id:
            return r
    raise GateFatal(f"断线签缺少端 {device_id} 行（前提端点对拍失败，先停）")


def parse_projection(proj: str) -> dict:
    out: dict[str, str] = {}
    for seg in proj.split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def sqlite_crosscheck(db_path: Path) -> dict:
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
        return {
            "pending": q("SELECT COUNT(*) FROM buffer_rows WHERE status='待补'"),
            "sent": q("SELECT COUNT(*) FROM buffer_rows WHERE status='已发'"),
            "acks": q("SELECT COUNT(*) FROM acks"),
            "batches": q("SELECT COUNT(*) FROM replay_batches"),
            "half": q("SELECT COUNT(*) FROM half_ingest"),
            "half_events": q("SELECT COUNT(*) FROM events WHERE kind IN ('半缓起','半缓回退')"),
            "force_events": q("SELECT COUNT(*) FROM events WHERE kind='急抛'"),
            "pol_frozen": q("SELECT frozen FROM policy WHERE id=1"),
            "pol_bp": q("SELECT backpressure FROM policy WHERE id=1"),
            "pol_ds": q("SELECT downsample_n FROM policy WHERE id=1"),
        }
    finally:
        conn.close()


def guard_policy(chk: Checks, gate: str, c: Client) -> dict:
    pol = c.call("/策略页")
    chk.check(gate, "策略冻结位保持否", pol.get("frozen") == "否", f"frozen={pol.get('frozen')}")
    chk.check(gate, "背压骨未切模式（丢弃）", pol.get("backpressure") == "丢弃", f"backpressure={pol.get('backpressure')}")
    chk.check(gate, "稀样骨未切模式（N=3）", int(pol.get("downsample_n", -1)) == 3, f"n={pol.get('downsample_n')}")
    chk.check(gate, "补传窗秒保持 120（非过期作废题）", int(pol.get("replay_window_sec", -1)) == 120)
    return pol


def run_main_bag(chk: Checks, workdir: Path) -> tuple[Server, dict]:
    """G-MAIN 主袋补传辰（混合原子）；服务器保留给冷加载/切端。"""
    gate = "G-MAIN 主袋补传辰"
    db = workdir / "main-mixed-jia.db"
    srv = Server(db, "main")
    c = Client(srv.base)
    print(f"\n=== {gate}（{srv.base} / {db.name}）===")

    guard_policy(chk, gate, c)

    # 走法 1：断线签确认甲仍有待补语境（先离线立语境）
    devices = c.call("/端名册")
    jia = next((d for d in devices if d["id"] == 1), None)
    chk.require(gate, "端名册存在脊端甲且补传辰可挂甲", bool(jia and jia["name"] == "脊端甲"),
                f"devices={[d['name'] for d in devices]}")
    c.call("/端名册/离线", {"device_id": 1})
    disc = c.call("/断线签")
    dj = disconnect_row(disc, 1)
    chk.check(gate, "断线签确认甲离线待补语境", dj["online"] == "否" and bool(dj["since"]),
              f"online={dj['online']} since={dj['since']} pending={dj['pending']}")

    # 走法 2：造出混合待补，事先标出预计成功/失败子集（7 笔，第 4 笔确定性失败）
    plan = [
        ("主袋混合-01", False), ("主袋混合-02", False), ("主袋混合-03", False),
        (f"{MARK_FAIL}-主袋坏点-04", True),
        ("主袋混合-05", False), ("主袋混合-06", False), ("主袋混合-07", False),
    ]
    expected_fail_seqs: list[int] = []
    expected_ok_seqs: list[int] = []
    for payload, is_fail in plan:
        r = c.call("/入缓条", {"device_id": 1, "payload": payload})
        chk.require(gate, f"造数入待补 seq={r.get('seq')}", r.get("ok") and r.get("status") == "待补",
                    json.dumps(r, ensure_ascii=False))
        (expected_fail_seqs if is_fail else expected_ok_seqs).append(int(r["seq"]))
    expected_fail_seqs.sort()
    expected_ok_seqs.sort()
    print(f"  事先标注：预计失败子集 seq={expected_fail_seqs}；预计成功子集 seq={expected_ok_seqs}")

    # 走法 3：推送前抄指纹/条数/积压；回执核旁读当前条数；连续两帧
    win1 = c.call("/补传窗")
    win2 = c.call("/补传窗")
    pre_rows = device_pending(win1, 1)
    chk.require(gate, "补传窗返回甲 7 笔待补", len(pre_rows) == 7, f"n={len(pre_rows)}")
    pre_fp = fp_of(pre_rows)
    chk.check(gate, "连续刷新两帧残留指纹一致", win1["fingerprint"] == win2["fingerprint"] == pre_fp,
              f"frame1={win1['fingerprint']} frame2={win2['fingerprint']} calc={pre_fp}")
    disc_before = disconnect_row(c.call("/断线签"), 1)
    backlog_before = int(disc_before["pending"])
    acks_before = len(c.call("/回执核"))
    chk.check(gate, "推送前甲积压=7", backlog_before == 7, f"pending={backlog_before}")
    chk.check(gate, "推送前回执核条数=0（旁读）", acks_before == 0, f"acks={acks_before}")
    chk.check(gate, "窗口声明唯一口径 atomic", win1.get("commit_mode") == "atomic", win1.get("commit_mode"))

    # 走法 4：点一次推送补传
    receipt = c.call("/补传窗/推送", {"device_id": 1})
    chen = receipt.get("chen", "")
    print(f"  推送回执：chen={chen} outcome={receipt.get('outcome')} "
          f"failed={receipt.get('failed_seqs')} success={receipt.get('success_seqs')}")

    # 走法 5：原子侧互斥断言
    chk.check(gate, "回执挂补传辰且挂甲", bool(chen) and chen.startswith("CHEN-") and receipt["device_id"] == 1, chen)
    chk.check(gate, "口径唯一为 atomic", receipt.get("mode") == "atomic", receipt.get("mode"))
    chk.check(gate, "混合批落原子侧=rolled_back（非 committed/逐笔）",
              receipt.get("outcome") == "rolled_back" and receipt.get("rolled_back") is True,
              receipt.get("outcome"))
    chk.check(gate, "失败子集与事先标注稳定一致",
              sorted(receipt.get("failed_seqs", [])) == expected_fail_seqs,
              f"got={receipt.get('failed_seqs')} expect={expected_fail_seqs}")
    chk.check(gate, "成功子集标注一致但未提交",
              sorted(receipt.get("success_seqs", [])) == expected_ok_seqs
              and receipt.get("committed") == 0 and receipt.get("sent") == 0,
              f"success={receipt.get('success_seqs')} committed={receipt.get('committed')}")
    chk.check(gate, "回执指纹与独立计算一致", receipt["pre"]["fp"] == pre_fp,
              f"receipt={receipt['pre']['fp']} calc={pre_fp}")
    chk.check(gate, "原子回滚：推送后残留指纹=推送前", receipt["post"]["fp"] == receipt["pre"]["fp"] == pre_fp,
              f"pre={receipt['pre']['fp']} post={receipt['post']['fp']}")
    chk.check(gate, "原子回滚：残留条数 7→7 无部分下降",
              receipt["pre"]["count"] == 7 and receipt["post"]["count"] == 7,
              f"{receipt['pre']['count']}→{receipt['post']['count']}")
    chk.check(gate, "原子回滚：积压差=0", receipt["backlog"]["delta"] == 0
              and receipt["backlog"]["after"] == backlog_before == 7,
              json.dumps(receipt["backlog"], ensure_ascii=False))
    chk.check(gate, "原子回滚：回执增量=0（不得只留成功子集）",
              receipt["acks"]["delta"] == 0 and receipt["acks"]["after"] == acks_before == 0,
              json.dumps(receipt["acks"], ensure_ascii=False))

    # 走法 6：再核所有对读面
    win_after = c.call("/补传窗")
    post_rows = device_pending(win_after, 1)
    chk.check(gate, "补传窗残留集合逐行（id+seq）与推送前相同",
              sorted((r["id"], r["seq"]) for r in post_rows) == sorted((r["id"], r["seq"]) for r in pre_rows),
              f"post={[(r['id'], r['seq']) for r in post_rows]}")
    chk.check(gate, "补传窗全局指纹仍=推送前", win_after["fingerprint"] == pre_fp, win_after["fingerprint"])
    dj_after = disconnect_row(c.call("/断线签"), 1)
    chk.check(gate, "断线签甲积压仍=7 且断线起时保留（语境未回退丢失）",
              int(dj_after["pending"]) == 7 and bool(dj_after["since"]) and dj_after["online"] == "否",
              f"pending={dj_after['pending']} since={dj_after['since']} online={dj_after['online']}")
    acks_after = c.call("/回执核")
    chk.check(gate, "回执核仍为 0 行（无成功子集回执行、无辰记录）",
              len(acks_after) == 0 and all(a.get("chen") != chen for a in acks_after),
              f"acks={len(acks_after)}")
    buf = c.call("/入缓条")
    main_ids = {r["id"] for r in pre_rows}
    main_buf = [r for r in buf if r["id"] in main_ids]
    chk.check(gate, "入缓条中混合批 7 行全部仍为待补（无部分已发）",
              len(main_buf) == 7 and all(r["status"] == "待补" for r in main_buf),
              f"statuses={[r['status'] for r in main_buf]}")
    wm = c.call("/水位读")
    chk.check(gate, "水位读深度=12（种子在缓5 + 混合待补7），推送未造成跳变",
              int(wm["depth"]) == 12, f"depth={wm['depth']}")
    vr = c.call("/对读脊")
    seg = parse_projection(vr["projection"]["projection"])
    chk.check(gate, "对读脊投影：深度=12/40", seg.get("深度", "").startswith("12/"), seg.get("深度"))
    chk.check(gate, "对读脊投影：断线积压=7", seg.get("断线积压") == "7", seg.get("断线积压"))
    chk.check(gate, "对读脊投影：回执数=0", seg.get("回执数") == "0", seg.get("回执数"))
    chk.check(gate, "对读脊尾注跟口径：atomic 且最近辰=本辰 rolled_back",
              seg.get("补传口径") == "atomic" and seg.get("最近辰") == chen
              and "rolled_back" in seg.get("最近批次", ""), vr["projection"]["projection"])
    chk.check(gate, "对读脊水位实测深度与投影一致", int(vr["watermark"]["depth"]) == 12)

    batches = c.call("/补传窗/批次")
    b0 = next((b for b in batches if b["chen"] == chen), None)
    chk.require(gate, "批次账持久化本辰且为 rolled_back", bool(b0) and b0["outcome"] == "rolled_back"
                and b0["mode"] == "atomic" and b0["device_id"] == 1,
                json.dumps(b0, ensure_ascii=False)[:400] if b0 else "missing")
    chk.check(gate, "批次账失败序/成功序与对拍一致",
              b0["failed_seqs_list"] == expected_fail_seqs
              and b0["success_seqs_list"] == expected_ok_seqs
              and b0["pre_fp"] == pre_fp and b0["post_fp"] == pre_fp,
              f"failed={b0['failed_seqs_list']} success={b0['success_seqs_list']} fp={b0['pre_fp']}->{b0['post_fp']}")

    # 再推一笔：同批同标记 → 同样原子回滚，新辰，口径不翻听
    r2 = c.call("/补传窗/推送", {"device_id": 1})
    chk.check(gate, "再推一笔：新补传辰", r2.get("chen") != chen and bool(r2.get("chen")), r2.get("chen"))
    chk.check(gate, "再推一笔不得翻听：仍 atomic/rolled_back/同失败子集/指纹不变",
              r2.get("mode") == "atomic" and r2.get("outcome") == "rolled_back"
              and sorted(r2.get("failed_seqs", [])) == expected_fail_seqs
              and r2["post"]["fp"] == pre_fp and r2["acks"]["delta"] == 0
              and r2["backlog"]["delta"] == 0,
              f"outcome={r2.get('outcome')} fail={r2.get('failed_seqs')} fp={r2['post']['fp']}")
    win3 = c.call("/补传窗")
    chk.check(gate, "再推后残留集合仍=推送前指纹", win3["fingerprint"] == pre_fp)
    batches2 = c.call("/补传窗/批次?device_id=1")
    chk.check(gate, "甲批次账共 2 个辰且均回滚",
              len(batches2) == 2 and all(b["outcome"] == "rolled_back" for b in batches2),
              f"n={len(batches2)}")

    # 乙在主袋实例中全程旁读保持原样（0 待补）
    by_dev = {d["device_id"]: d for d in win3["by_device"]}
    chk.check(gate, "切端前旁读：乙待补条数保持原样=0", by_dev[2]["count"] == 0, json.dumps(by_dev[2], ensure_ascii=False))
    chk.check(gate, "乙批次账为空（主袋不混乙袋）", c.call("/补传窗/批次?device_id=2") == [])

    dbx = sqlite_crosscheck(db)
    chk.check(gate, "直读库交叉：待补=7、回执=0、批次=2、半缓=0、急抛事件=0、策略未改",
              dbx["pending"] == 7 and dbx["acks"] == 0 and dbx["batches"] == 2
              and dbx["half"] == 0 and dbx["half_events"] == 0 and dbx["force_events"] == 0
              and dbx["pol_frozen"] == "否" and dbx["pol_bp"] == "丢弃" and dbx["pol_ds"] == 3,
              json.dumps(dbx, ensure_ascii=False))
    return srv, {"pre_fp": pre_fp, "pre_ids": sorted((r["id"], r["seq"]) for r in pre_rows),
                 "chens": [chen, r2["chen"]], "backlog": 7}


def run_empty_bag(chk: Checks, workdir: Path) -> None:
    gate = "G-EMPTY 空补15甲"
    db = workdir / "empty15-jia.db"
    srv = Server(db, "empty15")
    c = Client(srv.base)
    print(f"\n=== {gate}（{srv.base}）===")
    try:
        guard_policy(chk, gate, c)
        # 甲在线，造 15 条普通采样 → 全部在缓（不是待补）
        for i in range(1, 16):
            r = c.call("/入缓条", {"device_id": 1, "payload": f"空补15-在缓-{i:02d}"})
            chk.require(gate, f"第{i}条在线入缓", r.get("ok") and r.get("status") == "在缓", json.dumps(r, ensure_ascii=False))
        win = c.call("/补传窗")
        chk.require(gate, "补传窗无待补（15 条均在缓）", win["pending_count"] == 0 and win["fingerprint"] == fp_of([]),
                    f"count={win['pending_count']}")
        wm_before = c.call("/水位读")
        chk.check(gate, "造数后水位深度=20（种子5+新15，可由入缓解释）", int(wm_before["depth"]) == 20, f"depth={wm_before['depth']}")
        acks_before = len(c.call("/回执核"))
        disc_before = disconnect_row(c.call("/断线签"), 1)
        chk.check(gate, "甲断线签积压=0 且在线", int(disc_before["pending"]) == 0 and disc_before["online"] == "是")

        r = c.call("/补传窗/推送", {"device_id": 1})
        chk.check(gate, "空补推送 outcome=empty", r.get("outcome") == "empty" and r.get("total") == 0 and r.get("sent") == 0,
                 r.get("outcome"))
        chk.check(gate, "空补仍立补传辰且挂甲、口径 atomic", bool(r.get("chen")) and r["device_id"] == 1 and r["mode"] == "atomic")
        chk.check(gate, "空补回执增量=0、积差=0", r["acks"]["delta"] == 0 and r["backlog"]["delta"] == 0)
        win2 = c.call("/补传窗")
        chk.check(gate, "空补后残留仍为空指纹", win2["pending_count"] == 0 and win2["fingerprint"] == fp_of([]))
        chk.check(gate, "空补后回执核条数不变", len(c.call("/回执核")) == acks_before)
        wm_after = c.call("/水位读")
        chk.check(gate, "空补推送不引起水位深度跳变（仍 20）", int(wm_after["depth"]) == 20, f"{wm_before['depth']}->{wm_after['depth']}")
        buf = c.call("/入缓条")
        empty_rows = [r for r in buf if r["device_id"] == 1 and str(r["payload"]).startswith("空补15-")]
        chk.check(gate, "15 条对照行仍在入缓条且态为在缓（未被空补误推）",
                  len(empty_rows) == 15 and all(r["status"] == "在缓" for r in empty_rows),
                  f"n={len(empty_rows)} statuses={set(r['status'] for r in empty_rows)}")
        b = c.call("/补传窗/批次")
        chk.check(gate, "批次账记 empty 一袋", len(b) == 1 and b[0]["outcome"] == "empty" and b[0]["chen"] == r["chen"])
        dbx = sqlite_crosscheck(db)
        chk.check(gate, "直读库：待补0/回执0/批次1/策略未改/禁操作0",
                  dbx["pending"] == 0 and dbx["acks"] == 0 and dbx["batches"] == 1
                  and dbx["half"] == 0 and dbx["force_events"] == 0
                  and dbx["pol_frozen"] == "否" and dbx["pol_bp"] == "丢弃", json.dumps(dbx, ensure_ascii=False))
    finally:
        srv.stop()


def run_allok_bag(chk: Checks, workdir: Path) -> None:
    gate = "G-ALL 全成15乙"
    db = workdir / "allok15-yi.db"
    srv = Server(db, "allok15")
    c = Client(srv.base)
    print(f"\n=== {gate}（{srv.base}）===")
    try:
        guard_policy(chk, gate, c)
        c.call("/端名册/离线", {"device_id": 2})
        expected_seqs = []
        for i in range(1, 16):
            r = c.call("/入缓条", {"device_id": 2, "payload": f"全成15乙-{i:02d}"})
            chk.require(gate, f"乙第{i}笔入待补", r.get("ok") and r.get("status") == "待补", json.dumps(r, ensure_ascii=False))
            expected_seqs.append(int(r["seq"]))
        expected_seqs.sort()
        chk.check(gate, "乙 15 笔序为 1..15（乙无种子行）", expected_seqs == list(range(1, 16)), str(expected_seqs))
        win = c.call("/补传窗")
        pre_rows = device_pending(win, 2)
        pre_fp = fp_of(pre_rows)
        chk.require(gate, "推送前乙待补=15", len(pre_rows) == 15, f"n={len(pre_rows)}")
        bl_before = disconnect_row(c.call("/断线签"), 2)["pending"]
        chk.check(gate, "推送前乙积压=15", int(bl_before) == 15, str(bl_before))
        acks_before = len(c.call("/回执核"))

        r = c.call("/补传窗/推送", {"device_id": 2})
        chk.check(gate, "全成批 outcome=committed（两种听法均允许全降）",
                  r.get("outcome") == "committed" and r.get("committed") == 15 and r.get("sent") == 15
                  and r.get("failed_n") == 0, r.get("outcome"))
        chk.check(gate, "全成辰挂乙、口径 atomic", r.get("device_id") == 2 and bool(r.get("chen")) and r["mode"] == "atomic")
        chk.check(gate, "回执增量=+15、积压差=-15",
                  r["acks"]["delta"] == 15 and r["acks"]["before"] == acks_before == 0
                  and r["backlog"]["delta"] == -15 and r["backlog"]["after"] == 0,
                  f"acks={r['acks']} backlog={r['backlog']}")
        win2 = c.call("/补传窗")
        chk.check(gate, "推送后乙残留为空指纹、全窗无待补",
                  len(device_pending(win2, 2)) == 0 and win2["pending_count"] == 0
                  and win2["fingerprint"] == fp_of([]), win2["fingerprint"])
        dy = disconnect_row(c.call("/断线签"), 2)
        chk.check(gate, "乙断线签积压清零、断线起时清空、恢复在线",
                  int(dy["pending"]) == 0 and not dy["since"] and dy["online"] == "是", json.dumps(dy, ensure_ascii=False))
        acks = c.call("/回执核")
        yi_acks = sorted((a for a in acks if a["device_id"] == 2), key=lambda a: a["seq"])
        chk.check(gate, "回执核恰有乙 15 条且序=1..15",
                  len(yi_acks) == 15 and [a["seq"] for a in yi_acks] == list(range(1, 16)),
                  f"n={len(yi_acks)} seqs={[a['seq'] for a in yi_acks]}")
        chk.check(gate, "15 条回执云端引用规范且带同一补传辰",
                  all(a["cloud_ref"] == f"补传-{a['seq']}" and a.get("chen") == r["chen"] for a in yi_acks),
                  f"chens={set(a.get('chen') for a in yi_acks)}")
        buf = c.call("/入缓条")
        yi_buf = [b for b in buf if b["device_id"] == 2 and str(b["payload"]).startswith("全成15乙-")]
        chk.check(gate, "入缓条乙 15 行全部已发", len(yi_buf) == 15 and all(b["status"] == "已发" for b in yi_buf),
                  f"n={len(yi_buf)}")
        wm = c.call("/水位读")
        chk.check(gate, "水位深度回到 5（仅甲种子在缓；乙15已发不计），变化可由原子口径解释",
                  int(wm["depth"]) == 5, f"depth={wm['depth']}")
        vr = c.call("/对读脊")
        seg = parse_projection(vr["projection"]["projection"])
        chk.check(gate, "对读脊 深度=5、断线积压=0、回执数=15、尾注 committed",
                  seg.get("深度", "").startswith("5/") and seg.get("断线积压") == "0"
                  and seg.get("回执数") == "15" and seg.get("补传口径") == "atomic"
                  and "committed" in seg.get("最近批次", ""), vr["projection"]["projection"])
        # 另袋不混：甲在乙袋实例中保持种子 5 在缓、0 待补、0 回执
        jia_pending = device_pending(win2, 1)
        jia_buf = [b for b in buf if b["device_id"] == 1]
        chk.check(gate, "乙袋不混甲袋：甲待补=0、甲 5 条种子仍在缓、甲无回执",
                  len(jia_pending) == 0 and len(jia_buf) == 5 and all(b["status"] == "在缓" for b in jia_buf)
                  and not [a for a in acks if a["device_id"] == 1],
                  f"jia_buf={[(b['seq'], b['status']) for b in jia_buf]}")
        dbx = sqlite_crosscheck(db)
        chk.check(gate, "直读库：待补0/已发15/回执15/批次1/策略未改/禁操作0",
                  dbx["pending"] == 0 and dbx["sent"] == 15 and dbx["acks"] == 15 and dbx["batches"] == 1
                  and dbx["half"] == 0 and dbx["force_events"] == 0
                  and dbx["pol_frozen"] == "否" and dbx["pol_bp"] == "丢弃", json.dumps(dbx, ensure_ascii=False))
    finally:
        srv.stop()


def run_half_bag(chk: Checks, workdir: Path) -> None:
    gate = "G-HALF 补传半15"
    db = workdir / "half15-jia.db"
    srv = Server(db, "half15")
    c = Client(srv.base)
    print(f"\n=== {gate}（{srv.base}）===")
    try:
        guard_policy(chk, gate, c)
        c.call("/端名册/离线", {"device_id": 1})
        marked_seq = None
        all_seqs: list[int] = []
        for i in range(1, 16):
            payload = f"{MARK_FAIL}-半程坏点-{i:02d}" if i == 8 else f"补传半15-{i:02d}"
            r = c.call("/入缓条", {"device_id": 1, "payload": payload})
            chk.require(gate, f"半15第{i}笔入待补", r.get("ok") and r.get("status") == "待补", json.dumps(r, ensure_ascii=False))
            all_seqs.append(int(r["seq"]))
            if i == 8:
                marked_seq = int(r["seq"])
        chk.require(gate, "半程失败点已稳定标出（第8笔）", marked_seq is not None, f"marked_seq={marked_seq}")
        ok_seqs = sorted(s for s in all_seqs if s != marked_seq)
        win = c.call("/补传窗")
        pre_rows = [r for r in device_pending(win, 1) if str(r["payload"]).startswith("补传半15-")
                    or str(r["payload"]).startswith(f"{MARK_FAIL}-半程")]
        pre_fp = fp_of(pre_rows)
        chk.require(gate, "半15袋待补恰 15 笔", len(pre_rows) == 15, f"n={len(pre_rows)}")
        chk.check(gate, "推送前甲积压=15", int(disconnect_row(c.call("/断线签"), 1)["pending"]) == 15)

        r = c.call("/补传窗/推送", {"device_id": 1})
        chk.check(gate, "半截失败 → 整批回滚掐在推送未确认（rolled_back）",
                  r.get("outcome") == "rolled_back" and r.get("committed") == 0 and r.get("failed_n") == 1,
                  r.get("outcome"))
        chk.check(gate, "失败子集恰为半程第8笔（稳定复现，非随机）",
                  r.get("failed_seqs") == [marked_seq], f"got={r.get('failed_seqs')} expect=[{marked_seq}]")
        chk.check(gate, "其余 14 笔标为成功子集但随整批回滚（无一笔落已发/回执）",
                  sorted(r.get("success_seqs", [])) == ok_seqs
                  and r["acks"]["delta"] == 0 and r["backlog"]["delta"] == 0,
                  f"success_n={len(r.get('success_seqs', []))}")
        win2 = c.call("/补传窗")
        post_rows = [r for r in device_pending(win2, 1) if str(r["payload"]).startswith("补传半15-")
                     or str(r["payload"]).startswith(f"{MARK_FAIL}-半程")]
        chk.check(gate, "半15残留集合指纹与推送前一次对拍相等",
                  fp_of(post_rows) == pre_fp and r["post"]["fp"] == r["pre"]["fp"] == pre_fp,
                  f"pre={pre_fp} post={fp_of(post_rows)} receipt={r['post']['fp']}")
        dj = disconnect_row(c.call("/断线签"), 1)
        chk.check(gate, "半15甲仍离线、积压15、断线起时保留（未确认态）",
                  dj["online"] == "否" and int(dj["pending"]) == 15 and bool(dj["since"]), json.dumps(dj, ensure_ascii=False))
        chk.check(gate, "回执核 0 行", len(c.call("/回执核")) == 0)
        b = c.call("/补传窗/批次")
        chk.check(gate, "半15批次账 rolled_back 且失败序正确",
                  len(b) == 1 and b[0]["outcome"] == "rolled_back"
                  and b[0]["failed_seqs_list"] == [marked_seq], json.dumps(b, ensure_ascii=False)[:300])
        dbx = sqlite_crosscheck(db)
        chk.check(gate, "直读库：待补15/已发0/回执0/批次1",
                  dbx["pending"] == 15 and dbx["sent"] == 0 and dbx["acks"] == 0 and dbx["batches"] == 1,
                  json.dumps(dbx, ensure_ascii=False))
    finally:
        srv.stop()


def run_cold_and_switch(chk: Checks, main_srv: Server, main_ctx: dict) -> None:
    gate_c = "G-COLD 冷加载"
    gate_s = "G-SWITCH 切端"
    db = main_srv.db_path
    print(f"\n=== {gate_c}：杀掉主袋进程，同库冷重启 {db.name} ===")
    main_srv.stop()
    time.sleep(1.0)
    srv = Server(db, "main-cold")
    c = Client(srv.base)
    try:
        chk.check(gate_c, "冷加载后健康", c.call("/健康").get("ok") is True)
        win = c.call("/补传窗")
        pre_ids = set(tuple(x) for x in main_ctx["pre_ids"])
        post_ids = set((r["id"], r["seq"]) for r in device_pending(win, 1))
        chk.check(gate_c, "冷加载后甲混合残留(id,seq)集合与冷前完全一致", post_ids == pre_ids,
                  f"missing={pre_ids - post_ids} extra={post_ids - pre_ids}")
        chk.check(gate_c, "冷加载后残留指纹口径仍齐", win["fingerprint"] == main_ctx["pre_fp"],
                  f"now={win['fingerprint']} then={main_ctx['pre_fp']}")
        dj = disconnect_row(c.call("/断线签"), 1)
        chk.check(gate_c, "冷加载后积压=7、断线语境保留", int(dj["pending"]) == 7 and bool(dj["since"]) and dj["online"] == "否",
                  json.dumps(dj, ensure_ascii=False))
        acks = c.call("/回执核")
        chk.check(gate_c, "冷加载后回执增量口径仍为 0", len(acks) == 0, f"acks={len(acks)}")
        batches = c.call("/补传窗/批次?device_id=1")
        chk.check(gate_c, "冷加载后两个补传辰批次结论不丢且均 rolled_back",
                  [b["chen"] for b in batches] == main_ctx["chens"][::-1]
                  and all(b["outcome"] == "rolled_back" for b in batches),
                  f"chens={[b['chen'] for b in batches]}")
        vr = c.call("/对读脊")
        seg = parse_projection(vr["projection"]["projection"])
        chk.check(gate_c, "冷加载后对读脊口径齐：深度12/积压7/回执0/atomic",
                  seg.get("深度", "").startswith("12/") and seg.get("断线积压") == "7"
                  and seg.get("回执数") == "0" and seg.get("补传口径") == "atomic",
                  vr["projection"]["projection"])
        dbx = sqlite_crosscheck(db)
        chk.check(gate_c, "冷加载直读库交叉一致", dbx["pending"] == 7 and dbx["acks"] == 0 and dbx["batches"] == 2,
                  json.dumps(dbx, ensure_ascii=False))

        print(f"\n=== {gate_s}：切乙再切回甲 ===")
        # 切到乙语境：端名册/断线签/补传窗分端/批次账都读乙
        devices = c.call("/端名册")
        chk.check(gate_s, "端名册两端在册（甲/乙）",
                  {d["id"]: d["name"] for d in devices} == {1: "脊端甲", 2: "脊端乙"},
                  json.dumps(devices, ensure_ascii=False))
        disc = c.call("/断线签")
        dy = disconnect_row(disc, 2)
        chk.check(gate_s, "切到乙：乙断线签旁读保持原样（在线、积压0）",
                  dy["online"] == "是" and int(dy["pending"]) == 0 and not dy["since"], json.dumps(dy, ensure_ascii=False))
        win_b = c.call("/补传窗")
        by2 = next(d for d in win_b["by_device"] if d["device_id"] == 2)
        chk.check(gate_s, "切到乙：补传窗乙待补条数旁读保持原样=0", by2["count"] == 0, json.dumps(by2, ensure_ascii=False))
        chk.check(gate_s, "切到乙：乙批次账为空", c.call("/补传窗/批次?device_id=2") == [])
        chk.check(gate_s, "切到乙期间未产生乙回执/缓冲变更",
                  len([a for a in c.call("/回执核") if a["device_id"] == 2]) == 0)

        # 切回甲：结论必须原样
        win_a = c.call("/补传窗")
        chk.check(gate_s, "切回甲：残留指纹与切走前一致（混合批结论不得丢）",
                  win_a["fingerprint"] == main_ctx["pre_fp"], win_a["fingerprint"])
        by1 = next(d for d in win_a["by_device"] if d["device_id"] == 1)
        chk.check(gate_s, "切回甲：甲待补=7 且分端指纹一致",
                  by1["count"] == 7 and by1["fp"] == main_ctx["pre_fp"], json.dumps(by1, ensure_ascii=False))
        dj_a = disconnect_row(c.call("/断线签"), 1)
        chk.check(gate_s, "切回甲：甲积压仍=7", int(dj_a["pending"]) == 7, str(dj_a["pending"]))
        batches_a = c.call("/补传窗/批次?device_id=1")
        chk.check(gate_s, "切回甲：两个辰结论仍在",
                  len(batches_a) == 2 and {b["chen"] for b in batches_a} == set(main_ctx["chens"])
                  and all(b["outcome"] == "rolled_back" for b in batches_a))
        # 再做一次两帧，确认切换后帧间稳定
        f1 = c.call("/补传窗")["fingerprint"]
        f2 = c.call("/补传窗")["fingerprint"]
        chk.check(gate_s, "切回甲后连续两帧指纹一致", f1 == f2 == main_ctx["pre_fp"], f"{f1}/{f2}")
    finally:
        srv.stop()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default="")
    ap.add_argument("--workdir", default="")
    args = ap.parse_args()

    workdir = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="telem-gate-"))
    workdir.mkdir(parents=True, exist_ok=True)
    print(f"工作目录（各袋独立库/日志）：{workdir}")
    print(f"后端目录：{BACKEND_DIR}；Uvicorn 解释器：{PYTHON}")
    if not Path(PYTHON).exists():
        print(f"[FATAL] 解释器不存在：{PYTHON}，请用 GATE_PYTHON 指定带 fastapi 的 Python")
        return 2

    chk = Checks()
    main_srv = None
    try:
        main_srv, main_ctx = run_main_bag(chk, workdir)
        run_empty_bag(chk, workdir)
        run_allok_bag(chk, workdir)
        run_half_bag(chk, workdir)
        run_cold_and_switch(chk, main_srv, main_ctx)  # 内部会停掉 main_srv 并自管冷实例
        main_srv = None  # 已在冷加载阶段停止
    except GateFatal as e:
        print(f"\n[STOP] 前提缺失或硬断言失败，按规矩先停：{e}")
        chk.rows.append({"gate": "FATAL", "name": "gate_abort", "ok": False, "detail": str(e)[:500]})
    except Exception as e:  # 脚本自身异常也算门失败，保留日志线索
        import traceback
        traceback.print_exc()
        chk.rows.append({"gate": "FATAL", "name": "script_error", "ok": False, "detail": repr(e)[:500]})
    finally:
        if main_srv is not None:
            main_srv.stop()

    report = {
        "summary": {"passed": chk.passed, "failed": chk.failed,
                    "total": chk.passed + chk.failed,
                    "verdict": "ALL_GATES_PASS" if chk.failed == 0 else "HAS_FAILURE"},
        "workdir": str(workdir),
        "checks": chk.rows,
    }
    report_path = Path(args.report) if args.report else workdir / "gate-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + "=" * 72)
    print(f"六门对拍合计：{chk.passed} 通过 / {chk.failed} 失败；报告：{report_path}")
    print("裁定：" + report["summary"]["verdict"])
    print("门别覆盖：G-MAIN 主袋补传辰 · G-EMPTY 空补15甲 · G-ALL 全成15乙 · "
          "G-HALF 补传半15 · G-COLD 冷加载 · G-SWITCH 切端")
    return 0 if chk.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
