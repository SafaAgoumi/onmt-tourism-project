"""Tests de la note de conjoncture (src/reports) : chiffres par profil, phrases, PDF."""

import gc
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path

from src.audit.audit_logger import AuditLogger
from src.reports.note import (
    NoteBuilder,
    NoteError,
    fmt_evolution,
    fmt_nombre,
    fmt_valeur,
)
from src.security.rbac import UserContext
from src.semantic.metrics import MetricCompiler, MetricQuery


@dataclass
class FakeAlert:
    alert_id: str
    table: str
    perimetre: dict
    mois: list
    severite: str = "élevée"
    periode: str = "février 2023"
    message: str = "Baisse anormale"
    sources: dict = field(default_factory=dict)


ALERTS = [
    FakeAlert(
        "A1",
        "fact_hotel_perf",
        {"region_id": "REG09"},
        ["2023-02"],
        "critique",
        message="Nuitées <b>en baisse</b> & « test »",
    ),  # texte piégeux pour le PDF
    FakeAlert("A2", "fact_arrivals", {"region_id": "REG07"}, ["2023-10"]),
    FakeAlert("A3", "fact_budget", {"region_id": "REG06"}, ["2023-12"]),
    FakeAlert("A4", "fact_arrivals", {"region_id": "REG09"}, ["2024-03"]),  # autre année
]


class TestNote(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.audit = AuditLogger(Path(cls.tmp.name) / "audit.db")
        cls.builder = NoteBuilder(audit=cls.audit, alerts_provider=lambda: ALERTS)
        cls.direction = cls.builder.build(UserContext("dg", "Direction"), 2023)
        cls.analyste = cls.builder.build(UserContext("an", "Analyste"), 2023)
        cls.souss = cls.builder.build(UserContext("souss", "Regional", "REG09"), 2023)

    @classmethod
    def tearDownClass(cls):
        del cls.builder
        gc.collect()
        cls.tmp.cleanup()

    def test_memes_chiffres_que_la_couche_kpi(self):
        """La note et le copilote utilisent le même compilateur : mêmes nombres."""
        from src.security.rbac import RBACEngine

        sql = MetricCompiler().compile(MetricQuery(["arrivees"], annees=[2023]))
        ((expected,),) = RBACEngine().execute_query(sql, UserContext("dg", "Direction"), audit_logger=self.audit)
        self.assertEqual(self.direction.figure("arrivees").valeur, float(expected))

    def test_perimetre_du_profil(self):
        self.assertEqual(self.souss.perimetre, "Souss-Massa (REG09)")
        self.assertLess(self.souss.figure("arrivees").valeur, self.direction.figure("arrivees").valeur)
        self.assertEqual(self.souss.regions, [])  # un délégué n'a qu'une région
        self.assertEqual(len(self.direction.regions), 12)

    def test_mesure_interdite_absente(self):
        """Le budget (fact_budget) est interdit à l'analyste : absent de sa note."""
        self.assertIsNotNone(self.direction.figure("taux_execution"))
        self.assertIsNone(self.analyste.figure("taux_execution"))
        self.assertNotIn("fact_budget", self.analyste.tables)

    def test_alertes_du_perimetre_et_de_l_annee(self):
        self.assertEqual([a.alert_id for a in self.souss.alertes], ["A1"])
        self.assertEqual({a.alert_id for a in self.direction.alertes}, {"A1", "A2", "A3"})
        self.assertNotIn("A3", {a.alert_id for a in self.analyste.alertes})

    def test_phrases_ecrites_avec_les_chiffres_de_la_note(self):
        premiere = self.direction.synthese[0]
        arr = self.direction.figure("arrivees")
        self.assertIn("En 2023, le Maroc a accueilli", premiere)
        self.assertIn(fmt_evolution(arr.evolution, "pct").lstrip("+"), premiere)
        self.assertIn(self.direction.marches[0]["marche"], self.direction.synthese[1])

    def test_mensuel_complet_et_coherent(self):
        for annee in (2022, 2023):
            self.assertEqual(len(self.direction.mensuel[annee]), 12)
            self.assertNotIn(None, self.direction.mensuel[annee])
        self.assertAlmostEqual(sum(self.direction.mensuel[2023]), self.direction.figure("arrivees").valeur)

    def test_annee_sans_comparaison_refusee(self):
        with self.assertRaises(NoteError):
            self.builder.build(UserContext("dg", "Direction"), 2022)

    def test_requetes_tracees(self):
        self.assertTrue(self.direction.requetes)
        logs = self.audit.get_recent_logs(200)
        self.assertIn("RAPPORT_GENERE", {e["action_type"] for e in logs})
        self.assertTrue(
            any(
                (e["prompt_text"] or "").startswith("Note de conjoncture touristique 2023")
                for e in logs
                if e["action_type"] == "SQL_QUERY"
            )
        )

    def test_pdf_produit_malgre_un_texte_piegeux(self):
        from src.reports.pdf import render_pdf

        pdf = render_pdf(self.souss)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertGreater(len(pdf), 20_000)  # graphiques inclus


class TestFormats(unittest.TestCase):
    def test_nombres_a_la_francaise(self):
        self.assertEqual(fmt_nombre(14463001), "14 463 001")
        self.assertEqual(fmt_valeur(59.54, "%"), "59,5 %")
        self.assertEqual(fmt_evolution(33.29, "pct"), "+33,3 %")
        self.assertEqual(fmt_evolution(-0.36, "pts"), "-0,4 pt")
        self.assertEqual(fmt_evolution(None, "pct"), "—")


if __name__ == "__main__":
    unittest.main()
