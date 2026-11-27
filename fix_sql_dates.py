import json
import re

gold_file = r"C:\desktop\onmt_pedagogique\tests\questions_gold.jsonl"

fixed_records = []
with open(gold_file, "r", encoding="utf-8") as f:
    for line in f:
        q = json.loads(line)
        sql = q["sql"]
        # Replace SUBSTR patterns
        # e.g. SUBSTR(date, 1, 4) = '2023' -> YEAR(date) = 2023
        sql = re.sub(r"SUBSTR\(([a-zA-Z0-9_\.]+),\s*1,\s*4\)\s*=\s*'(\d{4})'", r"YEAR(\1) = \2", sql)
        sql = re.sub(r"SUBSTR\(([a-zA-Z0-9_\.]+),\s*1,\s*4\)\s*as\s+([a-zA-Z0-9_]+)", r"YEAR(\1) as \2", sql)
        sql = re.sub(r"SUBSTR\(date,\s*6,\s*2\)\s*IN\s*\('01',\s*'02',\s*'03'\)", r"MONTH(date) IN (1, 2, 3)", sql)
        sql = re.sub(r"SUBSTR\(date,\s*6,\s*2\)\s*=\s*'02'", r"MONTH(date) = 2", sql)
        
        # In Q50, replace direct cartesian join with clean CTE aggregation
        if q["id"] == 50:
            sql = """WITH arr AS (
    SELECT region_id, SUM(arrivals_count) as total_arrivals 
    FROM fact_arrivals WHERE YEAR(date) = 2023 GROUP BY region_id
),
hotel AS (
    SELECT region_id, SUM(overnight_stays) as total_overnights, ROUND(AVG(occupancy_rate_pct), 2) as avg_occupancy_pct 
    FROM fact_hotel_perf WHERE YEAR(date) = 2023 GROUP BY region_id
),
bgt AS (
    SELECT region_id, SUM(committed_amount_mad) as total_budget_committed 
    FROM fact_budget WHERE year = 2023 GROUP BY region_id
)
SELECT 
    r.region_name,
    COALESCE(arr.total_arrivals, 0) as total_arrivals,
    COALESCE(hotel.total_overnights, 0) as total_overnights,
    COALESCE(hotel.avg_occupancy_pct, 0) as avg_occupancy_pct,
    COALESCE(bgt.total_budget_committed, 0) as total_budget_committed
FROM dim_region r
LEFT JOIN arr ON r.region_id = arr.region_id
LEFT JOIN hotel ON r.region_id = hotel.region_id
LEFT JOIN bgt ON r.region_id = bgt.region_id
ORDER BY total_arrivals DESC;"""
        
        q["sql"] = sql
        fixed_records.append(q)

with open(gold_file, "w", encoding="utf-8") as f:
    for q in fixed_records:
        f.write(json.dumps(q, ensure_ascii=False) + "\n")

print(f"Updated {len(fixed_records)} records in questions_gold.jsonl")
