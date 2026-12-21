import os
from pathlib import Path

# Base Paths
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
RAW_DATA_DIR = DATA_DIR / "raw"
SYNTHETIC_DATA_DIR = DATA_DIR / "synthetic"
WAREHOUSE_PATH = DATA_DIR / "warehouse.duckdb"
AUDIT_DB_PATH = DATA_DIR / "audit.db"

# LLM Configuration
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "ollama")  # ollama, openai, groq, etc.
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
# 3B spécialisé code/SQL : tient dans 8 Go de RAM sans GPU (un 7B ~4,7 Go saturerait la mémoire)
DEFAULT_FAST_MODEL = os.getenv("DEFAULT_FAST_MODEL", "qwen2.5-coder:3b")
DEFAULT_REPORT_MODEL = os.getenv("DEFAULT_REPORT_MODEL", "llama3.1:8b")

# RBAC Configuration
RBAC_MATRIX_PATH = BASE_DIR / "config" / "rbac_matrix.yaml"

# Evaluation Paths
EVAL_DIR = BASE_DIR / "eval"
GOLD_QUESTIONS_PATH = EVAL_DIR / "questions_gold.jsonl"
PIEGES_QUESTIONS_PATH = EVAL_DIR / "questions_pieges.jsonl"
ANOMALIES_PATH = EVAL_DIR / "anomalies.json"
