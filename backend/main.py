import cv2
import json
import uuid
import asyncio
import sqlite3
import threading
import time
from pathlib import Path
from collections import Counter, deque
from datetime import datetime, timezone, timedelta
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Depends
from fastapi.responses import StreamingResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from ultralytics import YOLO

import sys; sys.path.append(str(Path(__file__).parent.parent))
from db.connection import get_conn, db_dep, write_tx, utc_now
from lca.operations import ingest_detection, do_pickup, do_void, do_edit

# --- CONFIG ---
ROOT_DIR    = Path(__file__).parent.parent
MODEL_OBJ   = str(ROOT_DIR / "model" / "object_model.pt")
MODEL_DIG   = str(ROOT_DIR / "model" / "digit_model.pt")
CONFIG_PATH = ROOT_DIR / "config.json"
IST_SHIFT   = '+05:30'
IST         = timezone(timedelta(hours=5, minutes=30))

def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text())

# --- SSE EVENT HUB ---
class EventHub:
    def __init__(self):
        self.queues, self.loop, self.lock = [], None, threading.Lock()

    def publish(self, name: str, data: dict):
        data.setdefault("timestamp", utc_now())
        msg = f"event: {name}\ndata: {json.dumps(data, default=str)}\n\n"
        def _put():
            with self.lock:
                for q in self.queues:
                    try: q.put_nowait(msg)
                    except asyncio.QueueFull: pass
        if self.loop and self.loop.is_running(): self.loop.call_soon_threadsafe(_put)
        else: _put()

    async def subscribe(self):
        q = asyncio.Queue(maxsize=50)
        with self.lock: self.queues.append(q)
        try:
            while True: yield await q.get()
        finally:
            with self.lock:
                if q in self.queues: self.queues.remove(q)

hub          = EventHub()
telemetry    = {"state": "OFFLINE", "winner": "None", "empty": 1, "weight_stable": None}
frame_buffer = None

# --- CAMERA: non-blocking thread that keeps latest frame ---
def make_camera(src):
    state = [None]
    def _loop():
        cap = cv2.VideoCapture(src)
        while True:
            ok, f = cap.read()
            if ok: state[0] = f
            else:  time.sleep(0.1)
    threading.Thread(target=_loop, daemon=True).start()
    return state

# --- OCR: read weight digits from LCD crop ---
def read_weight(digit_model, frame, x1, y1, x2, y2):
    crop = frame[y1:y2, x1:x2]
    if crop.size == 0: return None
    boxes  = digit_model(crop, verbose=False)[0].boxes
    digits = sorted([(int(b.xyxy[0][0]), digit_model.names[int(b.cls[0])]) for b in boxes if float(b.conf[0]) >= 0.5])
    s = "".join(ch for _, ch in digits if ch.isdigit())
    return int(s) if s else None

# --- VISION WORKER (background thread) ---
def vision_worker():
    global frame_buffer
    cfg = load_config()
    PX1, PY1, PX2, PY2 = cfg["platform_roi"]
    LX1, LY1, LX2, LY2 = cfg["lcd_roi"]
    cam_url             = cfg["camera_url"]

    print(f"[EWISE] Vision worker started → {cam_url}")
    try:
        obj_m, dig_m    = YOLO(MODEL_OBJ), YOLO(MODEL_DIG)
        cam             = make_camera(cam_url)
        state           = "IDLE"
        vote_buf        = deque(maxlen=10)
        weight_buf      = deque(maxlen=5)
        confirmed_label = ""
        detection_id    = ""
        removal_ctr     = 0

        while True:
            frame = cam[0]
            if frame is None:
                time.sleep(0.1); continue

            clean = frame.copy()

            # detect objects on platform
            detections = []
            crop = clean[PY1:PY2, PX1:PX2]
            if crop.size > 0:
                for box in obj_m(crop, verbose=False)[0].boxes:
                    if float(box.conf[0]) >= 0.70:
                        lbl = obj_m.names[int(box.cls[0])]
                        x1, y1, x2, y2 = map(int, box.xyxy[0])
                        detections.append((lbl, float(box.conf[0])))
                        cv2.rectangle(frame, (x1+PX1, y1+PY1), (x2+PX1, y2+PY1), (0, 255, 0), 2)

            is_empty = not detections

            # 5-state FSM
            if state == "IDLE":
                if not is_empty:
                    state = "VOTING"
                    vote_buf.clear()

            elif state == "VOTING":
                vote_buf.append(max(detections, key=lambda d: d[1])[0] if not is_empty else "")
                empty_ratio = vote_buf.count("") / len(vote_buf) if vote_buf else 0
                if empty_ratio > 0.8:
                    state = "IDLE"
                elif len(vote_buf) == 10:
                    top, count = Counter(v for v in vote_buf if v).most_common(1)[0]
                    if count / 10 >= 0.70:
                        confirmed_label = top
                        detection_id    = str(uuid.uuid4())
                        weight_buf.clear()
                        state, removal_ctr = "WAIT_STABLE_WEIGHT", 0

            elif state == "WAIT_STABLE_WEIGHT":
                cw = read_weight(dig_m, clean, LX1, LY1, LX2, LY2)
                if cw:
                    weight_buf.append(cw)
                    telemetry["weight_stable"] = cw
                    if len(weight_buf) == 5 and len(set(weight_buf)) == 1:
                        conn = get_conn()
                        try:
                            with write_tx(conn):
                                ingest_detection(conn, confirmed_label, weight_buf[0], detection_id, hub.publish)
                        finally:
                            conn.close()
                        state, removal_ctr = "WAIT_FOR_REMOVAL", 0
                elif is_empty:
                    removal_ctr += 1
                    if removal_ctr > 10: state = "IDLE"

            elif state == "WAIT_FOR_REMOVAL":
                if is_empty:
                    removal_ctr += 1
                    if removal_ctr >= 15:
                        telemetry["weight_stable"] = None
                        state = "IDLE"
                else:
                    removal_ctr = 0

            telemetry.update(
                state=state,
                winner=confirmed_label if state != "IDLE" else "None",
                empty=1 if is_empty else 0
            )
            ret, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if ret: frame_buffer = bytes(buf)

    except Exception as e:
        print(f"[EWISE] Vision worker crashed: {e}")


# --- FASTAPI APP ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    hub.loop = asyncio.get_event_loop()
    conn = get_conn()
    if not conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='detection_records'").fetchone():
        schema = ROOT_DIR / "db" / "schema.sql"
        if schema.exists():
            conn.executescript(schema.read_text(encoding="utf-8"))
    conn.close()
    threading.Thread(target=vision_worker, daemon=True).start()
    yield

app = FastAPI(title="EWISE", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# --- ROUTES ---
@app.get("/api/stream")
async def stream():
    return StreamingResponse(hub.subscribe(), media_type="text/event-stream")

@app.get("/api/video_feed")
async def video_feed(request: Request):
    async def generate():
        while not await request.is_disconnected():
            if frame_buffer is None:
                await asyncio.sleep(0.1)
                continue
            header = f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame_buffer)}\r\n\r\n".encode()
            yield header + frame_buffer + b"\r\n"
            await asyncio.sleep(0.04)
    return StreamingResponse(generate(), media_type="multipart/x-mixed-replace; boundary=frame")

@app.get("/api/telemetry")
def get_telemetry(): return telemetry

class EditRequest(BaseModel):
    item_class: str
    weight_g: int

@app.post("/api/detections/{detection_id}/edit")
def edit_record(detection_id: str, body: EditRequest, conn: sqlite3.Connection = Depends(db_dep)):
    with write_tx(conn):
        if not do_edit(conn, detection_id, body.item_class, body.weight_g):
            return {"status": "error"}
    hub.publish("record_edited", {"detection_id": detection_id})
    return {"status": "edited"}

@app.get("/api/current")
def current(conn: sqlite3.Connection = Depends(db_dep)):
    r = conn.execute(
        "SELECT r.*, c.display_name, c.object_id as item_class, b.bin_name, b.bin_id, b.color_code "
        "FROM detection_records r "
        "LEFT JOIN object_catalog c ON c.object_id = r.object_id "
        "LEFT JOIN inventory_bins b ON b.bin_id = r.assigned_bin_id "
        "WHERE r.record_status = 'active' ORDER BY r.completed_at DESC LIMIT 1"
    ).fetchone()
    if not r: return {"record": None}
    r_dict = dict(r)
    mats = conn.execute(
        "SELECT rm.material_id, rm.mass_g, rm.carbon_avoided_kg_co2e, m.display_name "
        "FROM record_materials rm JOIN materials m ON rm.material_id = m.material_id "
        "WHERE rm.record_id = ?", (r_dict["record_id"],)
    ).fetchall()
    return {"record": {**r_dict, "materials": [dict(m) for m in mats]}}

@app.get("/api/dashboard/timeseries")
def timeseries(days: int = 30, conn: sqlite3.Connection = Depends(db_dep)):
    if days <= 30:
        # Daily breakdown (7 or 30 points)
        start = (datetime.now(IST) - timedelta(days=days - 1)).date()
        db_rows = {r["day"]: r for r in conn.execute(
            f"SELECT date(r.completed_at, '{IST_SHIFT}') AS day, COUNT(*) AS count, "
            f"SUM(r.weight_g) AS weight_g, SUM(r.carbon_avoided_kg_co2e) AS carbon "
            f"FROM detection_records r WHERE record_status = 'active' "
            f"AND date(r.completed_at, '{IST_SHIFT}') >= ? GROUP BY day",
            (start.isoformat(),)
        )}
        labels, counts, weights, carbon, cumulative, running = [], [], [], [], [], 0.0
        for offset in range(days):
            cur = start + timedelta(days=offset)
            row = db_rows.get(cur.isoformat())
            co2 = round(row["carbon"], 2) if row else 0.0
            running += co2
            labels.append(cur.strftime("%d %b"))
            counts.append(int(row["count"]) if row else 0)
            weights.append(int(row["weight_g"]) if row else 0)
            carbon.append(co2)
            cumulative.append(round(running, 2))
        period_title = "Daily Trend"
        period_label = "Daily kg CO2e avoided"
        unit_label = "kg CO2e / day"

    elif days <= 90:
        # Weekly aggregation (~13 weeks)
        start = (datetime.now(IST) - timedelta(days=days - 1)).date()
        db_rows = {r["day"]: r for r in conn.execute(
            f"SELECT date(r.completed_at, '{IST_SHIFT}') AS day, COUNT(*) AS count, "
            f"SUM(r.weight_g) AS weight_g, SUM(r.carbon_avoided_kg_co2e) AS carbon "
            f"FROM detection_records r WHERE record_status = 'active' "
            f"AND date(r.completed_at, '{IST_SHIFT}') >= ? GROUP BY day",
            (start.isoformat(),)
        )}
        labels, counts, weights, carbon, cumulative, running = [], [], [], [], [], 0.0
        num_weeks = (days + 6) // 7
        now_date = datetime.now(IST).date()
        for w in range(num_weeks):
            w_start = start + timedelta(days=w * 7)
            w_end = min(w_start + timedelta(days=6), now_date)
            w_cnt, w_wt, w_co2 = 0, 0, 0.0
            cur = w_start
            while cur <= w_end:
                r = db_rows.get(cur.isoformat())
                if r:
                    w_cnt += int(r["count"])
                    w_wt  += int(r["weight_g"])
                    w_co2 += float(r["carbon"])
                cur += timedelta(days=1)
            running += w_co2
            labels.append(w_start.strftime("%d %b"))
            counts.append(w_cnt)
            weights.append(w_wt)
            carbon.append(round(w_co2, 2))
            cumulative.append(round(running, 2))
        period_title = "Weekly Trend"
        period_label = "Weekly kg CO2e avoided"
        unit_label = "kg CO2e / week"

    else:
        # Monthly aggregation (12-13 months for 365 days)
        start = (datetime.now(IST) - timedelta(days=days - 1)).date()
        db_rows = {r["m"]: r for r in conn.execute(
            f"SELECT strftime('%Y-%m', r.completed_at, '{IST_SHIFT}') AS m, COUNT(*) AS count, "
            f"SUM(r.weight_g) AS weight_g, SUM(r.carbon_avoided_kg_co2e) AS carbon "
            f"FROM detection_records r WHERE record_status = 'active' "
            f"AND date(r.completed_at, '{IST_SHIFT}') >= ? GROUP BY m ORDER BY m",
            (start.isoformat(),)
        )}
        labels, counts, weights, carbon, cumulative, running = [], [], [], [], [], 0.0
        cur_year, cur_m = start.year, start.month
        end_year, end_m = datetime.now(IST).year, datetime.now(IST).month
        while (cur_year < end_year) or (cur_year == end_year and cur_m <= end_m):
            m_key = f"{cur_year:04d}-{cur_m:02d}"
            m_date = datetime(cur_year, cur_m, 1)
            row = db_rows.get(m_key)
            co2 = round(row["carbon"], 2) if row else 0.0
            running += co2
            labels.append(m_date.strftime("%b '%y"))
            counts.append(int(row["count"]) if row else 0)
            weights.append(int(row["weight_g"]) if row else 0)
            carbon.append(co2)
            cumulative.append(round(running, 2))
            cur_m += 1
            if cur_m > 12:
                cur_m = 1
                cur_year += 1
        period_title = "Monthly Trend"
        period_label = "Monthly kg CO2e avoided"
        unit_label = "kg CO2e / month"

    return {
        "labels": labels,
        "period_title": period_title,
        "period_label": period_label,
        "unit_label": unit_label,
        "series": {
            "records": counts,
            "weight_g": weights,
            "carbon_avoided_kg_co2e": carbon,
            "carbon_cumulative_kg_co2e": cumulative
        }
    }

@app.get("/api/dashboard/materials")
def materials(conn: sqlite3.Connection = Depends(db_dep)):
    rows  = list(conn.execute(
        "SELECT m.material_id, m.display_name, SUM(rm.mass_g) AS mass_g, "
        "SUM(rm.carbon_avoided_kg_co2e) AS carbon "
        "FROM record_materials rm JOIN detection_records r ON r.record_id = rm.record_id "
        "JOIN materials m ON m.material_id = rm.material_id "
        "WHERE r.record_status = 'active' GROUP BY m.material_id ORDER BY carbon DESC"
    ))
    total = sum(r["carbon"] for r in rows) or 0.0
    return {
        "total_carbon_avoided_kg_co2e": round(total, 2),
        "materials": [{"material_id": r["material_id"], "display_name": r["display_name"],
                       "recovered_mass_g": round(r["mass_g"], 2),
                       "carbon_avoided_kg_co2e": round(r["carbon"], 2),
                       "share": round(r["carbon"] / total, 4) if total else 0.0} for r in rows]
    }

@app.get("/api/dashboard/records")
def records(days: int = 0, limit: int = 2000, conn: sqlite3.Connection = Depends(db_dep)):
    if days and days > 0:
        start = (datetime.now(IST) - timedelta(days=days - 1)).date()
        rows = list(conn.execute(
            f"SELECT r.record_id, r.detection_id, r.completed_at, r.weight_g, "
            f"r.carbon_avoided_kg_co2e, r.record_status, c.display_name, "
            f"b.bin_id, b.bin_name, b.color_code "
            f"FROM detection_records r "
            f"JOIN object_catalog c ON c.object_id = r.object_id "
            f"JOIN inventory_bins b ON b.bin_id = r.assigned_bin_id "
            f"WHERE date(r.completed_at, '{IST_SHIFT}') >= ? "
            f"ORDER BY r.completed_at DESC, r.record_id DESC LIMIT ?", (start.isoformat(), limit)
        ))
    else:
        rows = list(conn.execute(
            "SELECT r.record_id, r.detection_id, r.completed_at, r.weight_g, "
            "r.carbon_avoided_kg_co2e, r.record_status, c.display_name, "
            "b.bin_id, b.bin_name, b.color_code "
            "FROM detection_records r "
            "JOIN object_catalog c ON c.object_id = r.object_id "
            "JOIN inventory_bins b ON b.bin_id = r.assigned_bin_id "
            "ORDER BY r.completed_at DESC, r.record_id DESC LIMIT ?", (limit,)
        ))
    return {"count": len(rows), "records": [dict(r) for r in rows]}

@app.get("/api/dashboard/summary")
def summary(conn: sqlite3.Connection = Depends(db_dep)):
    tot = conn.execute(
        "SELECT COUNT(*) AS records, COALESCE(SUM(weight_g), 0) AS weight_g, "
        "COALESCE(SUM(carbon_avoided_kg_co2e), 0) AS carbon "
        "FROM detection_records WHERE record_status='active'"
    ).fetchone()
    month = conn.execute(
        f"SELECT COUNT(*) AS records, COALESCE(SUM(weight_g), 0) AS weight_g, "
        f"COALESCE(SUM(carbon_avoided_kg_co2e), 0) AS carbon "
        f"FROM detection_records WHERE record_status='active' "
        f"AND strftime('%Y-%m', completed_at, '{IST_SHIFT}') = strftime('%Y-%m', 'now', '{IST_SHIFT}')"
    ).fetchone()
    by_class = [
        {"display_name": r["display_name"], "records": r["c"],
         "weight_g": r["w"], "carbon_avoided_kg_co2e": round(r["co2"], 4)}
        for r in conn.execute(
            "SELECT c.display_name, COUNT(*) c, SUM(r.weight_g) w, SUM(r.carbon_avoided_kg_co2e) co2 "
            "FROM detection_records r JOIN object_catalog c ON c.object_id = r.object_id "
            "WHERE r.record_status='active' GROUP BY c.object_id"
        )
    ]
    return {
        "totals":     {"records": int(tot["records"]), "weight_g": int(tot["weight_g"]),
                       "weight_kg": round(tot["weight_g"] / 1000.0, 2),
                       "carbon_avoided_kg_co2e": round(tot["carbon"], 2)},
        "this_month": {"records": int(month["records"]), "weight_g": int(month["weight_g"]),
                       "carbon_avoided_kg_co2e": round(month["carbon"], 2)},
        "by_class":   by_class,
    }

@app.get("/api/dashboard/bins")
def bins_state(conn: sqlite3.Connection = Depends(db_dep)):
    def bin_dict(r):
        threshold = r["threshold_limit_g"] or 1
        fill = round(r["current_weight_g"] / threshold * 100, 1)
        return dict(r, fill_percent=fill, status="Full" if fill >= 90 else "Ok")
    rows = conn.execute("""
        SELECT b.*, p.partner_name 
        FROM inventory_bins b 
        LEFT JOIN recycling_partners p ON p.partner_id = b.assigned_partner_id 
        ORDER BY b.bin_id
    """)
    return {"bins": [bin_dict(r) for r in rows]}

@app.post("/api/bins/{bin_id}/pickup")
def pickup(bin_id: int, conn: sqlite3.Connection = Depends(db_dep)):
    with write_tx(conn): do_pickup(conn, bin_id)
    hub.publish("pickup_recorded", {"bin_id": bin_id})
    return {"status": "ok"}

@app.post("/api/detections/{detection_id}/void")
def void_record(detection_id: str, conn: sqlite3.Connection = Depends(db_dep)):
    with write_tx(conn):
        if do_void(conn, detection_id):
            hub.publish("record_voided", {"detection_id": detection_id})
    return {"status": "voided"}

@app.get("/")
def root(): return RedirectResponse(url="/static/index.html")

if (ROOT_DIR / "frontend").exists():
    app.mount("/static", StaticFiles(directory=str(ROOT_DIR / "frontend")), name="static")

if __name__ == "__main__":
    import subprocess, uvicorn
    calib_script = ROOT_DIR / "backend" / "tools" / "calibrate.py"
    if calib_script.exists():
        print("[EWISE] Auto-starting calibration window before server...")
        subprocess.run([sys.executable, str(calib_script)])
    uvicorn.run(app, host="0.0.0.0", port=8000)