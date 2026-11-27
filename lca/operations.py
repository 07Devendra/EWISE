import sqlite3
from typing import Callable

from db.connection import utc_now
from lca.engine import calculate_lca


def ingest_detection(conn: sqlite3.Connection, label: str, weight_g: int, detection_id: str, publish_cb: Callable[[str, dict], None]):
    obj = conn.execute("SELECT * FROM object_catalog WHERE object_id = ?", (label,)).fetchone()
    if not obj or not (1 <= weight_g <= 10000): return
    ts, bin_id = utc_now(), obj["default_bin_id"]
    lca = calculate_lca(conn, label, weight_g)
    rec_id = conn.execute(
        "INSERT INTO detection_records (detection_id, captured_at, completed_at, object_id, weight_g, assigned_bin_id, carbon_avoided_kg_co2e) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (detection_id, ts, ts, label, weight_g, bin_id, lca.carbon_avoided_kg_co2e)
    ).lastrowid
    for m in lca.materials:
        conn.execute("INSERT INTO record_materials (record_id, material_id, mass_g, carbon_avoided_kg_co2e) VALUES (?, ?, ?, ?)",
                     (rec_id, m["material_id"], m["mass_g"], m["carbon_avoided_kg_co2e"]))
    conn.execute("UPDATE inventory_bins SET current_weight_g = current_weight_g + ? WHERE bin_id = ?", (weight_g, bin_id))
    bin_inf = conn.execute("SELECT bin_name, color_code FROM inventory_bins WHERE bin_id = ?", (bin_id,)).fetchone()
    publish_cb("detection_completed", {
        "detection_id": detection_id, "record_id": rec_id, "item_class": label,
        "display_name": obj["display_name"], "weight_g": weight_g, "carbon_avoided_kg_co2e": lca.carbon_avoided_kg_co2e,
        "bin_id": bin_id, "bin_name": bin_inf["bin_name"], "color_code": bin_inf["color_code"]
    })

def do_pickup(conn: sqlite3.Connection, bin_id: int):
    conn.execute("UPDATE inventory_bins SET current_weight_g = 0, last_pickup_at = ? WHERE bin_id = ?", (utc_now(), bin_id))

def do_void(conn: sqlite3.Connection, detection_id: str) -> bool:
    r = conn.execute("SELECT record_id, assigned_bin_id, weight_g FROM detection_records WHERE detection_id = ? AND record_status = 'active'", (detection_id,)).fetchone()
    if r:
        conn.execute("UPDATE detection_records SET record_status = 'voided' WHERE record_id = ?", (r["record_id"],))
        conn.execute("UPDATE inventory_bins SET current_weight_g = MAX(0, current_weight_g - ?) WHERE bin_id = ?", (r["weight_g"], r["assigned_bin_id"]))
        return True
    return False

def do_edit(conn: sqlite3.Connection, detection_id: str, new_class: str, new_weight_g: int) -> bool:
    r = conn.execute("SELECT * FROM detection_records WHERE detection_id = ?", (detection_id,)).fetchone()
    if not r or r["record_status"] != "active": return False
    obj = conn.execute("SELECT * FROM object_catalog WHERE object_id = ?", (new_class,)).fetchone()
    if not obj: return False
    lca = calculate_lca(conn, new_class, new_weight_g)
    conn.execute("UPDATE inventory_bins SET current_weight_g = MAX(0, current_weight_g - ?) WHERE bin_id = ?", (r["weight_g"], r["assigned_bin_id"]))
    conn.execute("UPDATE inventory_bins SET current_weight_g = current_weight_g + ? WHERE bin_id = ?", (new_weight_g, obj["default_bin_id"]))
    conn.execute("UPDATE detection_records SET object_id=?, weight_g=?, assigned_bin_id=?, carbon_avoided_kg_co2e=? WHERE record_id=?", (new_class, new_weight_g, obj["default_bin_id"], lca.carbon_avoided_kg_co2e, r["record_id"]))
    conn.execute("DELETE FROM record_materials WHERE record_id = ?", (r["record_id"],))
    for m in lca.materials:
        conn.execute("INSERT INTO record_materials (record_id, material_id, mass_g, carbon_avoided_kg_co2e) VALUES (?, ?, ?, ?)", (r["record_id"], m["material_id"], m["mass_g"], m["carbon_avoided_kg_co2e"]))
    return True