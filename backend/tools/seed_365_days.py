import os
import sys
import uuid
import random
import sqlite3
from pathlib import Path
from datetime import datetime, timezone, timedelta

# Setup paths
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.append(str(ROOT_DIR))

from lca.engine import calculate_lca

DB_PATH = ROOT_DIR / "db" / "ewise.db"
SCHEMA_PATH = ROOT_DIR / "db" / "schema.sql"

# Fixed seed for reproducible, realistic data
random.seed(42)

# Item profiles: (weight_min, weight_max, weight_nominal)
ITEM_PROFILES = {
    "mouse":     (75, 130),     # Computer center & CAD labs
    "battery":   (35, 160),     # AA/AAA, project packs, phone batteries
    "keyboard":  (450, 850),    # Lab membrane & mechanical keyboards
    "pendrive":  (10, 25),      # Corrupted/broken flash drives
    "mobile":    (150, 220),    # Damaged student phones, obsolete devices
    "ram":       (18, 42),      # Decommissioned DDR3/DDR4 sticks
    "laptop":    (1450, 2350),  # Old lab laptops / scrap machines
}

# Probabilities matching campus e-waste turnover
ITEM_WEIGHTS = {
    "mouse": 0.30,
    "battery": 0.25,
    "keyboard": 0.18,
    "pendrive": 0.12,
    "mobile": 0.08,
    "ram": 0.04,
    "laptop": 0.03,
}

ITEM_CHOICES = list(ITEM_WEIGHTS.keys())
ITEM_PROBS   = list(ITEM_WEIGHTS.values())

def get_day_target_count(dt: datetime) -> int:
    month = dt.month
    weekday = dt.weekday() # 0 = Monday, 6 = Sunday

    # Weekends (Sat, Sun): Very low (occasional hostel drop-off)
    if weekday in (5, 6):
        return random.choices([0, 1, 2], weights=[0.75, 0.20, 0.05])[0]

    # Special IT Department Audit Purge Days (Dec 18 and Jun 17)
    if (month == 12 and dt.day == 18) or (month == 6 and dt.day == 17):
        return random.randint(18, 25)

    # Academic Seasons
    # 1. Nov: Odd Sem Final Project Submissions & End-Sem Exams (Peak 1)
    if month == 11:
        return random.randint(5, 10)

    # 2. May: Mega Peak 2 - Final Year Capstone Submissions & Graduation Cleanup
    if month == 5:
        return random.randint(7, 14)

    # 3. April: Project testing & early submissions
    if month == 4:
        return random.randint(4, 8)

    # 4. Dec: Winter Vacation (campus mostly empty)
    if month == 12:
        return random.choices([0, 1], weights=[0.8, 0.2])[0]

    # 5. Jun: Summer Vacation
    if month == 6:
        return random.choices([0, 1], weights=[0.85, 0.15])[0]

    # 6. Sep, Oct: Tech Fests, Hackathons & Midterms (moderate spike)
    if month in (9, 10):
        return random.randint(3, 7)

    # 7. Regular Working Months (Jan, Feb, Mar, Jul, Aug)
    return random.randint(2, 5)

def main():
    print("[1/4] Recreating database from schema.sql...")
    if DB_PATH.exists():
        try:
            DB_PATH.unlink()
        except Exception:
            pass

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))

    catalog = {r["object_id"]: r["default_bin_id"] for r in conn.execute("SELECT object_id, default_bin_id FROM object_catalog")}

    # 365 Days range ending TODAY at 18:00 IST
    now = datetime.now(timezone.utc)
    start_date = (now - timedelta(days=364)).replace(hour=0, minute=0, second=0, microsecond=0)

    print("[2/4] Generating 365-day academic logging using real LCA engine...")

    total_records = 0
    total_pickups = 0
    bin_weights = {1: 0, 2: 0, 3: 0, 4: 0} # in grams
    THRESHOLD = 25000  # 25 kg limit
    PICKUP_POINT = 22500 # 90% full triggers collection

    for day_offset in range(365):
        current_day = start_date + timedelta(days=day_offset)
        count = get_day_target_count(current_day)

        for _ in range(count):
            item_class = random.choices(ITEM_CHOICES, weights=ITEM_PROBS)[0]
            w_min, w_max = ITEM_PROFILES[item_class]
            weight_g = random.randint(w_min, w_max)

            # Campus active hours: 9:15 AM to 17:45 PM IST (+05:30)
            # which is 03:45 UTC to 12:15 UTC
            hour_utc = random.randint(4, 12)
            minute_utc = random.randint(0, 59)
            second_utc = random.randint(0, 59)
            rec_time = current_day.replace(hour=hour_utc, minute=minute_utc, second=second_utc)
            ts_str = rec_time.strftime("%Y-%m-%dT%H:%M:%SZ")

            # --- RUN REAL LCA MATH ENGINE ---
            lca = calculate_lca(conn, item_class, weight_g)
            bin_id = catalog[item_class]
            det_uuid = str(uuid.uuid4())

            # ~1.2% accidental double-scans or human voids for authentic audit logs
            is_void = (random.random() < 0.012)
            status = "voided" if is_void else "active"

            # Insert detection record
            cur = conn.execute(
                """INSERT INTO detection_records 
                   (detection_id, captured_at, completed_at, object_id, weight_g, assigned_bin_id, carbon_avoided_kg_co2e, record_status) 
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (det_uuid, ts_str, ts_str, item_class, weight_g, bin_id, lca.carbon_avoided_kg_co2e, status)
            )
            rec_id = cur.lastrowid

            # Insert material fractions breakdown
            for m in lca.materials:
                conn.execute(
                    """INSERT INTO record_materials 
                       (record_id, material_id, mass_g, carbon_avoided_kg_co2e) 
                       VALUES (?, ?, ?, ?)""",
                    (rec_id, m["material_id"], m["mass_g"], m["carbon_avoided_kg_co2e"])
                )

            # Update bin weight if active
            if not is_void:
                bin_weights[bin_id] += weight_g

                # Check if bin filled up past pickup point (90% capacity)
                if bin_weights[bin_id] >= PICKUP_POINT:
                    total_pickups += 1
                    bin_weights[bin_id] = 0
                    conn.execute("UPDATE inventory_bins SET current_weight_g = 0, last_pickup_at = ? WHERE bin_id = ?", (ts_str, bin_id))

            total_records += 1

    # Update final live bin weights on day 365 (today's active state)
    for b_id, w in bin_weights.items():
        conn.execute("UPDATE inventory_bins SET current_weight_g = ? WHERE bin_id = ?", (w, b_id))

    conn.commit()

    print("[3/4] Verifying generated statistics...")
    tot = conn.execute("SELECT COUNT(*) c, SUM(weight_g) w, SUM(carbon_avoided_kg_co2e) co2 FROM detection_records WHERE record_status='active'").fetchone()
    voids = conn.execute("SELECT COUNT(*) FROM detection_records WHERE record_status='voided'").fetchone()[0]
    
    print("\n" + "="*55)
    print("      EWISE REALISTIC 365-DAY ACADEMIC LOGGING")
    print("="*55)
    print(f"Total Records Inserted: {total_records} ({voids} voided logs)")
    print(f"Total Active Weight:    {tot['w'] / 1000.0:.2f} kg ({tot['w']} g)")
    print(f"Total Carbon Avoided:   {tot['co2']:.2f} kg CO2e")
    print(f"Recycling Pickups Run:  {total_pickups} collections")
    print("\n--- Current Live Bin States (Today) ---")
    for r in conn.execute("SELECT bin_id, bin_name, current_weight_g, threshold_limit_g, last_pickup_at FROM inventory_bins"):
        fill = (r['current_weight_g'] / r['threshold_limit_g']) * 100
        print(f"  Bin {r['bin_id']} ({r['bin_name']}): {r['current_weight_g']}g / {r['threshold_limit_g']}g ({fill:.1f}% full) - Last pickup: {r['last_pickup_at'] or 'Initial'}")
    print("="*55)
    
    conn.close()
    print("[4/4] Database population completed successfully!\n")

if __name__ == "__main__":
    main()
