// Test de charge de l'API du copilote (k6).
//
// Deux mesures séparées, parce qu'elles répondent à deux questions différentes :
//
//   PROFIL=plomberie  le serveur tourne avec la doublure de LLM (LLM_PROVIDER=offline) :
//                     on mesure ce que coûte l'API elle-même (jetons, RBAC, audit, SQL),
//                     sans le temps de génération du modèle.
//   PROFIL=reel       le serveur tourne avec le LLM local : on mesure ce que vivent les
//                     utilisateurs quand plusieurs posent une question en même temps
//                     (file d'attente : une question à la fois).
//
// Lancer (le serveur doit déjà tourner, voir README « Test de charge ») :
//   k6 run -e PROFIL=plomberie -e TOKEN=<jeton> eval/load/k6_api.js
//   k6 run -e PROFIL=reel      -e TOKEN=<jeton> eval/load/k6_api.js

import http from "k6/http";
import { check, sleep } from "k6";
import { Rate, Trend } from "k6/metrics";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const TOKEN = __ENV.TOKEN;
const PROFIL = __ENV.PROFIL || "plomberie";
if (!TOKEN) throw new Error("Jeton manquant : k6 run -e TOKEN=<jeton> ...");

// Questions : les 50 questions gold, tirées au hasard (lues une fois au démarrage)
const QUESTIONS = open("../questions_gold.jsonl")
  .split("\n").filter((l) => l.trim()).map((l) => JSON.parse(l).question);

const HEADERS = { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" };

const occupe = new Rate("copilote_occupe_503");        // part des questions refusées « occupé »
const reponduOk = new Rate("question_traitee");        // part des questions avec une réponse HTTP 200
const chiffree = new Rate("reponse_chiffree");         // ... dont le copilote a donné un chiffre (SUCCESS)
const attente = new Trend("attente_file_s", false);    // temps total - temps de traitement
const traitement = new Trend("traitement_s", false);   // temps passé dans le copilote

const PROFILS = {
  plomberie: {
    scenarios: {
      // Coût fixe de l'API : authentification + profil, 20 requêtes par seconde
      profil: { executor: "constant-arrival-rate", exec: "moi", rate: 20, timeUnit: "1s",
                duration: "30s", preAllocatedVUs: 10 },
      // Questions en parallèle : 4 utilisateurs qui enchaînent sans pause
      questions: { executor: "constant-vus", exec: "question", vus: 4, duration: "60s",
                   startTime: "30s" },
    },
    thresholds: {
      "http_req_duration{scenario:profil}": ["p(95)<200"],
      "http_req_failed{scenario:profil}": ["rate<0.01"],
      question_traitee: ["rate>0.99"],
    },
  },
  reel: {
    scenarios: {
      // 1, puis 2, puis 3 utilisateurs qui posent chacun une question toutes les ~20 s
      questions: { executor: "ramping-vus", exec: "question", startVUs: 1,
                   stages: [{ duration: "3m", target: 1 }, { duration: "3m", target: 2 },
                            { duration: "3m", target: 3 }],
                   gracefulRampDown: "4m", gracefulStop: "4m" },
    },
    thresholds: {
      copilote_occupe_503: ["rate<0.05"],
      question_traitee: ["rate>0.95"],
    },
  },
};

export const options = Object.assign({ summaryTrendStats: ["med", "p(90)", "p(95)", "max"] },
                                     PROFILS[PROFIL]);

export function moi() {
  const r = http.get(`${BASE_URL}/moi`, { headers: HEADERS });
  check(r, { "profil 200": (x) => x.status === 200 });
}

export function question() {
  const q = QUESTIONS[Math.floor(Math.random() * QUESTIONS.length)];
  const r = http.post(`${BASE_URL}/question`, JSON.stringify({ question: q }),
                      { headers: HEADERS, timeout: "600s" });
  occupe.add(r.status === 503);
  reponduOk.add(r.status === 200);
  check(r, { "question 200": (x) => x.status === 200 });
  if (r.status === 200) {          // temps mesurés par le serveur lui-même
    chiffree.add(r.json("status") === "SUCCESS");
    traitement.add(r.json("duree_s"));
    attente.add(r.json("attente_s"));
  }
  if (PROFIL === "reel") {
    sleep(15 + Math.random() * 10);      // un analyste relit la réponse avant la suivante
  }
}

export function handleSummary(data) {
  const out = `eval/results/k6_${PROFIL}.json`;
  return { [out]: JSON.stringify(data, null, 1), stdout: resume(data) };
}

function resume(data) {
  const m = data.metrics;
  const v = (name, stat) => (m[name] && m[name].values[stat] !== undefined
    ? Number(m[name].values[stat]).toFixed(2) : "—");
  const lignes = [
    `\nTest de charge, profil « ${PROFIL} »`,
    `  requêtes HTTP        : ${m.http_reqs.values.count} (${v("http_reqs", "rate")}/s)`,
    `  questions traitées   : ${(100 * (m.question_traitee ? m.question_traitee.values.rate : 0)).toFixed(1)} %`,
    `  dont réponse chiffrée: ${(100 * (m.reponse_chiffree ? m.reponse_chiffree.values.rate : 0)).toFixed(1)} % (le reste : refus ou erreur SQL du modèle)`,
    `  refus « occupé » 503 : ${(100 * (m.copilote_occupe_503 ? m.copilote_occupe_503.values.rate : 0)).toFixed(1)} %`,
    `  traitement (s)       : médiane ${v("traitement_s", "med")} · p95 ${v("traitement_s", "p(95)")}`,
    `  attente en file (s)  : médiane ${v("attente_file_s", "med")} · p95 ${v("attente_file_s", "p(95)")}`,
  ];
  if (m["http_req_duration{scenario:profil}"]) {
    lignes.push(`  /moi (ms)            : médiane ${v("http_req_duration{scenario:profil}", "med")} · `
                + `p95 ${v("http_req_duration{scenario:profil}", "p(95)")}`);
  }
  const echecs = Object.entries(data.metrics).filter(([, x]) => x.thresholds)
    .flatMap(([n, x]) => Object.entries(x.thresholds).filter(([, t]) => !t.ok).map(([s]) => `${n} ${s}`));
  lignes.push(echecs.length ? `  SEUILS NON TENUS : ${echecs.join(", ")}` : "  tous les seuils sont tenus");
  return lignes.join("\n") + "\n";
}
