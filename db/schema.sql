-- Minimal EWISE Database Schema
-- Simplified per user request to remove enterprise tracking cruft.

CREATE TABLE IF NOT EXISTS recycling_partners (
    partner_id   INTEGER PRIMARY KEY,
    partner_name TEXT    NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS inventory_bins (
    bin_id              INTEGER PRIMARY KEY,
    bin_name            TEXT    NOT NULL UNIQUE,
    color_code          TEXT    NOT NULL,
    current_weight_g    INTEGER NOT NULL DEFAULT 0,
    threshold_limit_g   INTEGER NOT NULL DEFAULT 25000,
    assigned_partner_id INTEGER REFERENCES recycling_partners(partner_id),
    last_pickup_at      TEXT
);

CREATE TABLE IF NOT EXISTS object_catalog (
    object_id      TEXT PRIMARY KEY,
    display_name   TEXT NOT NULL,
    default_bin_id INTEGER NOT NULL REFERENCES inventory_bins(bin_id)
);

CREATE TABLE IF NOT EXISTS materials (
    material_id              TEXT PRIMARY KEY,
    display_name             TEXT NOT NULL,
    virgin_emission_factor   REAL NOT NULL,
    recycled_emission_factor REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS component_materials (
    object_id     TEXT    NOT NULL REFERENCES object_catalog(object_id),
    material_id   TEXT    NOT NULL REFERENCES materials(material_id),
    mass_fraction REAL    NOT NULL,
    recovery_rate REAL    NOT NULL,
    PRIMARY KEY(object_id, material_id)
);

CREATE TABLE IF NOT EXISTS detection_records (
    record_id              INTEGER PRIMARY KEY,
    detection_id           TEXT    NOT NULL UNIQUE,
    captured_at            TEXT    NOT NULL,
    completed_at           TEXT    NOT NULL,
    object_id              TEXT    NOT NULL REFERENCES object_catalog(object_id),
    weight_g               INTEGER NOT NULL,
    assigned_bin_id        INTEGER NOT NULL REFERENCES inventory_bins(bin_id),
    carbon_avoided_kg_co2e REAL    NOT NULL,
    record_status          TEXT    NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS record_materials (
    record_id              INTEGER NOT NULL REFERENCES detection_records(record_id),
    material_id            TEXT    NOT NULL REFERENCES materials(material_id),
    mass_g                 REAL    NOT NULL,
    carbon_avoided_kg_co2e REAL    NOT NULL,
    PRIMARY KEY (record_id, material_id)
);

CREATE INDEX IF NOT EXISTS ix_det_status_time ON detection_records(record_status, completed_at);

BEGIN TRANSACTION;

INSERT OR IGNORE INTO recycling_partners (partner_id, partner_name) VALUES 
(1, 'Ecosmart Recycling'),
(2, 'GreenTech Processors'),
(3, 'TerraCycle India');

INSERT OR IGNORE INTO inventory_bins (bin_id, bin_name, color_code, current_weight_g, threshold_limit_g, assigned_partner_id) VALUES 
(1, 'Battery Bin', '#E53935', 0, 25000, 1),
(2, 'PCB Bin', '#FF8F00', 0, 25000, 2),
(3, 'Storage Bin', '#43A047', 0, 25000, 2),
(4, 'Mixed Bin', '#9C27B0', 0, 25000, 3);

INSERT OR IGNORE INTO object_catalog (object_id, display_name, default_bin_id) VALUES 
('mobile', 'Mobile', 4),
('laptop', 'Laptop', 4),
('keyboard', 'Keyboard', 4),
('mouse', 'Mouse', 4),
('ram', 'RAM', 2),
('battery', 'Battery', 1),
('pendrive', 'Pendrive', 3);

INSERT OR IGNORE INTO materials (material_id, display_name, virgin_emission_factor, recycled_emission_factor) VALUES 
('copper', 'Copper', 3.50, 0.60),
('gold', 'Gold', 19000.0, 1200.0),
('silver', 'Silver', 196.0, 20.0),
('palladium', 'Palladium', 3880.0, 300.0),
('aluminium', 'Aluminium', 11.50, 0.60),
('steel', 'Steel (ferrous)', 2.00, 0.70),
('tin', 'Tin (solder)', 17.10, 2.20),
('plastics_abs', 'ABS/PC Plastic', 3.50, 1.30),
('plastics_pvc', 'PVC Insulation', 2.90, 1.20),
('fiberglass_epoxy', 'FR-4 Fiberglass', 8.10, 7.00),
('cobalt', 'Cobalt', 8.30, 2.50),
('lithium', 'Lithium', 15.00, 5.00),
('nickel', 'Nickel', 13.00, 3.50),
('graphite', 'Graphite', 5.00, 1.50),
('ndfeb_magnet', 'NdFeB Magnet', 42.00, 12.00);

INSERT OR IGNORE INTO component_materials (object_id, material_id, mass_fraction, recovery_rate) VALUES 
('mobile', 'plastics_abs', 0.35, 0.50),
('mobile', 'aluminium', 0.20, 0.90),
('mobile', 'copper', 0.15, 0.95),
('mobile', 'cobalt', 0.05, 0.90),
('mobile', 'lithium', 0.02, 0.50),
('mobile', 'gold', 0.0003, 0.90),
('mobile', 'silver', 0.001, 0.85),
('laptop', 'aluminium', 0.40, 0.90),
('laptop', 'plastics_abs', 0.30, 0.50),
('laptop', 'copper', 0.10, 0.95),
('laptop', 'steel', 0.05, 0.90),
('laptop', 'cobalt', 0.03, 0.90),
('laptop', 'lithium', 0.01, 0.50),
('laptop', 'gold', 0.0001, 0.90),
('keyboard', 'plastics_abs', 0.80, 0.50),
('keyboard', 'steel', 0.05, 0.90),
('keyboard', 'copper', 0.05, 0.95),
('keyboard', 'aluminium', 0.02, 0.90),
('mouse', 'plastics_abs', 0.85, 0.50),
('mouse', 'copper', 0.05, 0.95),
('mouse', 'steel', 0.02, 0.90),
('mouse', 'aluminium', 0.01, 0.90),
('ram', 'copper', 0.11, 0.95),
('ram', 'gold', 0.0006, 0.92),
('ram', 'silver', 0.0006, 0.85),
('ram', 'tin', 0.02, 0.70),
('ram', 'aluminium', 0.01, 0.90),
('ram', 'plastics_abs', 0.05, 0.50),
('ram', 'fiberglass_epoxy', 0.45, 0.00),
('battery', 'cobalt', 0.12, 0.90),
('battery', 'lithium', 0.025, 0.50),
('battery', 'nickel', 0.06, 0.90),
('battery', 'copper', 0.12, 0.90),
('battery', 'aluminium', 0.12, 0.90),
('battery', 'graphite', 0.14, 0.30),
('battery', 'plastics_abs', 0.07, 0.30),
('battery', 'steel', 0.05, 0.90),
('pendrive', 'plastics_abs', 0.50, 0.50),
('pendrive', 'fiberglass_epoxy', 0.20, 0.00),
('pendrive', 'steel', 0.10, 0.90),
('pendrive', 'copper', 0.05, 0.95),
('pendrive', 'gold', 0.0002, 0.90);

COMMIT;
