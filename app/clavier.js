// Copilote ONMT : clavier arabe virtuel, pour écrire en darija (lettres arabes) sans clavier arabe.
//
// Deux façons d'écrire :
// - cliquer (ou toucher) les touches à l'écran ;
// - « taper en arabe avec mon clavier » : les touches physiques donnent la lettre arabe placée au
//   même endroit sur un clavier arabe standard (ض sur la touche en haut à gauche, etc.). On lit la
//   position de la touche (event.code), pas la lettre imprimée : ça marche en AZERTY comme en QWERTY.
// Le texte est inséré là où se trouve le curseur, comme une frappe normale.

"use strict";

(function () {
  // Disposition arabe standard (PC), rangée par rangée, de gauche à droite comme sur le clavier
  const RANGEES = [
    [["Backquote", "ذ"], ["Digit1", "1"], ["Digit2", "2"], ["Digit3", "3"], ["Digit4", "4"], ["Digit5", "5"],
     ["Digit6", "6"], ["Digit7", "7"], ["Digit8", "8"], ["Digit9", "9"], ["Digit0", "0"]],
    [["KeyQ", "ض"], ["KeyW", "ص"], ["KeyE", "ث"], ["KeyR", "ق"], ["KeyT", "ف"], ["KeyY", "غ"],
     ["KeyU", "ع"], ["KeyI", "ه"], ["KeyO", "خ"], ["KeyP", "ح"], ["BracketLeft", "ج"], ["BracketRight", "د"]],
    [["KeyA", "ش"], ["KeyS", "س"], ["KeyD", "ي"], ["KeyF", "ب"], ["KeyG", "ل"], ["KeyH", "ا"],
     ["KeyJ", "ت"], ["KeyK", "ن"], ["KeyL", "م"], ["Semicolon", "ك"], ["Quote", "ط"]],
    [["KeyZ", "ئ"], ["KeyX", "ء"], ["KeyC", "ؤ"], ["KeyV", "ر"], ["KeyB", "لا"], ["KeyN", "ى"],
     ["KeyM", "ة"], ["Comma", "و"], ["Period", "ز"], ["Slash", "ظ"]],
  ];
  // Avec Maj : les hamzas et la ponctuation arabe (comme sur un clavier arabe standard)
  const AVEC_MAJ = { KeyH: "أ", KeyY: "إ", KeyN: "آ", Slash: "؟", Comma: "،", Semicolon: "؛" };
  const EXTRAS = ["أ", "إ", "آ", "؟", "،"];
  // Étiquettes d'aide si le navigateur ne sait pas lire la disposition réelle du clavier
  const QWERTY = { Backquote: "`", BracketLeft: "[", BracketRight: "]", Semicolon: ";", Quote: "'",
                   Comma: ",", Period: ".", Slash: "/" };
  const SVG = "http://www.w3.org/2000/svg";

  function icone(nom) {
    const s = document.createElementNS(SVG, "svg");
    s.setAttribute("class", "i");
    s.setAttribute("aria-hidden", "true");
    const u = document.createElementNS(SVG, "use");
    u.setAttribute("href", `icones.svg#${nom}`);
    s.append(u);
    return s;
  }

  function bouton(classe, contenu, etiquette) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = classe;
    for (const c of [].concat(contenu)) b.append(c instanceof Node ? c : document.createTextNode(c));
    if (etiquette) b.setAttribute("aria-label", etiquette);
    // Garder le curseur dans le champ : le clic sur une touche ne doit pas lui voler le focus
    b.addEventListener("pointerdown", (ev) => ev.preventDefault());
    return b;
  }

  function monter({ conteneur, cible, bascule }) {
    const parCode = new Map();          // event.code -> bouton, pour l'allumer à la frappe physique
    let physique = true;

    function inserer(texte) {
      const debut = cible.selectionStart ?? cible.value.length;
      const fin = cible.selectionEnd ?? debut;
      if (cible.maxLength > 0 && cible.value.length - (fin - debut) + texte.length > cible.maxLength) return;
      cible.setRangeText(texte, debut, fin, "end");
      cible.dispatchEvent(new Event("input", { bubbles: true }));
    }

    function effacer() {
      const debut = cible.selectionStart, fin = cible.selectionEnd;
      if (debut !== fin) cible.setRangeText("", debut, fin, "end");
      else if (debut > 0) cible.setRangeText("", debut - 1, debut, "end");
      cible.dispatchEvent(new Event("input", { bubbles: true }));
    }

    function allumer(b) {
      if (!b) return;
      b.classList.add("frappe");
      setTimeout(() => b.classList.remove("frappe"), 130);
    }

    // -- construction -------------------------------------------------------
    const tete = document.createElement("div");
    tete.className = "clavier-tete";
    const titre = document.createElement("strong");
    titre.textContent = "Clavier arabe";
    const aide = document.createElement("span");
    aide.className = "discret";
    aide.textContent = "Cliquez les lettres, ou tapez sur votre clavier. Maj + H, Y, N : أ إ آ";
    const espace = document.createElement("span");
    espace.className = "espace";
    const inter = document.createElement("label");
    inter.className = "interrupteur";
    const caseP = document.createElement("input");
    caseP.type = "checkbox";
    caseP.checked = physique;
    caseP.addEventListener("change", () => { physique = caseP.checked; cible.focus(); });
    inter.append(caseP, document.createTextNode("Mon clavier écrit en arabe"));
    const fermer = bouton("btn icone fantome", icone("i-croix"), "Fermer le clavier arabe");
    fermer.addEventListener("click", () => basculer(false));
    tete.append(titre, aide, espace, inter, fermer);

    const touches = document.createElement("div");
    touches.className = "clavier-touches";
    touches.setAttribute("role", "group");
    touches.setAttribute("aria-label", "Touches arabes");
    for (const rangee of RANGEES) {
      const r = document.createElement("div");
      r.className = "rangee";
      for (const [code, lettre] of rangee) {
        const petit = document.createElement("small");
        petit.dataset.code = code;
        petit.textContent = code.startsWith("Key") ? code.slice(3) : code.startsWith("Digit") ? "" : (QWERTY[code] || "");
        const b = bouton("touche", [petit, lettre], lettre);
        b.lang = "ar";
        b.addEventListener("click", () => { inserer(lettre); allumer(b); });
        parCode.set(code, b);
        r.append(b);
      }
      touches.append(r);
    }
    const derniere = document.createElement("div");
    derniere.className = "rangee";
    for (const lettre of EXTRAS) {
      const b = bouton("touche hamza", lettre, lettre);
      b.lang = "ar";
      b.addEventListener("click", () => { inserer(lettre); allumer(b); });
      derniere.append(b);
    }
    const barre = bouton("touche espace-barre", "espace", "Espace");
    barre.addEventListener("click", () => { inserer(" "); allumer(barre); });
    const retour = bouton("touche speciale large", [icone("i-effacer"), "Effacer"], "Effacer le caractère précédent");
    retour.addEventListener("click", () => { effacer(); allumer(retour); });
    derniere.append(barre, retour);
    parCode.set("Space", barre);
    parCode.set("Backspace", retour);
    touches.append(derniere);

    conteneur.replaceChildren(tete, touches);

    // Lettres d'aide fidèles au clavier réel (AZERTY, QWERTZ…) quand le navigateur le permet
    if (navigator.keyboard && navigator.keyboard.getLayoutMap) {
      navigator.keyboard.getLayoutMap().then((carte) => {
        for (const s of conteneur.querySelectorAll("small[data-code]")) {
          if (s.dataset.code.startsWith("Digit")) continue;
          const v = carte.get(s.dataset.code);
          if (v) s.textContent = v.toUpperCase();
        }
      }).catch(() => {});
    }

    // -- frappe physique -----------------------------------------------------
    cible.addEventListener("keydown", (ev) => {
      if (conteneur.hidden) return;
      if (ev.key === "Escape") { basculer(false); return; }
      if (!physique || ev.ctrlKey || ev.altKey || ev.metaKey || ev.isComposing) return;
      if (ev.code === "Space" || ev.code === "Backspace") { allumer(parCode.get(ev.code)); return; }
      const lettre = ev.shiftKey && AVEC_MAJ[ev.code]
        ? AVEC_MAJ[ev.code]
        : (!ev.shiftKey || ev.code.startsWith("Digit")) && RANGEES.flat().find(([c]) => c === ev.code)?.[1];
      if (!lettre) return;
      ev.preventDefault();
      inserer(lettre);
      allumer(parCode.get(ev.code));
    });

    function basculer(ouvrir = conteneur.hidden) {
      conteneur.hidden = !ouvrir;
      if (bascule) {
        bascule.setAttribute("aria-pressed", String(ouvrir));
        bascule.setAttribute("aria-expanded", String(ouvrir));
      }
      // Exemple en arabe tant que le clavier est ouvert (un exemple français s'afficherait à l'envers)
      if (!cible.dataset.exempleFr) cible.dataset.exempleFr = cible.placeholder;
      cible.placeholder = ouvrir ? "مثال: شحال من سائح جا للمغرب ف 2023؟" : cible.dataset.exempleFr;
      if (ouvrir) cible.dir = "rtl";
      else if (!/[؀-ۿ]/.test(cible.value)) cible.dir = "auto";
      cible.focus();
    }

    if (bascule) bascule.addEventListener("click", () => basculer());
    return { basculer, ouvert: () => !conteneur.hidden };
  }

  window.ClavierArabe = { monter };
})();
