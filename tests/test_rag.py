"""
Tests du RAG documentaire : corpus, recherche, fusion, assistant (avec un LLM scripté)
et index ChromaDB (avec un embedder factice, sans Ollama).
"""

import hashlib
import math
import sys
import tempfile
import unittest
from pathlib import Path

import duckdb
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.rag.assistant import NOT_FOUND, DocAssistant  # noqa: E402
from src.rag.corpus import DEFAULT_DB, Chunk, build_corpus  # noqa: E402
from src.rag.retrievers import BM25Retriever, Hit, HybridRetriever, tokenize  # noqa: E402

try:
    import chromadb  # noqa: F401
    HAS_CHROMA = True
except ImportError:
    HAS_CHROMA = False


class ScriptedLLM:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def generate(self, prompt, temperature=0.0):
        self.prompts.append(prompt)
        return self.answer


def fake_embedder(texts, is_query=False, dim=64):
    """Sac de mots haché : deux textes partageant des mots ont des vecteurs proches."""
    out = []
    for t in texts:
        v = [0.0] * dim
        for tok in tokenize(t):
            v[int(hashlib.md5(tok.encode()).hexdigest(), 16) % dim] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / n for x in v])
    return out


fake_embedder.model_name = "factice"


class TestCorpus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chunks = build_corpus()
        cls.ids = {c.id for c in cls.chunks}

    def test_chaque_kpi_et_chaque_table_a_sa_fiche(self):
        kpis = yaml.safe_load((BASE_DIR / "src/semantic/kpis.yaml").read_text(encoding="utf-8"))["kpis"]
        self.assertTrue({f"kpi:{k['id']}" for k in kpis} <= self.ids)
        con = duckdb.connect(str(DEFAULT_DB), read_only=True)
        tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
        con.close()
        self.assertTrue({f"table:{t}" for t in tables} <= self.ids)

    def test_fiches_citables(self):
        for c in self.chunks:
            with self.subTest(fiche=c.id):
                self.assertTrue(c.title and c.source and len(c.text) > 30)

    def test_questions_d_evaluation_pointent_vers_des_fiches_existantes(self):
        import json
        for line in (BASE_DIR / "eval/questions_docs.jsonl").read_text(encoding="utf-8").splitlines():
            q = json.loads(line)
            self.assertTrue(set(q["pertinents"]) <= self.ids, q["id"])


class TestRecherche(unittest.TestCase):
    def test_bm25_trouve_la_fiche_kpi(self):
        hits = BM25Retriever(build_corpus()).search("Comment est calculé le RevPAR ?", 3)
        self.assertEqual(hits[0].chunk.id, "kpi:kpi_revpar")

    def test_filtre_par_type_de_fiche(self):
        hits = BM25Retriever(build_corpus()).search("sièges des vols", 5, kinds=["table"])
        self.assertTrue(hits and all(h.chunk.kind == "table" for h in hits))

    def test_fusion_favorise_l_accord_des_deux_methodes(self):
        a, b, c = (Chunk(i, "doc", i, i, i) for i in "abc")

        class Fixed:
            def __init__(self, order):
                self.order = order

            def search(self, q, k, kinds=None):
                return [Hit(x, 1.0, r) for r, x in enumerate(self.order, 1)]

        fused = HybridRetriever(Fixed([a, b, c]), Fixed([b, c, a])).search("q", 3)
        self.assertEqual(fused[0].chunk.id, "b")      # 2e puis 1er > 1er puis 3e


class TestAssistant(unittest.TestCase):
    def setUp(self):
        self.retriever = BM25Retriever(build_corpus())

    def ask(self, answer, question="Comment est calculé le RevPAR ?"):
        llm = ScriptedLLM(answer)
        return DocAssistant(self.retriever, llm).ask(question), llm

    def test_reponse_citee_garde_ses_sources(self):
        res, llm = self.ask("Le RevPAR vaut ADR × taux d'occupation / 100 [1].")
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(res["sources"][0]["id"], "kpi:kpi_revpar")
        self.assertIn("[1] RevPAR", llm.prompts[0])          # le LLM a bien reçu l'extrait
        self.assertEqual(len(res["contexts"]), len(res["retrieved"]))   # extraits fournis à RAGAS
        self.assertLessEqual(len(res["contexts"]), 4)

    def test_reponse_sans_citation_refusee(self):
        res, _ = self.ask("Le RevPAR est un indicateur hôtelier.")
        self.assertEqual((res["status"], res["answer"]), ("NON_TROUVE", NOT_FOUND))

    def test_citation_inventee_refusee(self):
        res, _ = self.ask("Le RevPAR vaut 750 MAD [9].")
        self.assertEqual(res["status"], "CITATION_INVALIDE")
        self.assertEqual(res["sources"], [])

    def test_aveu_d_ignorance_respecte(self):
        res, _ = self.ask(NOT_FOUND, "Quel est le salaire du directeur ?")
        self.assertEqual(res["status"], "NON_TROUVE")


@unittest.skipUnless(HAS_CHROMA, "ChromaDB non installé")
class TestIndexChroma(unittest.TestCase):
    def test_index_persistant_et_reindexation(self):
        from src.rag.retrievers import ChromaRetriever
        chunks = build_corpus()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            r = ChromaRetriever(chunks, fake_embedder, Path(tmp))
            self.assertEqual(r.collection.count(), len(chunks))
            hits = r.search("RevPAR revenu chambre disponible", 3, kinds=["kpi"])
            self.assertEqual(hits[0].chunk.id, "kpi:kpi_revpar")
            r2 = ChromaRetriever(chunks[:10], fake_embedder, Path(tmp))   # corpus modifié
            self.assertEqual(r2.collection.count(), 10)
            del r, r2


if __name__ == "__main__":
    unittest.main()
