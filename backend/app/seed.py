from __future__ import annotations
from app.db import connect, init_schema
from app.services.common import now
from app.services.telem import refresh_verify


def seed_if_empty() -> None:
    conn = connect()
    init_schema(conn)
    n = conn.execute("SELECT COUNT(*) AS c FROM devices").fetchone()["c"]
    if n:
        conn.close()
        return
    t = now()
    conn.execute(
        "INSERT INTO devices(id, name, online, last_seen) VALUES (1,'脊端甲','是',?),(2,'脊端乙','是',?)",
        (t, t),
    )
    conn.execute(
        """
        INSERT INTO policy(id, buffer_cap, soft_water, hard_water, backpressure, downsample_n, replay_window_sec, frozen)
        VALUES (1, 40, 20, 30, '丢弃', 3, 120, '否')
        """
    )
    conn.execute("INSERT INTO disconnects(device_id, since, pending) VALUES (1,NULL,0),(2,NULL,0)")
    for i, payload in enumerate(["温21.0", "温21.2", "湿44", "温21.4", "湿45"], start=1):
        conn.execute(
            "INSERT INTO buffer_rows(device_id, seq, payload, status, at) VALUES (1,?,?, '在缓', ?)",
            (i, payload, t),
        )
    conn.execute(
        "INSERT INTO events(device_id, kind, detail, at) VALUES (1,'种子','初始在缓5条',?)",
        (t,),
    )
    refresh_verify(conn)
    conn.commit()
    conn.close()
