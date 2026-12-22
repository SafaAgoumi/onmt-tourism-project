// Copilote ONMT : l'atelier (questions, fiches de réponse, veille, note PDF, historique).
//
// Règles suivies :
// - la page ne parle qu'à l'API du copilote, sur la même machine (aucune ressource externe) ;
// - tout texte venant d'une réponse est inséré avec textContent, jamais comme du HTML :
//   une réponse (ou une question) contenant du code ne peut pas s'exécuter dans la page ;
// - le jeton est gardé dans sessionStorage : il disparaît à la fermeture de l'onglet.

"use strict";

// Questions prêtes : reprises de la vérité terrain (eval/questions_gold.jsonl), réussies par le
// copilote lors de la dernière évaluation de bout en bout.
const PISTES = [
  { titre: "Arrivées et marchés", icone: "i-globe", questions: [
    { q: "Quel est le nombre total d'arrivées touristiques au Maroc sur l'année 2023 ?" },
    { q: "Quelles sont les 3 régions ayant accueilli le plus d'arrivées en 2023 ?" },
    { q: "Quel est le premier marché émetteur en volume d'arrivées en 2023 ?" },
    { q: "Donne le tableau de bord récapitulatif 2023 par région : arrivées, nuitées, taux d'occupation moyen et budget engagé.",
      etiquette: "Tableau", court: "Tableau de bord 2023 par région" },
  ] },
  { titre: "Hôtellerie", icone: "i-lit", questions: [
    { q: "Quelle région a eu le taux d'occupation moyen le plus faible en 2023 ?" },
    { q: "Quelle région enregistre le RevPAR le plus élevé en 2023 ?" },
  ] },
  { titre: "Aérien", icone: "i-avion", questions: [
    { q: "Quelle compagnie aérienne offre la plus forte capacité de sièges vers le Maroc en 2023 ?" },
    { q: "Quel est le coefficient de remplissage (load factor) moyen des vols internationaux en 2023 ?" },
  ] },
  { titre: "Budget et campagnes", icone: "i-campagne", questions: [
    { q: "Quel a été le taux d'exécution global du budget en 2023 ?" },
    { q: "Quelle campagne marketing a généré le ROI estimé le plus élevé ?" },
  ] },
  { titre: "En darija", icone: "i-langue", questions: [
    { q: "Ch7al mn touriste ja l lmaghrib f 2023 ?", etiquette: "Darija" },
    { q: "أشمن جهة فيها أقل نسبة ديال الملء ف 2023؟", arabe: true },
  ] },
  { titre: "Analyses approfondies", icone: "i-experts", questions: [
    { q: "Comment se porte le marché allemand en 2023 et nos campagnes y sont-elles rentables ?", approfondie: true,
      etiquette: "Experts" },
    { q: "Bilan touristique et marketing 2024 pour le comité de direction", approfondie: true, etiquette: "Experts" },
  ] },
];
const LIGNES_AFFICHEES = 50;
const MAX_BARRES = 20;
const SVG = "http://www.w3.org/2000/svg";
const MOINS_DE_MOUVEMENT = window.matchMedia("(prefers-reduced-motion: reduce)");

const $ = (id) => document.getElementById(id);
let jeton = sessionStorage.getItem("jeton");
let enCours = false;
let numero = 0;

// ---------------------------------------------------------------------------
// Petits outils d'affichage (tout passe par textContent)
// ---------------------------------------------------------------------------
function el(tag, attrs = {}, ...enfants) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "classe") n.className = v;
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const e of enfants.flat()) {
    if (e === null || e === undefined || e === false) continue;
    n.append(e instanceof Node ? e : document.createTextNode(String(e)));
  }
  return n;
}

function icone(nom, classe = "i") {
  const s = document.createElementNS(SVG, "svg");
  s.setAttribute("class", classe);
  s.setAttribute("aria-hidden", "true");
  const u = document.createElementNS(SVG, "use");
  u.setAttribute("href", `icones.svg#${nom}`);
  s.append(u);
  return s;
}

function bouton(contenu, { classe = "btn", titre, action } = {}) {
  const b = el("button", { type: "button", classe, title: titre, "aria-label": titre }, contenu);
  if (action) b.addEventListener("click", action);
  return b;
}

function nombre(v) {
  if (typeof v === "number") return v;
  if (typeof v === "string" && /^-?\d+(\.\d+)?$/.test(v.trim())) return Number(v);
  return null;
}

function formater(v, decimales = 2) {
  const n = nombre(v);
  if (n === null) return v === null || v === undefined ? "—" : String(v);
  return n.toLocaleString("fr-FR", { maximumFractionDigits: decimales });
}

// « arrivees_2023 » -> « Arrivees 2023 » : en-tête lisible sans changer la donnée
function libelle(colonne) {
  const t = String(colonne ?? "").replace(/_/g, " ").trim();
  return t.charAt(0).toUpperCase() + t.slice(1);
}

function sansAccent(t) {
  return String(t).normalize("NFD").replace(/[̀-ͯ]/g, "");
}

function toast(texte, nomIcone = "i-check") {
  const t = $("toast");
  t.replaceChildren(icone(nomIcone), document.createTextNode(texte));
  t.classList.add("visible");
  clearTimeout(toast.minuteur);
  toast.minuteur = setTimeout(() => t.classList.remove("visible"), 2200);
}

// Dernier filet : une erreur que la fonction appelée n'a pas traitée elle-même
function incident(e) {
  console.error(e);
  toast("Un incident est survenu. Rechargez la page.", "i-alerte");
}

async function copier(texte, message = "Copié") {
  try {
    await navigator.clipboard.writeText(texte);
    toast(message);
  } catch {
    toast("Copie impossible dans ce navigateur", "i-info");
  }
}

function telecharger(contenu, nom, type) {
  const url = URL.createObjectURL(contenu instanceof Blob ? contenu : new Blob([contenu], { type }));
  const lien = el("a", { href: url, download: nom });
  document.body.append(lien);
  lien.click();
  lien.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

// ---------------------------------------------------------------------------
// Session et appels à l'API
// ---------------------------------------------------------------------------
function versConnexion(motif = "", info = false) {
  jeton = null;
  sessionStorage.removeItem("jeton");
  if (motif) sessionStorage.setItem("motif", motif);
  if (info) sessionStorage.setItem("motif-info", "1");
  location.replace("login.html");
}

async function api(chemin, options = {}) {
  const r = await fetch(chemin, {
    ...options,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${jeton}`,
               ...(options.headers || {}) },
  });
  if (r.status === 401) {
    versConnexion("Votre jeton a été refusé : il est invalide ou a été renouvelé. Reconnectez-vous.");
    throw new Error("401");
  }
  return r;
}

const ROLES = { Direction: "Direction", Analyste: "Analyste", Regional: "Délégué régional" };

async function demarrer() {
  if (!jeton) { versConnexion(); return; }
  let moi;
  try {
    const r = await api("/moi");
    if (!r.ok) throw new Error(String(r.status));
    moi = await r.json();
  } catch (e) {
    if (e.message !== "401") versConnexion("Le service du copilote est injoignable. Est-il lancé ?");
    return;
  }
  const initiales = String(moi.user_id).split(/[_.\-\s]+/).filter(Boolean).slice(0, 2)
    .map((m) => m[0].toUpperCase()).join("") || "?";
  $("avatar").textContent = initiales;
  $("profil-nom").textContent = moi.user_id;
  $("profil-role").textContent = moi.role === "Regional"
    ? `${ROLES.Regional} · ${moi.region_id}` : (ROLES[moi.role] || moi.role);
  const heure = new Date().getHours();
  $("salut").textContent = `${heure >= 18 || heure < 5 ? "Bonsoir" : "Bonjour"}, ${moi.user_id}`;
  document.body.classList.add("pret");
  $("question").focus();
  chargerAlertes().catch(incident);
  chargerAnnees().catch(incident);
}

// ---------------------------------------------------------------------------
// Pistes de questions
// ---------------------------------------------------------------------------
function construirePistes() {
  const conteneur = $("pistes-groupes");
  for (const g of PISTES) {
    const groupe = el("section", { classe: "groupe" }, el("h3", {}, icone(g.icone), g.titre));
    for (const p of g.questions) {
      const b = el("button", { type: "button", classe: `piste${p.arabe ? " arabe" : ""}`, dir: "auto",
                               title: p.court ? p.q : null, lang: p.arabe ? "ar" : null },
                   p.etiquette ? el("span", { classe: "etiquette" }, p.etiquette) : null, p.court || p.q);
      b.addEventListener("click", () => {
        choisirMode(Boolean(p.approfondie));
        poser(p.q, Boolean(p.approfondie)).catch(incident);
      });
      groupe.append(b);
    }
    conteneur.append(groupe);
  }
}

// ---------------------------------------------------------------------------
// Composeur
// ---------------------------------------------------------------------------
function modeApprofondi() {
  return $("mode-approfondi").checked;
}

function choisirMode(approfondi) {
  $(approfondi ? "mode-approfondi" : "mode-rapide").checked = true;
  $("aide-mode").hidden = !approfondi;
}

function ajusterHauteur() {
  const t = $("question");
  t.style.height = "auto";
  t.style.height = `${Math.min(t.scrollHeight, 192)}px`;
  const n = t.value.length;
  $("compteur").textContent = `${n} / ${t.maxLength}`;
  $("compteur").classList.toggle("limite", n > t.maxLength * 0.9);
}

// ---------------------------------------------------------------------------
// Questions et fiches de réponse
// ---------------------------------------------------------------------------
function ajouterAuJournal(fiche) {
  $("vide").hidden = true;
  $("journal-tete").hidden = false;
  document.body.classList.add("a-des-fiches");
  $("journal").prepend(fiche);
}

function delaiPrevu(approfondie) {
  if (document.documentElement.classList.contains("demo")) return "Quelques secondes (démonstration sans modèle de langage).";
  return approfondie ? "Compter 40 à 60 secondes : plusieurs experts, puis une synthèse vérifiée."
                     : "Généralement 10 à 30 secondes sur cette machine (modèle local).";
}

async function poser(question, approfondie = false) {
  if (enCours) {
    toast("Une question est déjà en cours : attendez sa réponse.", "i-horloge");
    return;
  }
  enCours = true;
  $("envoyer").disabled = true;

  const debut = performance.now();
  const chrono = el("span", { classe: "chrono" }, "0 s");
  const attente = el("article", { classe: `fiche${approfondie ? " analyse" : ""}`, "aria-busy": "true" },
    el("div", { classe: "fiche-tete" }, el("p", { classe: "fiche-question", dir: "auto" }, question)),
    el("div", { classe: "chargement" },
       el("div", { classe: "chargement-ligne" }, el("span", { classe: "rouage" }),
          approfondie ? "Les experts analysent, puis la synthèse est rédigée et vérifiée" : "Le copilote calcule",
          " · ", chrono),
       el("div", { classe: "progression" }, el("span")),
       el("p", { classe: "discret petit" }, delaiPrevu(approfondie)),
       el("div", { classe: "squelette", "aria-hidden": "true" }, el("span"), el("span"), el("span"))));
  ajouterAuJournal(attente);
  attente.scrollIntoView({ behavior: MOINS_DE_MOUVEMENT.matches ? "auto" : "smooth", block: "nearest" });
  const tic = setInterval(() => {
    chrono.textContent = `${Math.round((performance.now() - debut) / 1000)} s`;
  }, 500);

  let carte;
  try {
    const r = await api(approfondie ? "/analyse" : "/question",
                        { method: "POST", body: JSON.stringify({ question }) });
    if (r.status === 503) {
      const d = await r.json().catch(() => ({}));
      carte = ficheMessage(question, "erreur", "i-horloge", "Copilote occupé pour l'instant",
                           d.detail || "Réessayez dans un instant.");
    } else if (r.status === 422) {
      carte = ficheMessage(question, "erreur", "i-info", "Question non valide", "Entre 3 et 500 caractères.");
    } else if (!r.ok) {
      carte = ficheMessage(question, "erreur", "i-alerte", "Erreur du service", `Code ${r.status}.`);
    } else {
      const d = await r.json();
      carte = approfondie ? ficheAnalyse(question, d) : ficheReponse(question, d);
      if (d.echange_id) insererApresTete(carte, bandeauTrace(d.echange_id));
    }
  } catch (e) {
    if (e.message === "401") return;
    carte = ficheMessage(question, "erreur", "i-alerte", "Service injoignable",
                         "Le serveur du copilote ne répond pas. Est-il toujours lancé ?");
  } finally {
    clearInterval(tic);
    enCours = false;
    $("envoyer").disabled = false;
  }
  attente.replaceWith(carte);
  const premier = carte.querySelector(".onglet[aria-selected='true']");
  if (premier && document.activeElement === document.body) premier.focus({ preventScroll: true });
}

// -- squelette commun d'une fiche -------------------------------------------
function fiche(question, { classe = "", approfondie = false, exporter = null, copie = null } = {}) {
  const f = el("article", { classe: `fiche ${classe}`.trim() });
  const actions = el("div", { classe: "fiche-actions" },
    bouton(icone("i-retour"), { classe: "btn fantome", titre: "Reprendre cette question",
      action: () => {
        $("question").value = question;
        choisirMode(approfondie);
        ajusterHauteur();
        $("question").focus();
        window.scrollTo({ top: 0, behavior: MOINS_DE_MOUVEMENT.matches ? "auto" : "smooth" });
      } }),
    copie ? bouton(icone("i-copier"), { classe: "btn fantome", titre: "Copier la réponse",
                                        action: () => copier(copie(), "Réponse copiée") }) : null,
    exporter ? bouton(icone("i-telecharger"), { classe: "btn fantome", titre: "Exporter en CSV (Excel)",
                                                action: exporter }) : null,
    bouton(icone("i-croix"), { classe: "btn fantome", titre: "Retirer cette fiche",
      action: () => {
        f.remove();
        if (!$("journal").querySelector(".fiche")) viderJournal();
      } }));
  f.append(el("header", { classe: "fiche-tete" },
              el("p", { classe: "fiche-question", dir: "auto" }, question), actions));
  return f;
}

function ficheMessage(question, classe, nomIcone, titre, texte, etapes = null) {
  const f = fiche(question, { classe });
  const corps = el("div", { classe: "refus-corps" }, el("span", { classe: "refus-icone" }, icone(nomIcone)),
                   el("div", {}, el("h3", {}, titre), el("p", {}, texte || "")));
  if (etapes && etapes.length) {
    f.append(onglets([
      { titre: "Explication", icone: "i-info", contenu: () => corps },
      { titre: "Raisonnement", icone: "i-raisonnement", compte: etapes.length, contenu: () => raisonnement(etapes) },
    ]));
  } else {
    f.append(el("div", { classe: "panneau" }, corps));
  }
  return f;
}

// -- onglets accessibles (flèches gauche/droite) ------------------------------
function onglets(liste) {
  const id = `f${++numero}`;
  const barre = el("div", { classe: "onglets", role: "tablist" });
  const cadre = el("div");
  const boutons = [];
  liste.forEach((o, i) => {
    const b = el("button", { type: "button", classe: "onglet", role: "tab", id: `${id}-t${i}`,
                             "aria-controls": `${id}-p${i}`, "aria-selected": String(i === 0), tabindex: i === 0 ? "0" : "-1" },
                 icone(o.icone), o.titre, o.compte ? el("span", { classe: "compte" }, o.compte) : null);
    const p = el("div", { classe: "panneau", role: "tabpanel", id: `${id}-p${i}`, "aria-labelledby": `${id}-t${i}`,
                          tabindex: "0", hidden: i !== 0 });
    let rempli = false;
    const remplir = () => { if (!rempli) { p.append(o.contenu()); rempli = true; } };
    if (i === 0) remplir();
    b.addEventListener("click", () => {
      boutons.forEach(([bb, pp]) => { bb.setAttribute("aria-selected", "false"); bb.tabIndex = -1; pp.hidden = true; });
      b.setAttribute("aria-selected", "true");
      b.tabIndex = 0;
      remplir();
      p.hidden = false;
    });
    b.addEventListener("keydown", (ev) => {
      const sens = { ArrowRight: 1, ArrowLeft: -1 }[ev.key];
      if (!sens) return;
      ev.preventDefault();
      const suivant = boutons[(i + sens + boutons.length) % boutons.length][0];
      suivant.focus();
      suivant.click();
    });
    boutons.push([b, p]);
    barre.append(b);
    cadre.append(p);
  });
  return el("div", {}, barre, cadre);
}

// -- réponse à une question -----------------------------------------------------
function comprise(t) {
  if (!t) return null;
  const d = el("div", { classe: "comprise" },
               el("span", { classe: "titre" }, "Question comprise (darija)"),
               el("span", {}, t.question_comprise));
  if (t.mots_inconnus && t.mots_inconnus.length) {
    d.append(el("span", { classe: "discret" }, `Mots non compris : ${t.mots_inconnus.join(", ")}`));
  } else if (t.correspondances && t.correspondances.length) {
    d.append(el("details", {}, el("summary", {}, "Mot à mot"),
                el("ul", {}, t.correspondances.map((c) => el("li", { dir: "auto" }, c)))));
  }
  return d;
}

function ficheReponse(question, d) {
  if (d.status === "REFUS" || d.status === "BLOCKED_RBAC") {
    const rbac = d.status === "BLOCKED_RBAC";
    const f = ficheMessage(question, "refus", rbac ? "i-bouclier-x" : "i-info",
                           rbac ? "Hors de votre périmètre" : "Le copilote ne peut pas répondre",
                           d.answer, d.raisonnement);
    insererApresTete(f, badges([[rbac ? "Accès refusé" : "Refus motivé", "refus", rbac ? "i-cadenas" : "i-info"]]),
                     comprise(d.traduction));
    return f;
  }
  if (d.status === "DELAI_DEPASSE") {
    return ficheMessage(question, "refus", "i-horloge", "Question arrêtée (trop longue)", d.answer);
  }
  if (d.status !== "SUCCESS") {
    const f = ficheMessage(question, "erreur", "i-alerte", "Le calcul a échoué",
                           "Le modèle n'a pas réussi à écrire une requête correcte. Reformulez la question plus simplement.",
                           d.raisonnement);
    insererApresTete(f, comprise(d.traduction));
    return f;
  }

  const lignes = d.data || [];
  const colonnes = d.colonnes || [];
  const f = fiche(question, {
    exporter: lignes.length ? () => exporterCsv(colonnes, lignes, question) : null,
    copie: () => texteReponse(question, colonnes, lignes),
  });
  const meta = [
    d.indicateur ? ["Indicateur validé", "kpi", "i-check", "Calcul fait avec une formule validée"]
                 : ["Requête générée", "genere", "i-code", "Requête écrite par le modèle, vérifiée avant exécution"],
    [`${formater(d.duree_s, 1)} s`, "", "i-horloge"],
  ];
  if (d.attente_s > 1) meta.push([`attente ${formater(d.attente_s, 0)} s`, "", "i-horloge"]);
  if (d.lignes_total > 1) meta.push([`${formater(d.lignes_total)} lignes`, "", "i-tableau"]);
  f.append(badges(meta));
  const c = comprise(d.traduction);
  if (c) f.append(c);

  const nbSources = d.sources ? (d.sources.tables || []).length + (d.sources.formulas || []).length : 0;
  const liste = [
    { titre: "Résultat", icone: "i-graphique", contenu: () => resultat(colonnes, lignes, d.lignes_total) },
    { titre: "Sources", icone: "i-source", compte: nbSources || null, contenu: () => sources(d.sources, d.indicateur) },
    { titre: "Raisonnement", icone: "i-raisonnement", compte: (d.raisonnement || []).length || null,
      contenu: () => raisonnement(d.raisonnement) },
  ];
  if (d.sql) liste.push({ titre: "SQL", icone: "i-code", contenu: () => blocSql(d.sql) });
  f.append(onglets(liste));
  return f;
}

function insererApresTete(f, ...noeuds) {
  const tete = f.querySelector(".fiche-tete");
  for (const n of noeuds.filter(Boolean).reverse()) tete.after(n);
}

function badges(liste) {
  return el("div", { classe: "fiche-meta" },
            liste.map(([texte, classe, ic, titre]) =>
              el("span", { classe: `badge ${classe || ""}`.trim(), title: titre }, ic ? icone(ic) : null, texte)));
}

// Grand chiffre, tuiles, barres ou tableau selon la forme du résultat
function resultat(colonnes, lignes, total) {
  if (!lignes.length) return el("p", { classe: "discret" }, "Aucune ligne ne correspond à la question.");
  if (lignes.length === 1 && lignes[0].length === 1) return hero(lignes[0][0], colonnes[0]);
  if (lignes.length === 1 && lignes[0].length <= 6) {
    return el("div", { classe: "tuiles" }, lignes[0].map((v, i) =>
      el("div", { classe: "tuile" }, el("div", { classe: "valeur" }, formater(v)),
         el("div", { classe: "libelle" }, libelle(colonnes[i])))));
  }
  const g = graphiquable(colonnes, lignes);
  if (!g) return tableau(colonnes, lignes, total);

  const vueGraphique = barres(g);
  const vueTableau = tableau(colonnes, lignes, total);
  vueTableau.hidden = true;
  const nom = `vue${++numero}`;
  const choix = el("div", { classe: "segment petit", role: "radiogroup", "aria-label": "Affichage" });
  for (const [valeur, texte, ic, vue] of [["g", "Graphique", "i-graphique", vueGraphique], ["t", "Tableau", "i-tableau", vueTableau]]) {
    const input = el("input", { type: "radio", name: nom, id: `${nom}-${valeur}`, value: valeur, checked: valeur === "g" });
    input.addEventListener("change", () => {
      vueGraphique.hidden = vue !== vueGraphique;
      vueTableau.hidden = vue !== vueTableau;
    });
    choix.append(input, el("label", { for: `${nom}-${valeur}` }, icone(ic), texte));
  }
  return el("div", {},
            el("div", { classe: "vue-bascule" },
               el("span", { classe: "titre-graphique" }, `${libelle(colonnes[g.valeur])} par ${libelle(colonnes[g.nom]).toLowerCase()}`),
               choix),
            vueGraphique, vueTableau);
}

function hero(valeur, colonne) {
  const n = nombre(valeur);
  const v = el("div", { classe: "hero-valeur" }, formater(valeur));
  if (n !== null && !MOINS_DE_MOUVEMENT.matches && Math.abs(n) > 1) {
    const decimales = Number.isInteger(n) ? 0 : 2;
    const t0 = performance.now();
    const pas = (t) => {
      const k = Math.min(1, (t - t0) / 800);
      const e = 1 - (1 - k) ** 3;
      v.textContent = (n * e).toLocaleString("fr-FR", { maximumFractionDigits: decimales });
      if (k < 1) requestAnimationFrame(pas);
      else v.textContent = formater(valeur);
    };
    requestAnimationFrame(pas);
  }
  return el("div", { classe: "hero" },
            el("div", {}, v, el("div", { classe: "hero-libelle" }, libelle(colonne)), el("div", { classe: "hero-liseret" })));
}

// Une colonne de libellés + une colonne de nombres positifs, 2 à 20 lignes : des barres suffisent
function graphiquable(colonnes, lignes) {
  if (lignes.length < 2 || lignes.length > MAX_BARRES || !colonnes.length) return null;
  const largeur = lignes[0].length;
  const numerique = (i) => lignes.every((l) => nombre(l[i]) !== null);
  let nomI = [...Array(largeur).keys()].find((i) => !numerique(i));
  if (nomI === undefined && largeur === 2) nomI = 0;            // ex. année + valeur
  if (nomI === undefined) return null;
  const valeurI = [...Array(largeur).keys()].find((i) => i !== nomI && numerique(i));
  if (valeurI === undefined) return null;
  if (lignes.some((l) => nombre(l[valeurI]) < 0)) return null;
  return { nom: nomI, valeur: valeurI, lignes };
}

function barres({ nom, valeur, lignes }) {
  const max = Math.max(...lignes.map((l) => nombre(l[valeur]))) || 1;
  const conteneur = el("div", { classe: "barres", role: "list" });
  lignes.forEach((l, i) => {
    const v = nombre(l[valeur]);
    const remplie = el("div", { classe: "barre-remplie" });
    remplie.style.setProperty("--v", String(v / max));
    remplie.style.setProperty("--i", String(i));
    conteneur.append(el("div", { classe: `barre-ligne${v === max ? " max" : ""}`, role: "listitem",
                                  title: `${l[nom]} : ${formater(v)}` },
                        el("span", { classe: "nom", dir: "auto" }, String(l[nom] ?? "—")),
                        el("div", { classe: "barre-piste" }, remplie),
                        el("span", { classe: "val" }, formater(v))));
  });
  return conteneur;
}

function tableau(colonnes, lignes, total) {
  const t = el("table");
  if (colonnes && colonnes.length) {
    t.append(el("thead", {}, el("tr", {}, colonnes.map((c) => el("th", { scope: "col" }, libelle(c))))));
  }
  t.append(el("tbody", {}, lignes.slice(0, LIGNES_AFFICHEES).map((ligne) =>
    el("tr", {}, ligne.map((v) => el("td", { classe: nombre(v) !== null ? "nombre" : null }, formater(v)))))));
  const bloc = el("div", {}, el("div", { classe: "table-cadre" }, t));
  if (total > LIGNES_AFFICHEES) {
    bloc.append(el("p", { classe: "note-table" }, `${LIGNES_AFFICHEES} lignes affichées sur ${formater(total)}. L'export CSV contient les lignes reçues.`));
  }
  return bloc;
}

function sources(s, indicateur) {
  const ul = el("ul", { classe: "liste-sources" });
  if (!s) return el("p", { classe: "discret" }, "Aucune source détaillée pour cette réponse.");
  for (const t of s.tables || []) {
    ul.append(el("li", {}, icone("i-source"),
                 el("div", {}, el("strong", {}, `Table ${t.table}`), " · module ", t.module, el("br"),
                    el("code", {}, t.fichier))));
  }
  ul.append(el("li", {}, icone("i-raisonnement"),
               el("div", {}, el("strong", {}, "Filtres : "), (s.filters || []).join(" ; ") || "aucun (ensemble des données)")));
  for (const f of s.formulas || []) {
    ul.append(el("li", {}, icone("i-code"), el("div", {}, el("strong", {}, `Formule ${f.nom}`), " = ", el("code", {}, f.expression))));
  }
  if (indicateur && indicateur.formules) {
    for (const [nomF, formule] of Object.entries(indicateur.formules)) {
      ul.append(el("li", {}, icone("i-check"), el("div", {}, el("strong", {}, `Indicateur validé ${nomF}`), " : ", el("code", {}, formule))));
    }
  }
  return ul;
}

function raisonnement(etapes) {
  if (!etapes || !etapes.length) return el("p", { classe: "discret" }, "Pas d'étape détaillée.");
  return el("ol", { classe: "etapes" }, etapes.map((e) => {
    // OK en vert, refus et erreurs en terracotta, le reste (« aucune » entité...) neutre
    const ok = e.resultat === "OK";
    const ko = /REFUS|BLOQU|ERREUR|ECHEC|ÉCHEC|INDISPONIBLE/i.test(e.resultat);
    return el("li", { classe: ok ? "ok" : ko ? "ko" : null },
              el("span", { classe: "puce" }, icone(ok ? "i-check" : ko ? "i-croix" : "i-moins")),
              el("div", {}, el("span", { classe: "nom-etape" }, e.etape),
                 el("span", { classe: "resultat" }, e.resultat),
                 e.detail ? el("span", { classe: "detail" }, e.detail) : null));
  }));
}

// SQL coloré : mots-clés, chaînes, nombres (des <span>, jamais du HTML)
const MOTS_SQL = new Set(("SELECT FROM WHERE GROUP BY ORDER LIMIT AS JOIN LEFT RIGHT INNER OUTER ON AND OR NOT IN IS NULL "
  + "SUM AVG COUNT MIN MAX ROUND CASE WHEN THEN ELSE END DESC ASC HAVING WITH DISTINCT BETWEEN LIKE NULLIF CAST OVER "
  + "PARTITION YEAR MONTH QUARTER COALESCE UNION ALL EXTRACT").split(" "));
function blocSql(sql) {
  const pre = el("pre", { classe: "sql" });
  const re = /('(?:[^']|'')*')|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_]+\b)/g;
  let fin = 0;
  for (const m of sql.matchAll(re)) {
    if (m.index > fin) pre.append(sql.slice(fin, m.index));
    if (m[1]) pre.append(el("span", { classe: "chaine" }, m[1]));
    else if (m[2]) pre.append(el("span", { classe: "nb" }, m[2]));
    else if (MOTS_SQL.has(m[3].toUpperCase())) pre.append(el("span", { classe: "mot" }, m[3]));
    else pre.append(m[3]);
    fin = m.index + m[0].length;
  }
  pre.append(sql.slice(fin));
  return el("div", {},
            el("div", { classe: "copier-sql" },
               bouton([icone("i-copier"), "Copier le SQL"], { classe: "btn fantome petit", action: () => copier(sql, "SQL copié") })),
            pre);
}

function texteReponse(question, colonnes, lignes) {
  if (lignes.length === 1 && lignes[0].length === 1) return `${question}\n${libelle(colonnes[0])} : ${formater(lignes[0][0])}`;
  const tsv = [colonnes.map(libelle).join("\t"), ...lignes.map((l) => l.map((v) => formater(v)).join("\t"))];
  return `${question}\n${tsv.join("\n")}`;
}

function exporterCsv(colonnes, lignes, question) {
  const cellule = (v) => {
    const t = v === null || v === undefined ? "" : String(v);
    return /[";\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
  };
  const csv = [colonnes.map(cellule).join(";"), ...lignes.map((l) => l.map(cellule).join(";"))].join("\r\n");
  const nom = sansAccent(question).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 50) || "reponse";
  telecharger(`﻿${csv}`, `copilote_${nom}.csv`, "text/csv;charset=utf-8");
  toast("Export CSV prêt");
}

// -- analyse approfondie ---------------------------------------------------------
function ficheAnalyse(question, d) {
  if (d.status === "HORS_CHAMP") {
    return ficheMessage(question, "refus", "i-info", "Analyse impossible", d.answer, d.raisonnement);
  }
  const s = d.synthese || {};
  const f = fiche(question, { classe: "analyse", approfondie: true, copie: () => `${question}\n\n${d.answer || ""}` });
  const meta = [
    [`Analyse approfondie${d.plan && d.plan.perimetre ? ` · ${d.plan.perimetre}` : ""}`, "agents", "i-experts"],
    s.redigee_par === "modele"
      ? ["Synthèse vérifiée", "kpi", "i-check", "Chaque nombre du texte a été retrouvé dans les calculs des experts"]
      : ["Synthèse par règles", "", "i-raisonnement", s.rejet || ""],
    [`${formater(d.duree_s, 1)} s`, "", "i-horloge"],
  ];
  f.append(badges(meta));
  const c = comprise(d.traduction);
  if (c) f.append(c);

  const liste = [
    { titre: "Synthèse", icone: "i-experts", contenu: () => el("div", {},
        el("div", { classe: "synthese", dir: "auto" }, d.answer || ""),
        el("div", { classe: "experts" }, (d.experts || []).map(expert))) },
    { titre: "Raisonnement", icone: "i-raisonnement", compte: (d.raisonnement || []).length || null,
      contenu: () => raisonnement(d.raisonnement) },
  ];
  if (s.brouillon_rejete) {
    liste.push({ titre: "Texte écarté", icone: "i-croix", contenu: () => el("div", {},
      el("p", { classe: "discret petit" }, s.rejet), el("p", { dir: "auto" }, s.brouillon_rejete)) });
  }
  f.append(onglets(liste));
  return f;
}

function expert(x) {
  const bloc = el("div", { classe: "expert" }, el("h3", {}, icone("i-experts"), x.titre));
  if (x.refus) bloc.append(el("p", { classe: "refus-expert" }, x.refus));
  const items = [...(x.faits || []).map((f) => el("li", {}, f.texte)),
                 ...(x.remarques || []).map((m) => el("li", { classe: "discret" }, m))];
  if (items.length) bloc.append(el("ul", {}, items));
  if ((x.faits || []).length) {
    const formules = [...new Set(x.faits.flatMap((f) => f.formules))];
    const requetes = [...new Set(x.faits.flatMap((f) => f.sql))];
    bloc.append(el("details", {}, el("summary", {}, "Formules et requêtes"),
                   el("ul", {}, formules.map((fo) => el("li", {}, fo))),
                   requetes.map((q) => el("pre", { classe: "sql" }, q))));
  }
  return bloc;
}

function viderJournal() {
  for (const f of $("journal").querySelectorAll(".fiche")) f.remove();
  $("vide").hidden = false;
  $("journal-tete").hidden = true;
  document.body.classList.remove("a-des-fiches");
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
    $("menu-note").hidden = true;
  }
}

async function telechargerRapport() {
  const annee = $("annee").value;
  const etat = $("etat-rapport");
  $("bouton-rapport").disabled = true;
  etat.textContent = "Préparation du PDF…";
  try {
    const r = await api(`/rapport?annee=${encodeURIComponent(annee)}`);
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      etat.textContent = d.detail || `Erreur ${r.status}`;
      return;
    }
    telecharger(await r.blob(), `note_conjoncture_${annee}.pdf`);
    etat.textContent = "";
    $("menu-note").open = false;
    toast(`Note ${annee} téléchargée`);
  } catch (e) {
    if (e.message !== "401") etat.textContent = "Service injoignable";
  } finally {
    $("bouton-rapport").disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Veille : alertes du périmètre, filtrables par gravité
// ---------------------------------------------------------------------------
const GRAVITES = [["critique", "Critique"], ["elevee", "Élevée"], ["moderee", "Modérée"]];
let alertes = [];
let filtre = "toutes";

async function chargerAlertes() {
  const liste = $("liste-alertes");
  try {
    const d = await (await api("/alertes?limite=50")).json();
    alertes = d.alertes || [];
    const pastille = $("pastille-alertes");
    pastille.hidden = !d.nombre;
    pastille.textContent = d.nombre > 99 ? "99+" : String(d.nombre);
    $("bouton-veille").setAttribute("aria-label", `Alertes de votre périmètre (${d.nombre})`);
    construireFiltres();
    afficherAlertes();
  } catch (e) {
    if (e.message !== "401") liste.replaceChildren(el("p", { classe: "discret petit" }, "Alertes indisponibles."));
  }
}

function cleGravite(a) {
  return sansAccent(a.severite).toLowerCase();
}

function construireFiltres() {
  const boite = $("filtres");
  boite.replaceChildren();
  const comptes = Object.fromEntries(GRAVITES.map(([g]) => [g, alertes.filter((a) => cleGravite(a) === g).length]));
  const options = [["toutes", "Toutes", alertes.length], ...GRAVITES.filter(([g]) => comptes[g]).map(([g, t]) => [g, t, comptes[g]])];
  if (!alertes.length) return;
  for (const [g, texte, n] of options) {
    const b = el("button", { type: "button", classe: "filtre", "aria-pressed": String(filtre === g) },
                 g === "toutes" ? null : el("span", { classe: `pt ${g}` }), texte, el("b", {}, n));
    b.addEventListener("click", () => {
      filtre = g;
      for (const x of boite.children) x.setAttribute("aria-pressed", String(x === b));
      afficherAlertes();
    });
    boite.append(b);
  }
}

function afficherAlertes() {
  const liste = $("liste-alertes");
  const visibles = alertes.filter((a) => filtre === "toutes" || cleGravite(a) === filtre);
  if (!alertes.length) {
    liste.replaceChildren(el("div", { classe: "vide" }, icone("i-check", ""), el("strong", {}, "Rien à signaler"),
                             el("span", { classe: "petit" }, "Aucune alerte dans votre périmètre.")));
    return;
  }
  liste.replaceChildren(...visibles.map((a, i) => {
    const g = cleGravite(a);
    const carte = el("article", { classe: "alerte" },
      el("div", { classe: "alerte-tete" },
         el("span", { classe: `gravite ${g}` }, icone(g === "critique" ? "i-alerte" : "i-info"), a.severite),
         el("span", {}, a.periode)),
      el("p", {}, a.message),
      el("span", { classe: "lieu" }, a.perimetre_libelle));
    carte.style.setProperty("--i", String(Math.min(i, 12)));
    return carte;
  }));
}

function ouvrirVeille(ouvrir) {
  $("veille").classList.toggle("ouverte", ouvrir);
  $("voile").hidden = !ouvrir;
  $("bouton-veille").setAttribute("aria-expanded", String(ouvrir));
  if (ouvrir) $("fermer-veille").focus();
  else $("bouton-veille").focus();
}

// ---------------------------------------------------------------------------
// Historique : vos échanges, relus depuis le journal d'audit (lecture seule)
// ---------------------------------------------------------------------------
const STATUTS = {
  SUCCESS: ["Réponse", "ok"], REFUS: ["Refus", "refus"], BLOCKED_RBAC: ["Hors périmètre", "refus"],
  HORS_CHAMP: ["Hors champ", "refus"], AUCUN_RESULTAT: ["Sans résultat", "refus"],
  DELAI_DEPASSE: ["Arrêtée", "refus"],
};
let echanges = [];          // échanges déjà chargés (pour la recherche)
let suiteHistorique = null; // identifiant à partir duquel charger la page suivante

function dateLocale(iso) {
  return new Date(iso);
}

function jourLibelle(d) {
  const auj = new Date();
  const hier = new Date(auj.getFullYear(), auj.getMonth(), auj.getDate() - 1);
  const memeJour = (a, b) => a.toDateString() === b.toDateString();
  if (memeJour(d, auj)) return "Aujourd'hui";
  if (memeJour(d, hier)) return "Hier";
  return d.toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
}

function heure(d) {
  return d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
}

function bandeauTrace(id, date = null, empreinte = null) {
  const texte = date
    ? `Depuis l'historique · ${jourLibelle(date).toLowerCase()} à ${heure(date)} · échange n° ${id}`
    : `Tracé dans le journal d'audit · échange n° ${id}`;
  return el("p", { classe: "trace" }, icone("i-cadenas"), texte,
            empreinte ? el("code", { title: `Empreinte SHA-256 : ${empreinte}` }, `· ${empreinte.slice(0, 12)}…`) : null);
}

async function verifierChaine() {
  const p = $("integrite");
  p.className = "integrite";
  p.textContent = "Vérification de la chaîne d'audit…";
  try {
    const r = await api("/historique/verification");
    const v = await r.json();
    p.className = `integrite ${v.valide ? "ok" : "ko"}`;
    p.replaceChildren(icone(v.valide ? "i-bouclier" : "i-bouclier-x"),
      v.valide ? `Chaîne d'audit intacte · ${formater(v.entrees, 0)} entrées vérifiées`
               : "Chaîne d'audit rompue : prévenez l'administrateur");
  } catch (e) {
    if (e.message !== "401") p.textContent = "";
  }
}

async function chargerHistorique(suite = false) {
  const liste = $("liste-historique");
  if (!suite) {
    echanges = [];
    liste.replaceChildren(el("p", { classe: "discret petit" }, "Chargement…"));
  }
  try {
    const params = new URLSearchParams({ limite: "30" });
    if (suite && suiteHistorique) params.set("avant", String(suiteHistorique));
    const r = await api(`/historique?${params}`);
    const d = await r.json();
    echanges = echanges.concat(d.echanges);
    suiteHistorique = d.suite;
    afficherHistorique();
  } catch (e) {
    if (e.message !== "401") liste.replaceChildren(el("p", { classe: "discret petit" }, "Historique indisponible."));
  }
}

function afficherHistorique() {
  const liste = $("liste-historique");
  const filtre = sansAccent($("recherche-historique").value.trim().toLowerCase());
  const visibles = echanges.filter((e) => !filtre || sansAccent((e.question || "").toLowerCase()).includes(filtre));
  $("plus-historique").hidden = !suiteHistorique || Boolean(filtre);
  if (!visibles.length) {
    liste.replaceChildren(el("p", { classe: "discret petit" }, echanges.length
      ? "Aucune question ne correspond à cette recherche."
      : "Aucun échange pour l'instant : vos questions apparaîtront ici."));
    return;
  }
  const noeuds = [];
  let jourPrecedent = "";
  visibles.forEach((e, i) => {
    const d = dateLocale(e.date);
    const jour = jourLibelle(d);
    if (jour !== jourPrecedent) {
      noeuds.push(el("h3", {}, jour));
      jourPrecedent = jour;
    }
    const [libelleStatut, classeStatut] = STATUTS[e.statut] || ["Échec", "erreur"];
    const b = el("button", { classe: "echange", type: "button" },
      el("span", { classe: "echange-tete" },
         el("span", { classe: "heure" }, heure(d)),
         e.type === "analyse" ? el("span", { classe: "statut analyse" }, "Analyse") : null,
         el("span", { classe: `statut ${classeStatut}` }, libelleStatut),
         e.duree_s ? el("span", {}, `${formater(e.duree_s, 1)} s`) : null),
      el("span", { classe: "echange-q", dir: "auto" }, e.question || ""),
      e.apercu ? el("span", { classe: "echange-apercu", dir: "auto" }, e.apercu) : null);
    b.style.setProperty("--i", String(Math.min(i, 12)));
    b.addEventListener("click", () => rouvrir(e.id));
    noeuds.push(b);
  });
  liste.replaceChildren(...noeuds);
}

async function rouvrir(id) {
  try {
    const r = await api(`/historique/${id}`);
    if (!r.ok) { toast("Échange introuvable.", "i-info"); return; }
    const e = await r.json();
    const rep = e.reponse || {};
    const carte = e.type === "analyse" ? ficheAnalyse(e.question, rep) : ficheReponse(e.question, rep);
    carte.classList.add("depuis-historique");
    insererApresTete(carte, bandeauTrace(e.id, dateLocale(e.date), e.empreinte));
    ajouterAuJournal(carte);
    ouvrirHistorique(false);
    carte.scrollIntoView({ behavior: MOINS_DE_MOUVEMENT.matches ? "auto" : "smooth", block: "start" });
  } catch (err) {
    if (err.message !== "401") toast("Service injoignable.", "i-alerte");
  }
}

function ouvrirHistorique(ouvrir) {
  $("historique").classList.toggle("ouverte", ouvrir);
  $("voile").hidden = !ouvrir;
  $("bouton-historique").setAttribute("aria-expanded", String(ouvrir));
  if (ouvrir) {
    $("recherche-historique").value = "";
    chargerHistorique().catch(incident);
    verifierChaine().catch(incident);
    setTimeout(() => $("recherche-historique").focus(), 60);   // après l'ouverture du tiroir
  } else {
    $("bouton-historique").focus();
  }
}

function fermerTiroirs() {
  if ($("historique").classList.contains("ouverte")) ouvrirHistorique(false);
  if ($("veille").classList.contains("ouverte")) ouvrirVeille(false);
}

// ---------------------------------------------------------------------------
// Branchements
// ---------------------------------------------------------------------------
document.addEventListener("DOMContentLoaded", () => {
  construirePistes();

  const clavier = window.ClavierArabe.monter({ conteneur: $("clavier"), cible: $("question"), bascule: $("bouton-clavier") });

  $("question").addEventListener("input", ajusterHauteur);
  $("question").addEventListener("keydown", (ev) => {     // Entrée envoie, Maj+Entrée = retour à la ligne
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      $("form-question").requestSubmit();
    }
  });
  for (const r of document.querySelectorAll("input[name='mode']")) {
    r.addEventListener("change", () => choisirMode(modeApprofondi()));
  }
  $("form-question").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const q = $("question").value.trim();
    if (q.length < 3) {
      toast("Écrivez au moins 3 caractères.", "i-info");
      $("question").focus();
      return;
    }
    if (enCours) { toast("Une question est déjà en cours : attendez sa réponse.", "i-horloge"); return; }
    $("question").value = "";
    ajusterHauteur();
    if (clavier.ouvert()) $("question").dir = "rtl";
    poser(q, modeApprofondi()).catch(incident);
  });

  // « / » : aller au champ de question (sauf si on écrit déjà quelque part)
  document.addEventListener("keydown", (ev) => {
    const cible = ev.target;
    const ecrit = cible instanceof HTMLInputElement || cible instanceof HTMLTextAreaElement || cible instanceof HTMLSelectElement;
    if (ev.key === "/" && !ecrit && !ev.ctrlKey && !ev.metaKey) {
      ev.preventDefault();
      $("question").focus();
    }
    if (ev.key === "Escape") {
      fermerTiroirs();
      if ($("menu-note").open) $("menu-note").open = false;
    }
  });

  $("tout-effacer").addEventListener("click", viderJournal);
  $("deconnexion").addEventListener("click", () => versConnexion("Vous êtes déconnecté. À bientôt !", true));
  $("form-rapport").addEventListener("submit", (ev) => {
    ev.preventDefault();
    telechargerRapport().catch(incident);
  });
  document.addEventListener("click", (ev) => {           // fermer le menu PDF en cliquant ailleurs
    if ($("menu-note").open && !$("menu-note").contains(ev.target)) $("menu-note").open = false;
  });
  $("bouton-veille").addEventListener("click", () => ouvrirVeille(true));
  $("fermer-veille").addEventListener("click", () => ouvrirVeille(false));
  $("voile").addEventListener("click", fermerTiroirs);
  $("bouton-historique").addEventListener("click", () => ouvrirHistorique(true));
  $("fermer-historique").addEventListener("click", () => ouvrirHistorique(false));
  $("recherche-historique").addEventListener("input", afficherHistorique);
  $("plus-historique").addEventListener("click", () => chargerHistorique(true));

  ajusterHauteur();
  demarrer().catch(incident);
});
