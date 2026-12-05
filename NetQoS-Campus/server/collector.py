"""NetQoS-Campus collector: FastAPI backend, SQLite storage and QoS threshold engine."""

import json
import logging
import os
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Query
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
# In the container the code lives in /app. Locally it lives in <project>/server,
# so the database goes to <project>/data (the same folder Docker mounts).
DATA_DIR = BASE_DIR / "data" if BASE_DIR == Path("/app") else BASE_DIR.parent / "data"
DB_PATH = Path(os.getenv("NETQOS_DB", str(DATA_DIR / "netqos.db")))

DEPARTMENTS = ("CSE", "AI", "ECE")
PROTOCOLS = ("HTTPS", "HTTP", "DNS", "SSH", "OTHER")
ONLINE_WINDOW_SECONDS = 10
SPIKE_THRESHOLD_KBPS = 5000.0
ALERT_COOLDOWN_SECONDS = 30

log = logging.getLogger("netqos.collector")

SCHEMA = """
CREATE TABLE IF NOT EXISTS traffic_logs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp     TEXT    NOT NULL,
    device_name   TEXT    NOT NULL,
    department    TEXT    NOT NULL,
    vlan_id       INTEGER NOT NULL,
    subnet        TEXT    NOT NULL,
    ip_address    TEXT    NOT NULL,
    upload_kbps   REAL    NOT NULL,
    download_kbps REAL    NOT NULL,
    total_sent_mb REAL    NOT NULL,
    total_recv_mb REAL    NOT NULL,
    packet_count  INTEGER NOT NULL,
    protocol_json TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_device ON traffic_logs (device_name, id);
CREATE INDEX IF NOT EXISTS idx_logs_time ON traffic_logs (timestamp);

CREATE TABLE IF NOT EXISTS qos_alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT    NOT NULL,
    device_name TEXT    NOT NULL,
    department  TEXT    NOT NULL,
    vlan_id     INTEGER NOT NULL,
    alert_type  TEXT    NOT NULL,
    severity    TEXT    NOT NULL,
    message     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_device ON qos_alerts (device_name, alert_type, timestamp);
"""


class Telemetry(BaseModel):
    device_name: str = Field(min_length=1, max_length=64)
    department: Literal["CSE", "AI", "ECE"]
    vlan_id: int = Field(ge=1, le=4094)
    subnet: str = Field(max_length=43)
    ip_address: str = Field(max_length=45)
    upload_kbps: float = Field(ge=0, allow_inf_nan=False)
    download_kbps: float = Field(ge=0, allow_inf_nan=False)
    total_sent_mb: float = Field(ge=0, allow_inf_nan=False)
    total_recv_mb: float = Field(ge=0, allow_inf_nan=False)
    packet_count: int = Field(ge=0)
    protocols: dict[str, int] = Field(default_factory=dict)


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@contextmanager
def database():
    """Open a connection, commit on success, roll back on error, always close."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with database() as conn:
        conn.executescript(SCHEMA)


def reset_epoch(conn: sqlite3.Connection) -> int:
    """Counter bumped on every reset so agents know to zero their running totals."""
    return conn.execute("PRAGMA user_version").fetchone()[0]


def row_to_record(row: sqlite3.Row) -> dict:
    record = dict(row)
    record["protocols"] = json.loads(record.pop("protocol_json"))
    return record


def latest_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM traffic_logs WHERE id IN "
        "(SELECT MAX(id) FROM traffic_logs GROUP BY device_name) "
        "ORDER BY department, device_name"
    ).fetchall()


def run_qos_checks(conn: sqlite3.Connection, data: Telemetry, now: datetime) -> list[str]:
    raised = []
    total = data.download_kbps + data.upload_kbps
    if total > SPIKE_THRESHOLD_KBPS:
        cutoff = iso(now - timedelta(seconds=ALERT_COOLDOWN_SECONDS))
        recent = conn.execute(
            "SELECT 1 FROM qos_alerts WHERE device_name = ? AND alert_type = ? "
            "AND timestamp > ? LIMIT 1",
            (data.device_name, "BANDWIDTH_SPIKE", cutoff),
        ).fetchone()
        if recent is None:
            message = (
                f"{data.device_name} ({data.department}, VLAN {data.vlan_id}) is using "
                f"{total:,.0f} Kbps (down {data.download_kbps:,.0f} / up {data.upload_kbps:,.0f}), "
                f"above the {SPIKE_THRESHOLD_KBPS:,.0f} Kbps threshold."
            )
            conn.execute(
                "INSERT INTO qos_alerts (timestamp, device_name, department, vlan_id, "
                "alert_type, severity, message) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (iso(now), data.device_name, data.department, data.vlan_id,
                 "BANDWIDTH_SPIKE", "WARNING", message),
            )
            log.warning(message)
            raised.append("BANDWIDTH_SPIKE")
    return raised


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    log.info("Database ready at %s", DB_PATH)
    yield


app = FastAPI(title="NetQoS-Campus Collector", version="1.0.0", lifespan=lifespan)


@app.get("/api/health")
def health():
    with database() as conn:
        conn.execute("SELECT 1 FROM traffic_logs LIMIT 1")
    return {"status": "ok"}


@app.post("/api/telemetry")
def ingest(data: Telemetry):
    now = utc_now()  # server clock, so laptops with skewed clocks still line up
    protocols = {name: max(0, data.protocols.get(name, 0)) for name in PROTOCOLS}
    with database() as conn:
        # The insert takes SQLite's write lock first, which serialises the cooldown check.
        cursor = conn.execute(
            "INSERT INTO traffic_logs (timestamp, device_name, department, vlan_id, subnet, "
            "ip_address, upload_kbps, download_kbps, total_sent_mb, total_recv_mb, "
            "packet_count, protocol_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (iso(now), data.device_name, data.department, data.vlan_id, data.subnet,
             data.ip_address, data.upload_kbps, data.download_kbps, data.total_sent_mb,
             data.total_recv_mb, data.packet_count, json.dumps(protocols)),
        )
        alerts = run_qos_checks(conn, data, now)
        epoch = reset_epoch(conn)
    return {"status": "ok", "id": cursor.lastrowid, "alerts": alerts, "reset_epoch": epoch}


@app.get("/api/metrics/latest")
def metrics_latest():
    now = utc_now()
    with database() as conn:
        rows = latest_rows(conn)
    devices = []
    for row in rows:
        record = row_to_record(row)
        age = (now - datetime.fromisoformat(record["timestamp"])).total_seconds()
        record["last_seen"] = record["timestamp"]
        record["seconds_since_seen"] = round(age, 1)
        record["status"] = "ONLINE" if age <= ONLINE_WINDOW_SECONDS else "OFFLINE"
        devices.append(record)
    return {
        "devices": devices,
        "online_count": sum(d["status"] == "ONLINE" for d in devices),
        "total_count": len(devices),
    }


@app.get("/api/metrics/history")
def metrics_history(minutes: int = Query(15, ge=1, le=1440)):
    cutoff = iso(utc_now() - timedelta(minutes=minutes))
    with database() as conn:
        rows = conn.execute(
            "SELECT * FROM traffic_logs WHERE timestamp >= ? ORDER BY id", (cutoff,)
        ).fetchall()
    return {"minutes": minutes, "records": [row_to_record(r) for r in rows]}


@app.get("/api/metrics/summary")
def metrics_summary():
    summary = {
        dept: {"department": dept, "device_count": 0, "total_sent_mb": 0.0,
               "total_recv_mb": 0.0, "avg_upload_kbps": 0.0, "avg_download_kbps": 0.0,
               "avg_throughput_kbps": 0.0}
        for dept in DEPARTMENTS
    }
    with database() as conn:
        newest = latest_rows(conn)
        averages = conn.execute(
            "SELECT department, AVG(upload_kbps) AS up, AVG(download_kbps) AS down "
            "FROM traffic_logs GROUP BY department"
        ).fetchall()
    # Totals are running counters, so only the newest value per device is added up.
    for row in newest:
        item = summary[row["department"]]
        item["device_count"] += 1
        item["total_sent_mb"] += row["total_sent_mb"]
        item["total_recv_mb"] += row["total_recv_mb"]
    for row in averages:
        item = summary[row["department"]]
        item["avg_upload_kbps"] = row["up"]
        item["avg_download_kbps"] = row["down"]
        item["avg_throughput_kbps"] = row["up"] + row["down"]
    for item in summary.values():
        for key, value in item.items():
            if isinstance(value, float):
                item[key] = round(value, 2)
    return {"departments": list(summary.values())}


@app.get("/api/alerts")
def alerts():
    with database() as conn:
        rows = conn.execute("SELECT * FROM qos_alerts ORDER BY id DESC LIMIT 20").fetchall()
    return {"alerts": [dict(r) for r in rows]}


@app.post("/api/reset")
def reset():
    with database() as conn:
        logs = conn.execute("DELETE FROM traffic_logs").rowcount
        cleared = conn.execute("DELETE FROM qos_alerts").rowcount
        epoch = reset_epoch(conn) + 1
        conn.execute(f"PRAGMA user_version = {int(epoch)}")
    log.info("Demo data reset: %s logs, %s alerts removed", logs, cleared)
    return {"status": "reset", "deleted_logs": logs, "deleted_alerts": cleared, "reset_epoch": epoch}


if __name__ == "__main__":
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description="NetQoS-Campus collector")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    uvicorn.run(app, host=args.host, port=args.port, access_log=False)
