// Copilote ONMT : page de connexion.
//
// Le jeton est vérifié auprès de l'API (/moi) avant d'ouvrir l'atelier, puis gardé dans
// sessionStorage : il disparaît à la fermeture de l'onglet. Aucun texte venant du réseau
// n'est inséré comme du HTML (textContent seulement).

"use strict";

const $ = (id) => document.getElementById(id);

function erreur(texte) {
  const p = $("erreur-connexion");
  p.classList.remove("info");
  p.textContent = texte;
  if (texte) {
    const f = $("form-connexion");
    f.classList.remove("secoue");
    void f.offsetWidth;            // relance l'animation
    f.classList.add("secoue");
  }
}

function occupe(oui) {
  const b = $("bouton-connexion");
  b.disabled = oui;
  b.replaceChildren();
  if (oui) {
    b.append(Object.assign(document.createElement("span"), { className: "rouage" }),
             document.createTextNode("Vérification…"));
  } else {
    const t = Object.assign(document.createElement("span"), { className: "texte", textContent: "Entrer dans l'atelier" });
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "i");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", "icones.svg#i-fleche");
    svg.append(use);
    b.append(t, svg);
  }
}

function reussi() {
  const b = $("bouton-connexion");
  b.classList.add("reussi");
  b.replaceChildren();
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "i");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", "icones.svg#i-check");
  svg.append(use);
  b.append(svg, document.createTextNode("Accès vérifié, bienvenue !"));
}

async function verifierJeton(jeton) {
  const r = await fetch("/moi", { headers: { Authorization: `Bearer ${jeton}` } });
  return r;
}

async function connecter(jeton) {
  if (!jeton) {
    erreur("Collez votre jeton d'accès pour continuer.");
    $("jeton").focus();
    return;
  }
  // Un jeton ne contient que des lettres, des chiffres, « - » et « _ ». Avec un autre caractère
  // (le tiret long de la phrase affichée au-dessus, par exemple), le navigateur refuserait
  // d'envoyer la requête, et le service semblerait injoignable à tort.
  if (/[^\w-]/.test(jeton)) {
    erreur("Ce texte n'est pas un jeton. Copiez seulement la longue suite de lettres et de chiffres, sans la phrase affichée au-dessus.");
    $("jeton").focus();
    return;
  }
  erreur("");
  occupe(true);
  try {
    const r = await verifierJeton(jeton);
    if (r.ok) {
      sessionStorage.setItem("jeton", jeton);
      reussi();
      setTimeout(() => location.replace("./"), 550);   // le temps de voir « Accès vérifié »
      return;
    }
    erreur(r.status === 401 ? "Ce jeton n'est pas reconnu. Vérifiez qu'il est complet, ou demandez-en un nouveau."
                            : `Le service répond avec une erreur (${r.status}). Réessayez dans un instant.`);
  } catch {
    erreur("Le service est injoignable. Le serveur du copilote est-il lancé ?");
  }
  occupe(false);
}

document.addEventListener("DOMContentLoaded", async () => {
  // Retour après un jeton refusé ou une déconnexion : expliquer pourquoi on est ici
  const motif = sessionStorage.getItem("motif");
  if (motif) {
    sessionStorage.removeItem("motif");
    $("erreur-connexion").textContent = motif;
    // simple information (déconnexion volontaire) : en bleu, pas en rouge
    if (sessionStorage.getItem("motif-info")) $("erreur-connexion").classList.add("info");
    sessionStorage.removeItem("motif-info");
  }

  // Déjà connecté dans cet onglet : aller directement à l'atelier
  const jeton = sessionStorage.getItem("jeton");
  if (jeton) {
    try {
      if ((await verifierJeton(jeton)).ok) {
        location.replace("./");
        return;
      }
    } catch { /* service injoignable : rester sur la page */ }
    sessionStorage.removeItem("jeton");
  }

  $("jeton").focus();

  $("voir-jeton").addEventListener("click", (ev) => {
    const b = ev.currentTarget;
    const visible = b.getAttribute("aria-pressed") !== "true";
    b.setAttribute("aria-pressed", String(visible));
    b.setAttribute("aria-label", visible ? "Masquer le jeton" : "Afficher le jeton");
    b.title = b.getAttribute("aria-label");
    $("jeton").type = visible ? "text" : "password";
    $("jeton").focus();
  });

  $("form-connexion").addEventListener("submit", (ev) => {
    ev.preventDefault();
    connecter($("jeton").value.trim()).catch((e) => {
      console.error(e);
      erreur("Un incident est survenu. Rechargez la page.");
      occupe(false);
    });
  });
});
