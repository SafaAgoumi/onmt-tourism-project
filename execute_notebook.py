import json
import sys
import io
import contextlib
import os
from pathlib import Path

nb_path = Path(r"C:\desktop\onmt_pedagogique\notebooks\01_exploration_donnees.ipynb")
os.chdir(nb_path.parent) # Run from notebooks/ directory so relative paths work

with open(nb_path, "r", encoding="utf-8") as f:
    nb = json.load(f)

global_env = {}

print("Executing cells in 01_exploration_donnees.ipynb...")
exec_count = 1

for cell in nb["cells"]:
    if cell["cell_type"] == "code":
        code_str = "".join(cell["source"]).replace("\r\n", "\n").replace("\r", "\n")
        output_io = io.StringIO()
        
        try:
            with contextlib.redirect_stdout(output_io), contextlib.redirect_stderr(output_io):
                exec(code_str, global_env)
            out_text = output_io.getvalue()
            
            cell["execution_count"] = exec_count
            cell["outputs"] = [
                {
                    "output_type": "stream",
                    "name": "stdout",
                    "text": [line + "\n" for line in out_text.splitlines()]
                }
            ] if out_text else []
            print(f"  Cell [{exec_count}] executed successfully.")
        except Exception as e:
            cell["execution_count"] = exec_count
            cell["outputs"] = [
                {
                    "output_type": "error",
                    "ename": type(e).__name__,
                    "evalue": str(e),
                    "traceback": [f"{type(e).__name__}: {str(e)}"]
                }
            ]
            print(f"  Cell [{exec_count}] ERROR: {e}")
        
        exec_count += 1

with open(nb_path, "w", encoding="utf-8") as f:
    json.dump(nb, f, indent=2, ensure_ascii=False)

print("Finished notebook execution and saved all cell outputs!")
