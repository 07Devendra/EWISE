import sqlite3
from dataclasses import dataclass

@dataclass
class LcaResult:
    object_id: str
    weight_g: int
    carbon_avoided_kg_co2e: float
    materials: list[dict]

def calculate_lca(conn: sqlite3.Connection, object_id: str, weight_g: int) -> LcaResult:
    materials = []
    total_carbon = 0.0

    rows = conn.execute("""
        SELECT cm.material_id, cm.mass_fraction, cm.recovery_rate,
               m.virgin_emission_factor, m.recycled_emission_factor
        FROM component_materials cm
        JOIN materials m ON m.material_id = cm.material_id
        WHERE cm.object_id = ?
    """, (object_id,)).fetchall()

    for r in rows:
        mass_g = weight_g * r["mass_fraction"] * r["recovery_rate"]
        avoided_kg = (mass_g / 1000) * (r["virgin_emission_factor"] - r["recycled_emission_factor"])
        total_carbon += avoided_kg
        materials.append({
            "material_id": r["material_id"],
            "mass_g": mass_g,
            "carbon_avoided_kg_co2e": avoided_kg
        })

    return LcaResult(
        object_id=object_id,
        weight_g=weight_g,
        carbon_avoided_kg_co2e=total_carbon,
        materials=materials
    )
