// Copilote ONMT : interface de conversation.
//
// Règles suivies :
// - la page ne parle qu'à l'API du copilote, sur la même machine (aucune ressource externe) ;
// - tout texte venant d'une réponse est inséré avec textContent, jamais comme du HTML :
//   une réponse (ou une question) contenant du code ne peut pas s'exécuter dans la page ;
// - le jeton est gardé dans sessionStorage : il disparaît à la fermeture de l'onglet.

"use strict";

const EXEMPLES = [
  "Combien de touristes français sont arrivés en 2023 ?",
  "Quelle région a eu le taux d'occupation le plus faible en 2023 ?",
  "Quels sont les 3 premiers marchés émetteurs en 2024 ?",
  "Quel a été le taux d'exécution global du budget en 2023 ?",
];
const EXEMPLES_DARIJA = [
  "Ch7al mn touriste ja l lmaghrib f 2023 ?",
  "أشمن جهة فيها أقل نسبة ديال الملء ف 2023؟",
];
const EXEMPLES_ANALYSE = [
  "Comment se porte le marché allemand en 2023 et nos campagnes y sont-elles rentables ?",
  "Bilan touristique et marketing 2024 pour le comité de direction",
];
const LIGNES_AFFICHEES = 50;

const $ = (id) => document.getElementById(id);
let jeton = sessionStorage.getItem("jeton");

// ---------------------------------------------------------------------------
// Petits outils d'affichage (tout passe par textContent)
// ---------------------------------------------------------------------------
function el(tag, attrs = {}, ...enfants) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "classe") n.className = v;
    else n.setAttribute(k, v);
  }
  for (const e of enfants) {
    if (e === null || e === undefined) continue;
    n.append(e instanceof Node ? e : document.createTextNode(String(e)));
  }
  return n;
}

function nombre(v) {
  if (typeof v === "number") return v;
  if (typeof v === "string" && /^-?\d+(\.\d+)?$/.test(v.trim())) return Number(v);
  return null;
}

function formater(v) {
  const n = nombre(v);
  if (n === null) return v === null ? "—" : String(v);
  return n.toLocaleString("fr-FR", { maximumFractionDigits: 2 });
}

// « arrivees_2023 » -> « Arrivees 2023 » : en-tête lisible sans changer la donnée
function libelle(colonne) {
  const t = String(colonne).replace(/_/g, " ").trim();
  return t.charAt(0).toUpperCase() + t.slice(1);
}

function defiler() {
  const fil = $("fil");
  fil.scrollTop = fil.scrollHeight;
}

// ---------------------------------------------------------------------------
// Appels à l'API
// ---------------------------------------------------------------------------
async function api(chemin, options = {}) {
  const r = await fetch(chemin, {
    ...options,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${jeton}`,
               ...(options.headers || {}) },
  });
  if (r.status === 401) {
    deconnecter("Jeton refusé : il est invalide ou a été renouvelé.");
    throw new Error("401");
  }
  return r;
}

async function connecter(nouveauJeton) {
  jeton = nouveauJeton;
  const r = await fetch("/moi", { headers: { Authorization: `Bearer ${jeton}` } });
  if (!r.ok) {
    jeton = null;
    $("erreur-connexion").textContent = r.status === 401
      ? "Ce jeton n'est pas reconnu." : `Le service ne répond pas (${r.status}).`;
    return;
  }
  sessionStorage.setItem("jeton", jeton);
  const moi = await r.json();
  $("profil").textContent = moi.role === "Regional"
    ? `${moi.user_id} · délégué régional ${moi.region_id}` : `${moi.user_id} · ${moi.role}`;
  $("connexion").hidden = true;
  $("application").hidden = false;
  $("question").focus();
  verifierEtat();
  chargerAlertes();
  chargerAnnees();
}

function deconnecter(message = "") {
  jeton = null;
  sessionStorage.removeItem("jeton");
  $("application").hidden = true;
  $("connexion").hidden = false;
  $("jeton").value = "";
  $("erreur-connexion").textContent = message;
}

async function verifierEtat() {
  const etat = $("etat");
  try {
    const s = await (await fetch("/sante")).json();
    const p = s.prechargement || {};
    if (!s.llm || !s.llm.pret) {
      etat.className = "etat ko";
      etat.textContent = "Modèle local indisponible";
    } else if (p.etat === "en cours") {
      etat.className = "etat attente";
      etat.textContent = "Préparation du modèle…";
      setTimeout(verifierEtat, 5000);
    } else {
      etat.className = "etat ok";
      etat.textContent = `Modèle local prêt (${s.llm.modele})`;
    }
  } catch {
    etat.className = "etat ko";
    etat.textContent = "Service injoignable";
  }
}

// ---------------------------------------------------------------------------
// Questions et réponses
// ---------------------------------------------------------------------------
async function poser(question, approfondie = false) {
  $("fil").append(el("div", { classe: "question", dir: "auto" }, question));
  const attente = el("div", { classe: "reponse en-cours" }, approfondie
    ? "Les experts analysent, puis la synthèse est rédigée et vérifiée… (40 à 60 s)"
    : "Le copilote réfléchit… (15 à 20 s en général)");
  $("fil").append(attente);
  defiler();
  $("envoyer").disabled = true;
  try {
    const r = await api(approfondie ? "/analyse" : "/question",
                        { method: "POST", body: JSON.stringify({ question }) });
    let carte;
    if (r.status === 503) {
      const d = await r.json().catch(() => ({}));
      carte = message("erreur-reponse", "Copilote indisponible pour l'instant",
                      d.detail || "Réessayez dans un instant.");
    } else if (r.status === 422) {
      carte = message("erreur-reponse", "Question non valide", "Entre 3 et 500 caractères.");
    } else if (!r.ok) {
      carte = message("erreur-reponse", "Erreur du service", `Code ${r.status}.`);
    } else {
      carte = approfondie ? analyse(await r.json()) : reponse(await r.json());
    }
    attente.replaceWith(carte);
  } catch (e) {
    if (e.message !== "401") {
      attente.replaceWith(message("erreur-reponse", "Service injoignable", String(e)));
    }
  } finally {
    $("envoyer").disabled = false;
    defiler();
  }
}

function message(classe, titre, texte) {
  return el("div", { classe: `reponse ${classe}` },
            el("p", { classe: "titre-refus" }, titre), el("p", { classe: "texte" }, texte));
}

// Question posée en darija : afficher ce que le copilote a compris, mot à mot
function comprise(t) {
  if (!t) return null;
  const d = el("div", { classe: "comprise" },
               el("span", { classe: "discret petit" }, "Question comprise (darija) : "),
               t.question_comprise);
  if (t.mots_inconnus && t.mots_inconnus.length) {
    d.append(el("div", { classe: "discret petit" }, `Mots non compris : ${t.mots_inconnus.join(", ")}`));
  } else if (t.correspondances && t.correspondances.length) {
    d.append(el("details", {}, el("summary", {}, "Mot à mot"),
                el("ul", {}, ...t.correspondances.map((c) => el("li", {}, c)))));
  }
  return d;
}

function reponse(d) {
  const carte = reponseSansTraduction(d);
  const c = comprise(d.traduction);
  if (c) carte.prepend(c);
  return carte;
}

function reponseSansTraduction(d) {
  if (d.status === "SUCCESS") return succes(d);
  if (d.status === "REFUS" || d.status === "BLOCKED_RBAC") {
    const titre = d.status === "BLOCKED_RBAC"
      ? "Accès refusé pour votre profil" : "Le copilote ne peut pas répondre";
    const carte = el("div", { classe: "reponse refus" },
                     el("p", { classe: "titre-refus" }, titre),
                     el("p", { classe: "texte" }, d.answer || ""));
    carte.append(raisonnement(d.raisonnement));
    return carte;
  }
  if (d.status === "DELAI_DEPASSE") return message("refus", "Question arrêtée (trop longue)", d.answer);
  const carte = message("erreur-reponse", "Le calcul a échoué",
                        "Le modèle n'a pas réussi à écrire une requête correcte. "
                        + "Reformulez la question plus simplement.");
  carte.append(raisonnement(d.raisonnement));
  return carte;
}

function succes(d) {
  const carte = el("div", { classe: "reponse" });
  const meta = el("div", { classe: "meta" });
  meta.append(d.indicateur
    ? el("span", { classe: "badge kpi", title: "Calcul fait avec une formule validée" }, "Indicateur validé")
    : el("span", { classe: "badge", title: "Requête écrite par le modèle" }, "Requête générée"));
  meta.append(el("span", { classe: "badge" }, `${formater(d.duree_s)} s`));
  if (d.attente_s > 1) meta.append(el("span", { classe: "badge" }, `attente ${formater(d.attente_s)} s`));
  carte.append(meta);

  if (d.data.length === 1 && d.data[0].length === 1) {
    carte.append(el("p", { classe: "texte" }, formater(d.data[0][0])));
  } else {
    carte.append(tableau(d.colonnes, d.data, d.lignes_total));
  }
  carte.append(sources(d.sources, d.indicateur));
  carte.append(raisonnement(d.raisonnement));
  if (d.sql) {
    carte.append(el("details", {}, el("summary", {}, "Requête SQL exécutée"), el("pre", {}, d.sql)));
  }
  return carte;
}

// Analyse approfondie : synthèse (vérifiée ou par règles), puis le détail de chaque expert
function analyse(d) {
  const carte = analyseSansTraduction(d);
  const c = comprise(d.traduction);
  if (c) carte.prepend(c);
  return carte;
}

function analyseSansTraduction(d) {
  if (d.status === "HORS_CHAMP") return message("refus", "Analyse impossible", d.answer);
  const carte = el("div", { classe: "reponse" });
  const s = d.synthese || {};
  const meta = el("div", { classe: "meta" },
    el("span", { classe: "badge agents", title: "Question répartie entre experts métier" },
       `Analyse approfondie · ${(d.plan && d.plan.perimetre) || ""}`),
    s.redigee_par === "modele"
      ? el("span", { classe: "badge kpi", title: "Chaque nombre du texte a été retrouvé dans les calculs des experts" },
           "Synthèse vérifiée")
      : el("span", { classe: "badge", title: s.rejet || "" }, "Synthèse par règles"),
    el("span", { classe: "badge" }, `${formater(d.duree_s)} s`));
  if (d.attente_s > 1) meta.append(el("span", { classe: "badge" }, `attente ${formater(d.attente_s)} s`));
  carte.append(meta, el("p", { classe: "texte" }, d.answer || ""));

  for (const x of d.experts || []) {
    const bloc = el("div", { classe: "expert" }, el("h3", {}, x.titre));
    if (x.refus) bloc.append(el("p", { classe: "refus-expert" }, x.refus));
    const ul = el("ul");
    for (const f of x.faits) ul.append(el("li", {}, f.texte));
    for (const m of x.remarques) ul.append(el("li", { classe: "discret" }, m));
    if (ul.childElementCount) bloc.append(ul);
    if (x.faits.length) {
      const formules = [...new Set(x.faits.flatMap((f) => f.formules))];
      const requetes = [...new Set(x.faits.flatMap((f) => f.sql))];
      bloc.append(el("details", {}, el("summary", {}, "Formules et requêtes"),
                     el("ul", {}, ...formules.map((f) => el("li", {}, f))),
                     ...requetes.map((q) => el("pre", {}, q))));
    }
    carte.append(bloc);
  }
  if (s.brouillon_rejete) {
    carte.append(el("details", {}, el("summary", {}, "Texte du modèle écarté"),
                    el("p", { classe: "discret petit" }, s.rejet), el("p", {}, s.brouillon_rejete)));
  }
  carte.append(raisonnement(d.raisonnement));
  return carte;
}

function tableau(colonnes, lignes, total) {
  const t = el("table");
  if (colonnes && colonnes.length) {
    const tr = el("tr");
    for (const c of colonnes) tr.append(el("th", { scope: "col" }, libelle(c)));
    t.append(el("thead", {}, tr));
  }
  const corps = el("tbody");
  for (const ligne of lignes.slice(0, LIGNES_AFFICHEES)) {
    const tr = el("tr");
    for (const v of ligne) tr.append(el("td", nombre(v) !== null ? { classe: "nombre" } : {}, formater(v)));
    corps.append(tr);
  }
  t.append(corps);
  const bloc = el("div", {}, t);
  if (total > LIGNES_AFFICHEES) {
    bloc.append(el("p", { classe: "discret petit" }, `${LIGNES_AFFICHEES} lignes affichées sur ${total}.`));
  }
  return bloc;
}

function sources(s, indicateur) {
  const d = el("details", {}, el("summary", {}, "Sources"));
  if (!s) return d;
  const ul = el("ul");
  for (const t of s.tables || []) ul.append(el("li", {}, `Fichier ${t.fichier} (table ${t.table}, module ${t.module})`));
  ul.append(el("li", {}, `Filtres : ${(s.filters || []).join(" ; ") || "aucun (ensemble des données)"}`));
  for (const f of s.formulas || []) ul.append(el("li", {}, `Formule ${f.nom} = ${f.expression}`));
  if (indicateur && indicateur.formules) {
    for (const [nom, formule] of Object.entries(indicateur.formules)) {
      ul.append(el("li", {}, `Indicateur validé ${nom} : ${formule}`));
    }
  }
  d.append(ul);
  return d;
}

function raisonnement(etapes) {
  const d = el("details", {}, el("summary", {}, "Raisonnement"));
  const ol = el("ol");
  for (const e of etapes || []) {
    // OK en vert, refus et erreurs en orange, le reste (« aucune » entité...) neutre
    const classe = e.resultat === "OK" ? "etape-ok"
      : /REFUS|BLOQU|ERREUR|ECHEC|ÉCHEC|INDISPONIBLE/i.test(e.resultat) ? "etape-ko" : "etape-neutre";
    ol.append(el("li", {}, `${e.etape} : `,
                 el("span", { classe }, e.resultat),
                 e.detail ? ` — ${e.detail}` : ""));
  }
  d.append(ol);
  return d;
}

// ---------------------------------------------------------------------------
// Note de conjoncture PDF (le jeton passe dans l'en-tête : on télécharge via fetch)
// ---------------------------------------------------------------------------
async function chargerAnnees() {
  const select = $("annee");
  try {
    const d = await (await api("/rapport/annees")).json();
    select.replaceChildren(...d.annees.map((a) => el("option", { value: a }, a)));
    select.value = d.annees[d.annees.length - 1];
  } catch {
    $("form-rapport").hidden = true;
  }
}

async function telechargerRapport() {
  const annee = $("annee").value;
  const etat = $("etat-rapport");
  $("bouton-rapport").disabled = true;
  etat.textContent = "Préparation…";
  try {
    const r = await api(`/rapport?annee=${encodeURIComponent(annee)}`);
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      etat.textContent = d.detail || `Erreur ${r.status}`;
      return;
    }
    const url = URL.createObjectURL(await r.blob());
    const lien = el("a", { href: url, download: `note_conjoncture_${annee}.pdf` });
    document.body.append(lien);
    lien.click();
    lien.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    etat.textContent = "";
  } catch (e) {
    if (e.message !== "401") etat.textContent = "Service injoignable";
  } finally {
    $("bouton-rapport").disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Alertes du périmètre
// ---------------------------------------------------------------------------
async function chargerAlertes() {
  const liste = $("liste-alertes");
  try {
    const r = await api("/alertes?limite=20");
    const d = await r.json();
    liste.replaceChildren();
    liste.className = "";
    if (!d.nombre) {
      liste.append(el("p", { classe: "discret" }, "Aucune alerte dans votre périmètre."));
      return;
    }
    liste.append(el("p", { classe: "discret petit" }, `${d.nombre} alerte(s), les plus graves d'abord.`));
    for (const a of d.alertes) {
      liste.append(el("div", { classe: `alerte ${a.severite}` },
                      el("div", { classe: "quand" }, `${a.severite} · ${a.periode} · ${a.perimetre_libelle}`),
                      el("div", {}, a.message)));
    }
  } catch (e) {
    if (e.message !== "401") liste.textContent = "Alertes indisponibles.";
  }
}

// ---------------------------------------------------------------------------
// Branchements
// ---------------------------------------------------------------------------
document.addEventListener("DOMContentLoaded", () => {
  for (const q of EXEMPLES) {
    const b = el("button", { type: "button" }, q);
    b.addEventListener("click", () => poser(q));
    $("exemples").append(b);
  }
  for (const q of EXEMPLES_DARIJA) {
    const b = el("button", { type: "button", dir: "auto" }, q);
    b.addEventListener("click", () => poser(q));
    $("exemples-darija").append(b);
  }
  for (const q of EXEMPLES_ANALYSE) {
    const b = el("button", { type: "button" }, q);
    b.addEventListener("click", () => poser(q, true));
    $("exemples-analyse").append(b);
  }
  $("form-connexion").addEventListener("submit", (ev) => {
    ev.preventDefault();
    connecter($("jeton").value.trim());
  });
  $("form-question").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const q = $("question").value.trim();
    if (q.length < 3 || $("envoyer").disabled) return;
    $("question").value = "";
    poser(q, $("approfondie").checked);
  });
  $("question").addEventListener("keydown", (ev) => {     // Entrée envoie, Maj+Entrée = retour à la ligne
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      $("form-question").requestSubmit();
    }
  });
  $("deconnexion").addEventListener("click", () => deconnecter());
  $("form-rapport").addEventListener("submit", (ev) => {
    ev.preventDefault();
    telechargerRapport();
  });
  if (jeton) connecter(jeton);
});
