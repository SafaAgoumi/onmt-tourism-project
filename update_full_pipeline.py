import re
import json
import duckdb

script_path = r"C:\desktop\onmt_pedagogique\generate_data.py"

with open(script_path, "r", encoding="utf-8") as f:
    code = f.read()

# Replace all SUBSTR in SQL strings
code = re.sub(r"SUBSTR\(([a-zA-Z0-9_\.]+),\s*1,\s*4\)\s*=\s*'(\d{4})'", r"YEAR(\1) = \2", code)
code = re.sub(r"SUBSTR\(([a-zA-Z0-9_\.]+),\s*1,\s*4\)\s*as\s+([a-zA-Z0-9_]+)", r"YEAR(\1) as \2", code)
code = re.sub(r"SUBSTR\(date,\s*6,\s*2\)\s*IN\s*\('01',\s*'02',\s*'03'\)", r"MONTH(date) IN (1, 2, 3)", code)
code = re.sub(r"SUBSTR\(date,\s*6,\s*2\)\s*=\s*'02'", r"MONTH(date) = 2", code)

with open(script_path, "w", encoding="utf-8") as f:
    f.write(code)

print("generate_data.py updated with proper DuckDB YEAR/MONTH functions.")
