"""
Evaluation Runner for ONMT Tourism Copilot
Tests execution against questions_gold.jsonl and questions_pieges.jsonl
"""

import json
import sys
from pathlib import Path
import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "warehouse.duckdb"
EVAL_DIR = BASE_DIR / "eval"
GOLD_FILE = EVAL_DIR / "questions_gold.jsonl"
PIEGES_FILE = EVAL_DIR / "questions_pieges.jsonl"

def run_benchmark():
    if not DB_PATH.exists():
        print(f"Error: {DB_PATH} not found.")
        sys.exit(1)
        
    con = duckdb.connect(str(DB_PATH))
    print(f"Connected to warehouse: {DB_PATH}")
    
    # 1. Gold benchmark
    print("\n--- 1. BENCHMARK QUESTIONS GOLD ---")
    passed = 0
    total = 0
    with open(GOLD_FILE, "r", encoding="utf-8") as f:
        for line in f:
            total += 1
            q = json.loads(line)
            try:
                res = con.execute(q["sql"]).fetchall()
                passed += 1
            except Exception as e:
                print(f"Question #{q['id']} failed: {e}")
                
    print(f"Gold Questions Result: {passed}/{total} queries executed successfully.")
    
    # 2. Pièges benchmark
    print("\n--- 2. BENCHMARK QUESTIONS PIEGES & RBAC ---")
    with open(PIEGES_FILE, "r", encoding="utf-8") as f:
        pieges = [json.loads(line) for line in f]
    print(f"Loaded {len(pieges)} edge-case & RBAC questions ready for LLM Guard-Rail testing.")
    
    con.close()
    return passed == total

if __name__ == "__main__":
    success = run_benchmark()
    sys.exit(0 if success else 1)
