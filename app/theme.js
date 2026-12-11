// Copilote ONMT : mode clair / sombre, commun à la page de connexion et à l'atelier.
//
// Chargé dans <head> sans « defer » : le thème est posé avant le premier affichage,
// donc pas d'éclair blanc en mode sombre. Le choix de l'utilisateur est gardé dans
// localStorage (une simple préférence d'affichage, rien de sensible) ; sans choix,
// la page suit le réglage du système et ses changements.

"use strict";

(function () {
  const CLE = "copilote-theme";
  const systeme = window.matchMedia("(prefers-color-scheme: dark)");

  function choisi() {
    try { return localStorage.getItem(CLE); } catch { return null; }
  }

  function appliquer(theme) {
    document.documentElement.dataset.theme = theme;
    for (const b of document.querySelectorAll(".bascule-theme")) {
      const sombre = theme === "sombre";
      b.setAttribute("aria-pressed", String(sombre));
      b.setAttribute("aria-label", sombre ? "Passer en mode clair" : "Passer en mode sombre");
      b.title = sombre ? "Mode clair" : "Mode sombre";
    }
  }

  appliquer(choisi() || (systeme.matches ? "sombre" : "clair"));

  systeme.addEventListener("change", (ev) => {
    if (!choisi()) appliquer(ev.matches ? "sombre" : "clair");
  });

  window.Theme = {
    actuel: () => document.documentElement.dataset.theme,
    basculer() {
      const suivant = this.actuel() === "sombre" ? "clair" : "sombre";
      try { localStorage.setItem(CLE, suivant); } catch { /* navigation privée : sans mémoire */ }
      document.documentElement.classList.add("transition-theme");
      appliquer(suivant);
      setTimeout(() => document.documentElement.classList.remove("transition-theme"), 400);
    },
  };

  document.addEventListener("DOMContentLoaded", () => {
    appliquer(window.Theme.actuel());
    for (const b of document.querySelectorAll(".bascule-theme")) {
      b.addEventListener("click", () => window.Theme.basculer());
    }
  });
})();
