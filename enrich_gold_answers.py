import json
import duckdb

db_path = r"C:\desktop\onmt_pedagogique\data\onmt.duckdb"
con = duckdb.connect(db_path)
gold_file = r"C:\desktop\onmt_pedagogique\tests\questions_gold.jsonl"

records = []
with open(gold_file, "r", encoding="utf-8") as f:
    for line in f:
        q = json.loads(line)
        res = con.execute(q["sql"]).fetchall()
        
        # Format result nicely
        if len(res) == 1 and len(res[0]) == 1:
            q["expected_answer"] = res[0][0]
        elif len(res) == 1:
            q["expected_answer"] = list(res[0])
        else:
            q["expected_answer"] = [list(r) for r in res]
            
        records.append(q)

with open(gold_file, "w", encoding="utf-8") as f:
    for q in records:
        f.write(json.dumps(q, ensure_ascii=False, default=str) + "\n")

print(f"Enriched {len(records)} questions in questions_gold.jsonl with real DuckDB answers!")
con.close()
