// Copilote ONMT : version de démonstration en ligne.
//
// Le serveur dit lui-même s'il tourne sans modèle de langage (/sante). Dans ce cas la page
// l'annonce, et les textes qui ne seraient plus vrais en ligne sont remplacés par leur
// version « data-demo ». Sur un poste de travail, rien ne change.

"use strict";

document.addEventListener("DOMContentLoaded", async () => {
  let sante;
  try {
    sante = await (await fetch("/sante")).json();
  } catch {
    return;                                   // service injoignable : la page le dit déjà
  }
  if (!sante.demonstration) return;
  document.documentElement.classList.add("demo");
  for (const n of document.querySelectorAll("[data-demo]")) n.textContent = n.dataset.demo;
  for (const n of document.querySelectorAll("[data-demo-placeholder]")) n.placeholder = n.dataset.demoPlaceholder;
  for (const n of document.querySelectorAll(".bandeau-demo")) n.hidden = false;
});
