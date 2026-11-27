import os
import shutil
import json

BASE_DIR = r"C:\desktop\onmt_pedagogique"

print(f"Setting up target architecture in {BASE_DIR}...")

# 1. Directories list
dirs_to_create = [
    os.path.join(BASE_DIR, "config"),
    os.path.join(BASE_DIR, "data", "raw"),
    os.path.join(BASE_DIR, "data", "synthetic"),
    os.path.join(BASE_DIR, "notebooks"),
    os.path.join(BASE_DIR, "src", "data"),
    os.path.join(BASE_DIR, "src", "semantic"),
    os.path.join(BASE_DIR, "src", "security"),
    os.path.join(BASE_DIR, "src", "audit"),
    os.path.join(BASE_DIR, "src", "llm"),
    os.path.join(BASE_DIR, "src", "agents"),
    os.path.join(BASE_DIR, "src", "monitoring"),
    os.path.join(BASE_DIR, "src", "reports"),
    os.path.join(BASE_DIR, "src", "api"),
    os.path.join(BASE_DIR, "app"),
    os.path.join(BASE_DIR, "tests"),
    os.path.join(BASE_DIR, "eval"),
    os.path.join(BASE_DIR, "docs"),
]

for d in dirs_to_create:
    os.makedirs(d, exist_ok=True)
print("Created all directory paths.")

# 2. Move raw data
raw_moves = [
    ("world_bank", os.path.join(BASE_DIR, "data", "raw", "world_bank")),
    ("hotel_bookings", os.path.join(BASE_DIR, "data", "raw", "hotel_bookings")),
    ("openflights", os.path.join(BASE_DIR, "data", "raw", "openflights")),
]

for src_name, dst_path in raw_moves:
    src_path = os.path.join(BASE_DIR, "data", src_name)
    if os.path.exists(src_path) and not os.path.exists(dst_path):
        print(f"Moving raw data {src_name} -> {dst_path}")
        shutil.move(src_path, dst_path)
    elif os.path.exists(src_path) and os.path.exists(dst_path):
        shutil.copytree(src_path, dst_path, dirs_exist_ok=True)

# 3. Move synthetic data from data/processed to data/synthetic
proc_dir = os.path.join(BASE_DIR, "data", "processed")
synth_dir = os.path.join(BASE_DIR, "data", "synthetic")
if os.path.exists(proc_dir):
    for f in os.listdir(proc_dir):
        s_file = os.path.join(proc_dir, f)
        d_file = os.path.join(synth_dir, f)
        shutil.copy2(s_file, d_file)
    print(f"Copied all files from {proc_dir} to {synth_dir}")

# 4. Copy / Rename DuckDB database to warehouse.duckdb
onmt_db = os.path.join(BASE_DIR, "data", "onmt.duckdb")
warehouse_db = os.path.join(BASE_DIR, "data", "warehouse.duckdb")
if os.path.exists(onmt_db) and not os.path.exists(warehouse_db):
    shutil.copy2(onmt_db, warehouse_db)
    print(f"Created {warehouse_db} from {onmt_db}")

# 5. Move / Copy evaluation & test files to eval/ and tests/
eval_dir = os.path.join(BASE_DIR, "eval")
test_files = ["questions_gold.jsonl", "questions_pieges.jsonl", "anomalies.json", "external_upload.csv"]
for tf in test_files:
    tf_path = os.path.join(BASE_DIR, "tests", tf)
    if os.path.exists(tf_path):
        shutil.copy2(tf_path, os.path.join(eval_dir, tf))
        # Keep anomalies and external_upload in synthetic too
        if tf in ["anomalies.json", "external_upload.csv"]:
            shutil.copy2(tf_path, os.path.join(synth_dir, tf))
print("Aligned eval/ and tests/ files.")

# 6. Copy generator & downloader to src/data/
if os.path.exists(os.path.join(BASE_DIR, "download_data.py")):
    shutil.copy2(os.path.join(BASE_DIR, "download_data.py"), os.path.join(BASE_DIR, "src", "data", "downloader.py"))
if os.path.exists(os.path.join(BASE_DIR, "generate_data.py")):
    shutil.copy2(os.path.join(BASE_DIR, "generate_data.py"), os.path.join(BASE_DIR, "src", "data", "generator.py"))

# 7. Create __init__.py files in all python packages
for root, dirs, files in os.walk(os.path.join(BASE_DIR, "src")):
    init_path = os.path.join(root, "__init__.py")
    if not os.path.exists(init_path):
        with open(init_path, "w", encoding="utf-8") as f:
            pass

for pkg in [os.path.join(BASE_DIR, "config"), os.path.join(BASE_DIR, "tests"), os.path.join(BASE_DIR, "eval")]:
    init_path = os.path.join(pkg, "__init__.py")
    if not os.path.exists(init_path):
        with open(init_path, "w", encoding="utf-8") as f:
            pass

print("Added all __init__.py files.")
