import json
import duckdb
import os

db_path = r"C:\desktop\onmt_pedagogique\data\onmt.duckdb"
con = duckdb.connect(db_path)

gold_file = r"C:\desktop\onmt_pedagogique\tests\questions_gold.jsonl"

print("Testing all 50 gold questions on DuckDB...")
passed = 0
failed = 0

with open(gold_file, "r", encoding="utf-8") as f:
    for line in f:
        q = json.loads(line)
        sql = q["sql"]
        # In duckdb, convert any SUBSTR to CAST/LIKE or string cast if needed
        # Let's test as-is or adjust
        try:
            res = con.execute(sql).fetchall()
            passed += 1
            # print(f"Q{q['id']:02d}: OK -> {res[0] if res else 'empty'}")
        except Exception as e:
            failed += 1
            print(f"Q{q['id']:02d} FAILED: {sql}\n   Error: {e}")

print(f"\nVerification summary: {passed} PASSED, {failed} FAILED.")
con.close()
