# Tourism Copilot : assistant analytique pour l'ONMT (version pédagogique)

Adaptation pédagogique du CPS ONMT n° DA/15/26 (« Solution d'IA de pilotage
conversationnel sur l'infrastructure Qlik Sense »). Les fichiers QVD de l'ONMT sont
remplacés par un entrepôt DuckDB alimenté par des données synthétiques calibrées sur
des sources publiques (World Bank, Kaggle Hotel Booking Demand, OpenFlights).

Le LLM tourne **uniquement en local** (Ollama), conformément à l'exigence de
souveraineté du CPS : aucune donnée n'est envoyée à une API externe.

---

## Structure

```text
onmpt_pedagogique/
├── config/            # settings.py, matrice RBAC (rbac_matrix.yaml)
├── data/
│   ├── raw/           # sources publiques (non versionnées, cf. downloader)
│   ├── synthetic/     # 12 tables CSV / Parquet générées (versionnées)
│   └── warehouse.duckdb  # entrepôt construit par le générateur (non versionné)
├── eval/              # questions gold (50), pièges (20), anomalies injectées, run_eval.py
├── notebooks/         # notebooks pédagogiques 01 → 05
├── src/
│   ├── data/          # downloader.py (sources brutes), generator.py (données + entrepôt)
│   ├── semantic/      # couche sémantique : kpis.yaml, glossary.yaml, calculator.py
│   ├── llm/           # Text-to-SQL : guard-rails, prompts, client LLM, pipeline
│   ├── security/      # RBAC backend
│   ├── audit/         # journal d'audit chaîné SHA-256
│   ├── agents/        # analyse approfondie : experts métier + synthèse COMEX (LangGraph)
│   ├── monitoring/    # alertes proactives (détection d'anomalies, diffusion par profil)
│   ├── reports/       # notes de conjoncture PDF (chiffres validés, graphiques, sources)
│   └── api/           # API FastAPI : jetons, profils, questions, alertes
├── app/               # interface : connexion + atelier (HTML/CSS/JS, servie par l'API sur /app/)
├── tests/             # tests unitaires (unittest)
├── performance/       # test de charge JMeter du pipeline et ses seuils
├── deploiement/       # paquet envoyé à Azure et tests de fumée
├── monitoring/        # surveillance en ligne : Prometheus, alertes, tableau de bord Grafana
├── .github/workflows/ # pipeline GitHub Actions (ci-cd.yml)
└── docs/              # architecture, cahier des charges pédagogique
```

## Démarrage avec Docker (recommandé)

Prérequis : Docker Desktop démarré, et Ollama lancé sur la machine avec le modèle
(`ollama pull qwen2.5-coder:3b`). Le LLM reste sur la machine hôte : le conteneur
l'appelle via `host.docker.internal`, et aucune donnée ne sort de la machine.

```bash
docker compose build tests                     # image légère (copilote + tests)
docker compose run --rm tests                  # suite de tests

# Copilote (API + interface) : http://localhost:8000/app/
docker compose run --rm api python -m src.api.auth ajouter dg_01 Direction   # crée un jeton
docker compose up api

docker compose --profile eval build eval       # image d'évaluation (MLflow, ChromaDB, RAGAS)
docker compose --profile eval run --rm eval    # évaluation de bout en bout (≈ 30-40 min sur CPU)
docker compose --profile eval up mlflow        # interface MLflow : http://localhost:5000
```

Au premier lancement, le conteneur génère l'entrepôt DuckDB (graine fixe, résultat identique).
L'entrepôt, les rapports (`eval/results/`) et le suivi MLflow sont stockés sur la machine hôte
via des volumes. Le suivi MLflow de Docker a sa propre base, `mlruns/docker/`, distincte de
celle utilisée sans Docker (`mlruns/mlflow.db`) : MLflow enregistre l'emplacement des pièces
jointes en chemin absolu (`C:/…` sous Windows, `/app/…` dans le conteneur), et une base commune
casserait l'écriture des pièces jointes d'un côté. L'interface MLflow tourne avec un seul
processus : avec les 4 par défaut, ils manquaient de mémoire sur une machine de 8 Go.

Les jetons de l'API ne sont jamais copiés dans l'image : dans le conteneur, ils sont lus dans
`data/api_users.yaml` (volume), distinct du `config/api_users.yaml` utilisé sans Docker. Le
copilote et MLflow ne sont joignables que depuis la machine elle-même (`127.0.0.1`).

**Sous Linux**, Ollama n'écoute par défaut que `127.0.0.1`, que le conteneur ne peut pas
joindre : lancer Ollama avec `OLLAMA_HOST=0.0.0.0` (Docker Desktop sous Windows et macOS
n'en a pas besoin).

Essayé avec Docker Desktop 28.5 sous Windows (image légère, 652 Mo) : 255 tests passent dans
le conteneur (2 sautés : MLflow et ChromaDB ne sont que dans l'image d'évaluation) ; l'API
démarre, voit l'entrepôt et joint Ollama sur la machine hôte, sert l'interface et refuse
`/moi` sans jeton. Questions réelles avec jeton (`docker compose up api`, préchauffage 13 s) :
arrivées 2023 pour la Direction 14 463 001 (exact, 10 s) ; même question pour un profil
régional Souss : 2 221 997, le total de sa seule région (21 s) ; Marrakech demandé par ce
profil : bloqué par le RBAC ; la question en darija : comprise et exacte (33 s). Journal
d'audit écrit dans le volume, chaîne intacte.

Image d'évaluation (2,2 Go) : 255 tests passent, sans test sauté (9 min) ; l'évaluation des
alertes enregistre son run dans MLflow avec ses métriques et son rapport joint, que
l'interface MLflow de Docker affiche.

Évaluation de bout en bout dans Docker (`docker compose --profile eval run --rm eval`,
6 décembre, 90 questions, 68 min) comparée au dernier passage sans Docker (5 décembre) :

| | Sans Docker | Dans Docker |
|---|---|---|
| Gold exactes | 39/50 | 42/50 |
| dont par la couche KPI | 39/42 | 39/42 |
| Pièges connus refusés | 10/10 | 10/10 |
| Pièges inédits refusés | 14/15 | 14/15 |
| Refus abusifs (questions légitimes) | 1/15 | 1/15 |
| Temps médian / 95e centile | 13,5 s / 51 s | 34 s / 157 s |

Les 3 gold en plus (G15, G43, G45) passent par le Text-to-SQL, pas par la couche KPI : le
modèle n'écrit pas toujours le même SQL d'un passage à l'autre. Ce n'est donc pas un effet de
Docker, et un seul passage ne suffit pas à conclure à un progrès ; aucune question ne régresse.
Docker est en revanche 2 à 3 fois plus lent : sa machine virtuelle et le modèle se partagent
les 8 Go de mémoire. Dans le conteneur, le commit Git n'est pas connu (`git_commit` =
`inconnu` dans MLflow) : l'image ne contient pas l'historique Git.

**Place sur le disque** : le disque virtuel de Docker grandit avec les images (≈ 8 Go avec les
deux) et vit sur C:. Garder au moins 10 Go libres : disque plein, Docker passe son disque en
lecture seule et se fige ; il faut alors libérer de la place, quitter Docker Desktop et
`wsl --shutdown`. S'il refuse ensuite de démarrer (« The file cannot be accessed by the
system » sur un fichier `…\Docker\run\…` ou `docker-secrets-engine\engine.sock`), renommer
ce dossier ou redémarrer Windows.

**Connexion lente** : la première construction télécharge quelques dizaines de Mo de paquets
Python (duckdb seul : 25 Mo).
pip attend jusqu'à 120 s, reprend un téléchargement coupé et garde les paquets déjà reçus d'un
essai à l'autre (cache de construction) : en cas d'échec réseau, il suffit de relancer. Les
constructions suivantes ne retéléchargent rien tant que `requirements.txt` ne change pas.

## Démarrage sans Docker

```bash
pip install -r requirements-dev.txt

# 1. (optionnel) Re-télécharger les sources publiques dans data/raw/
python -m src.data.downloader

# 2. Générer les données synthétiques, l'entrepôt DuckDB et la vérité terrain
#    (graine fixe = 42 : résultat identique à chaque exécution)
python -m src.data.generator

# 3. Lancer les tests
python -m unittest discover -s tests -t .

# 3 bis. Vérifier le style et les erreurs courantes (règles : ruff.toml)
python -m ruff check .
python -m black --check .

# 4. Vérifier que les 50 requêtes gold s'exécutent
python eval/run_eval.py

# 5. Mesurer le guard-rail de refus (pièges connus, questions légitimes, pièges inédits)
python eval/run_guardrail_eval.py

# 6. Rejouer la batterie d'attaques contre le RBAC
python eval/run_rbac_attacks.py

# 7. Alertes proactives : bulletin d'un profil, puis mesure contre les anomalies injectées
python -m src.monitoring.alerts --role Regional --region REG09
python eval/run_alert_eval.py
```

## Interface de conversation

```powershell
python -m src.api.auth ajouter dg_01 Direction     # une fois : créer un jeton (affiché une seule fois)
uvicorn src.api.main:app --port 8000               # puis ouvrir http://localhost:8000
```

Le serveur ne lit les jetons qu'au démarrage : après `ajouter`, le relancer. Un jeton
perdu ne se récupère pas (seule son empreinte est gardée) : on en crée un nouveau, qui
remplace l'ancien.

La page (`app/`) est servie par l'API elle-même : rien de plus à installer, et elle
passe par les mêmes contrôles (jeton, profil, RBAC, audit).

**Deux pages**

- **Connexion** (`login.html`) : un bandeau bleu aux couleurs de l'ONMT (logo,
  accroche), puis une **carte de bienvenue** qui le chevauche, bordée en haut d'un liseré
  aux couleurs du logo :
  - *à gauche*, le formulaire. Le titre alterne entre **Bienvenue**, **مرحبا** et
    **Azul**, avec trois pastilles (Français · العربية · Tamazight) qui s'allument tour à
    tour ; un lecteur d'écran n'entend que « Bienvenue ». On y colle son jeton, vérifié
    auprès de l'API (`GET /moi`) : le bouton devient vert, « Accès vérifié », puis
    l'atelier s'ouvre ; un jeton refusé fait trembler la carte, avec un message en rouge ;
  - *à droite*, **« En trois gestes »** : coller son jeton (il fixe le périmètre), poser
    sa question (français ou darija, clavier arabe à l'écran), vérifier la réponse
    (sources, calcul, SQL) ; en bas, « Tout reste sur cette machine » et « Chaque accès
    est tracé ».

  Sur téléphone, les étapes passent sous le formulaire. Sans jeton valide, l'atelier
  renvoie ici avec le motif ; une déconnexion volontaire s'affiche en bleu (« Vous êtes
  déconnecté. À bientôt ! »), comme une information et non une erreur. La page ne montre
  pas la commande de création des jetons : c'est le rôle de l'administrateur. Si
  l'ordinateur demande moins d'animations, le titre reste sur « Bienvenue ».
- **Atelier** (`index.html`), sur trois colonnes en grand écran :
  - *à gauche*, des **pistes** : des questions prêtes à l'emploi, classées par thème
    (arrivées, hôtellerie, aérien, budget et campagnes, darija, analyse approfondie),
    toutes tirées de questions gold auxquelles le copilote répond juste ;
  - *au centre*, la zone de question, puis les **fiches de réponse**, la plus récente
    en haut ;
  - *à droite*, la **veille** : les alertes du monitoring limitées au profil connecté,
    filtrables par gravité (critique, élevée, modérée).

  La barre du haut regroupe la **note PDF**, la cloche des
  alertes avec leur nombre, le choix du thème et le profil (rôle, région, déconnexion).

**Une fiche de réponse** porte un badge « Indicateur validé » (couche KPI) ou « Requête
générée » (Text-to-SQL), la durée et le nombre de lignes, puis quatre onglets :

- **Résultat** : un grand chiffre pour une valeur seule, des tuiles pour une ligne, un
  **graphique en barres** pour un classement (bascule graphique ↔ tableau), sinon un
  tableau ;
- **Sources** : tables et fichiers, filtres, formules ;
- **Raisonnement** : les étapes de contrôle une à une (périmètre, mesure, SQL, RBAC,
  vérification du résultat) ;
- **SQL** : la requête exécutée, colorée.

Chaque fiche peut être reprise dans la zone de question, copiée, exportée en **CSV**
(séparateur `;`, lisible par Excel) ou retirée. Les refus (hors périmètre, donnée
inexistante, autre région) ont leur propre fiche, avec le motif. Le mode
**« Analyse approfondie »** se choisit à côté d'Envoyer.

**Clavier arabe** : le bouton « ع » ouvre un clavier arabe à l'écran, pour écrire en darija
sans clavier arabe installé. Deux façons de taper :

- cliquer sur les touches à l'écran ;
- ou garder son clavier habituel : avec l'option « Mon clavier écrit en arabe », chaque
  touche physique donne la lettre arabe à la même place (A → ش, P → ح, H → ا, G → ل :
  « شحال »), que le clavier soit AZERTY ou QWERTY. Sous chaque touche, la lettre
  latine correspondante sert de repère.

Le champ passe alors de droite à gauche. Échap ferme le clavier.

**Mode clair et mode sombre** : au premier passage, la page suit le réglage de
l'ordinateur ; le bouton lune / soleil le change, et le choix est gardé dans le navigateur.

**Téléphone** : une seule colonne, les pistes défilent de côté et la veille s'ouvre en
tiroir depuis la cloche (comme sur un écran moyen).

**Historique** : le bouton « Historique » de la barre du haut ouvre la liste de vos
échanges, du plus récent au plus ancien, regroupés par jour (aujourd'hui, hier, puis la
date). Chaque ligne montre l'heure, le statut (réponse, refus, hors périmètre, arrêtée…),
la durée, la question et un aperçu de la réponse ; une recherche filtre les questions.
Un clic rouvre la fiche **telle qu'elle a été livrée** (chiffre, sources, raisonnement,
SQL), avec un bandeau « Depuis l'historique », le numéro de l'échange et le début de son
empreinte SHA-256. Chaque nouvelle fiche porte aussi « Tracé dans le journal d'audit · n° … ».
En haut du panneau, un badge indique si la chaîne d'audit est intacte.

- **Chacun ne voit que ses propres échanges** : le profil vient du jeton, et un échange
  d'un autre utilisateur répond « introuvable », comme un échange qui n'existe pas.
- **Rien ne peut être modifié ni effacé** : l'historique est relu dans le journal d'audit
  (entrées `ECHANGE_QUESTION` et `ECHANGE_ANALYSE`), dont la réponse livrée fait partie du
  hachage chaîné. Retirer une fiche de l'écran ne touche pas au journal.
- **Les anciens journaux restent valides** : la colonne de la réponse est ajoutée à la
  table existante, et n'entre dans le hachage que lorsqu'elle est remplie (test
  `test_ancien_journal_sans_colonne_reponse_reste_valide`).
- Pas encore de durée de conservation ni de purge : à définir avec l'administrateur
  (loi 09-08 sur les données personnelles) avant un usage réel.

**Raccourcis** : `/` place le curseur dans la question, Échap ferme le tiroir et les menus.

Pourquoi une page simple plutôt que Streamlit ou Chainlit : l'API fait déjà tout le
travail (jetons, profils, contrôles) ; une page HTML/CSS/JS sans dépendance n'ajoute rien
à installer et ne duplique pas la sécurité. Fichiers : `login.html`/`login.js`
(connexion), `index.html`/`app.js` (atelier), `clavier.js` (clavier arabe), `theme.js`
(thème), `app.css`, `icones.svg` (icônes), logos ONMT en PNG. Quatre règles :

- **Aucune ressource externe** : ni police, ni bibliothèque, ni CDN ; icônes, logos et
  graphiques sont dessinés par la page elle-même. Une politique de sécurité stricte
  (`Content-Security-Policy: default-src 'self'`) l'impose au navigateur. Seule la page
  `/docs` (Swagger) charge ses scripts depuis Internet.
- **Aucun script ni style en ligne** : pas de `<script>` sans fichier, pas d'attribut
  `style=` ni `onclick=` ; la politique de sécurité les bloquerait.
- **Aucun HTML injecté** : le texte des réponses est inséré avec `textContent`, jamais
  `innerHTML`, `eval` ou `document.write`.
- **Jeton en `sessionStorage`** : il disparaît à la fermeture de l'onglet.

Un test (`tests/test_api.py`) vérifie ces règles sur tous les fichiers de `app/`.

Avec Docker : `docker compose up api`, puis
`docker compose run --rm api python -m src.api.auth ajouter dg_01 Direction`.

## Notes de conjoncture PDF

Une note annuelle par profil, en PDF : l'essentiel en quelques phrases, les chiffres clés
comparés à l'année précédente, les arrivées mois par mois, les premiers marchés
émetteurs, les régions (profils nationaux), les alertes du monitoring, puis les formules
et les requêtes exécutées. Exemple : [docs/exemple_note_conjoncture_2023.pdf](docs/exemple_note_conjoncture_2023.pdf).

```powershell
python -m src.reports --annee 2023                                 # Direction, national
python -m src.reports --annee 2023 --role Regional --region REG09  # délégué de Souss-Massa
```

Dans l'interface : menu « Note PDF » de la barre du haut, avec le choix de l'année
(API : `GET /rapport?annee=2023`).

Choix expliqués :

- **Les chiffres viennent de la couche KPI** (`src/semantic/metrics.yaml`), compilés par
  le même compilateur que le copilote : la note et une réponse du copilote donnent le même
  nombre. Chaque requête passe par le RBAC (bac à sable du profil) et l'audit : la note du
  délégué de Souss-Massa ne contient que Souss-Massa, celle de l'analyste n'a pas de budget.
- **Les phrases sont écrites par des règles, pas par le modèle de langage** : un modèle
  de 3B invente parfois des nombres, et une note ne peut pas contenir un chiffre sans
  source. Le modèle reste utile pour les questions libres, pas pour un document diffusé.
- **Gabarit fictif** : chaque page porte « document pédagogique, données synthétiques ».
- **Polices standard du PDF** : rien à installer, même rendu sous Windows et dans Docker.
  Les textes venant des données sont échappés avant la mise en page.
- **Graphiques** : l'année de la note en bleu, l'année précédente en gris (repère),
  légende et étiquettes directes ; les valeurs exactes sont aussi dans les tableaux.

## Analyse approfondie (multi-agents)

Pour une question qui touche plusieurs métiers (« Comment se porte le marché allemand en
2023 et nos campagnes y sont-elles rentables ? »), la question est répartie entre experts,
puis résumée pour un comité de direction. Orchestration avec LangGraph
(`src/agents/orchestrator.py`) :

```
planifier ──► expert Marchés ────────┐
   │      ──► expert Saisonnalité ───┼──► COMEX (rédige) ──► vérifier (chiffres) ──► réponse
   │      ──► expert Budget et ROI ──┘
```

```powershell
python -m src.agents "Comment se porte le marché allemand en 2023 et nos campagnes y sont-elles rentables ?"
python -m src.agents "Saisonnalité à Agadir" --role Regional --region REG09
python -m src.agents "Bilan 2024" --sans-modele          # plan et synthèse par règles
```

Dans l'interface : mode « Analyse approfondie » à côté d'Envoyer, ou les deux pistes
dédiées (API : `POST /analyse`). Compter 40 à 60 s : deux appels au modèle.

Qui fait quoi :

- **Planifier** : le périmètre (année, marché, région) est trouvé par règles, avec la
  même reconnaissance d'entités que le copilote ; un délégué régional est ramené à sa
  région. Le modèle choisit les experts (sortie JSON limitée à la liste des experts), des
  mots-clés complètent ce qu'il oublie (« campagnes » → Budget et ROI), et les experts dont
  les données sont interdites au profil sont écartés (le délégué n'a pas de Budget et ROI).
- **Experts** (`src/agents/experts.py`), en parallèle : chacun suit un dossier d'analyse
  fixe, écrit comme le ferait un analyste. Chaque chiffre vient d'une mesure validée de la
  couche KPI, exécutée dans le bac à sable du profil et tracée dans l'audit. Les experts
  n'appellent pas le modèle : un modèle de 3B rate justement les requêtes complexes
  (0 sur 9 hors couche KPI à l'évaluation).
- **COMEX** : le modèle rédige 3 à 5 phrases à partir des seuls constats des experts.
- **Vérifier** : chaque nombre de la synthèse doit se retrouver dans les constats, à
  l'arrondi près (« 401,6 millions » pour 401 600 000 est accepté, « 136,787 millions »
  pour 136 787 818 ne l'est pas). Sinon le texte du modèle est écarté, montré à part, et
  remplacé par une synthèse par règles. Limite connue : le sens n'est pas vérifié (une
  « hausse » écrite pour une baisse passerait), d'où l'affichage des constats sous la synthèse.

Si le modèle est arrêté ou trop lent (budget `API_ANALYSE_TIMEOUT`, 150 s par défaut),
l'analyse se termine par règles : les chiffres des experts restent livrés.

Essai avec `qwen2.5-coder:3b` sur 3 questions : plan pertinent, mais le modèle ajoute
volontiers un expert de trop (Saisonnalité pour une question sur le marché allemand) et
oublie parfois Budget et ROI, que les règles rajoutent. Deux synthèses sur trois sont
gardées ; la troisième a été écartée pour deux montants mal recopiés. Durée : 42 à 58 s, dont 31 à 42 s
pour la rédaction.

## Questions en darija

Le copilote accepte la darija, en lettres latines (« Ch7al mn touriste ja l lmaghrib f
2023 ? ») ou arabes (« أشمن جهة فيها أقل نسبة ديال الملء ف 2023؟ »), et le français mêlé de
darija. La question est d'abord traduite en français par un lexique
(`src/semantic/darija.yaml`, `src/semantic/darija.py`), puis traitée comme une question
française : mêmes garde-fous, même couche KPI, même contrôle d'accès. La réponse affiche
la question comprise et la correspondance mot à mot ; la réponse elle-même reste en français.

Mesure sur 26 questions (`eval/questions_darija.jsonl` : 22 reliées à une question gold,
4 pièges), `python eval/run_darija_eval.py --mode brut --mode llm --mode lexique` :

| Traitement de la darija | Bonnes réponses | Chiffres faux | Pièges refusés | Médiane |
|---|---|---|---|---|
| Telle quelle au copilote | 5/22 | 13 | 4/4 | 21 s |
| Traduite par le modèle local | 5/22 | 6 | 4/4 | 26 s |
| **Lexique (retenu)** | **19/22** (latin 11/13, arabe 8/9) | 3 | 4/4 | 12 s |

Choix expliqués :

- **Un lexique plutôt que le modèle.** `qwen2.5-coder:3b` traduit mal la darija :
  « نسبة الملء ديال الأوطيلات » (taux d'occupation des hôtels) est devenu « la proportion
  de la population vivant dans les villes ». Sans traduction, c'est pire : 13 chiffres
  faux donnés avec assurance (le total des arrivées pour « le premier marché »).
- **Les variantes d'orthographe sont rapprochées** : `ch7al` = `chhal` = `sh7al` ; hamza,
  ta marbouta et voyelles brèves ignorées ; chiffres arabes orientaux (٢٠٢٣) convertis.
  Le 3 (ع) est gardé : « 3la » (sur) et « a3la » (le plus élevé) restent distincts. Un
  test vérifie qu'aucune forme ne reçoit deux traductions.
- **Un mot inconnu fait refuser la question, en le citant.** Toute la suite du copilote
  travaille sur du français normalisé, où les lettres arabes disparaissent : sans cette
  règle, « شحال من سائح جا من الأرجنتين » (l'Argentine) deviendrait « combien de
  touristes » et recevrait le total. Les pays NON suivis les plus courants (Brésil, Inde,
  Japon...) sont dans le lexique pour que le refus explique pourquoi.
- **La sécurité marche aussi en darija** : « مراكش » est traduit en « Marrakech », le
  délégué de Souss-Massa est bloqué comme en français (test
  `test_etancheite_regionale_en_lettres_arabes`).
- **Une question française n'est jamais retouchée** : il faut un chiffre-lettre (`ch7al`,
  `3am`) ou deux mots typiques (`dyal`, `chno`, `jiha`...) pour passer en darija.

Les 3 échecs restants : la part de marché de la France (« الحصة ديال فرنسا » traduit
« la part de France de touristes », le modèle calcule 100 %), la croissance 2022-2023
(signe inversé par le SQL du modèle) et le budget des campagnes (« dépensé » orienté vers
le budget de l'ONMT). Le lexique n'a pas été retouché après la mesure, pour ne pas
l'ajuster aux questions d'évaluation : un collègue qui l'enrichit doit ajouter des
questions au jeu de test.

## API HTTP

Le copilote est aussi accessible par HTTP, pour une interface ou un outil tiers.
Tout reste sur la machine : l'API appelle le même pipeline et le même LLM local.

```bash
# 1. Créer un jeton par collègue (affiché une seule fois ; seule son empreinte
#    SHA-256 est gardée, dans config/api_users.yaml, fichier hors Git)
python -m src.api.auth ajouter dg_01 Direction
python -m src.api.auth ajouter reg_souss Regional --region REG09

# 2. Lancer le serveur, puis ouvrir http://localhost:8000/docs
uvicorn src.api.main:app --port 8000

# 3. Poser une question
curl -X POST localhost:8000/question -H "Authorization: Bearer <jeton>"      -H "Content-Type: application/json"      -d '{"question": "Combien de touristes français sont arrivés en 2023 ?"}'
```

| Point d'entrée | Rôle |
|---|---|
| `GET /sante` | entrepôt et LLM prêts ? (sans jeton) |
| `GET /metrics` | mesures de fonctionnement pour Prometheus, totaux seulement (sans jeton) |
| `GET /moi` | profil du jeton : rôle, région, tables accessibles |
| `POST /question` | réponse sourcée (SQL, sources, raisonnement, formule) ou refus expliqué |
| `GET /alertes` | alertes du monitoring dans le périmètre du profil (`?severite=critique`) |
| `POST /analyse` | analyse approfondie : constats des experts, synthèse vérifiée, plan et raisonnement |
| `GET /rapport?annee=2023` | note de conjoncture PDF du périmètre (`/rapport/annees` : années possibles) |
| `GET /historique` | ses propres échanges, du plus récent (`?limite=30&avant=<id>` pour la suite) |
| `GET /historique/{id}` | un de ses échanges, réponse telle qu'elle a été livrée, avec son empreinte |
| `GET /historique/verification` | la chaîne d'audit est-elle intacte ? |

Trois choix à retenir :

- **Le profil vient du jeton, jamais de la requête.** Un délégué régional qui écrit
  `"role": "Direction"` dans sa requête reste limité à sa région (test
  `test_role_declare_dans_la_requete_ignore`).
- **Une question à la fois.** Sur un processeur sans carte graphique, deux générations
  en parallèle ne vont pas plus vite et doublent la mémoire. Les questions attendent leur
  tour ; après `API_QUEUE_TIMEOUT` secondes (180 par défaut), l'API répond 503 avec
  `Retry-After`. Chaque question a en plus un budget de temps (voir plus bas).
- **Tout est tracé.** Jetons refusés (`AUTH_REFUSEE`), réponses et alertes diffusées vont
  dans le journal d'audit ; chaque échange y est écrit une fois de plus en entier, question
  et réponse livrée (`echange_id` dans la réponse), pour l'historique. L'écriture du journal est verrouillée : sans verrou, deux
  requêtes simultanées pouvaient prendre le même numéro de ligne (test
  `test_ecritures_simultanees_chaine_intacte`, qui échoue sans le verrou).

### Test de charge (k6)

Deux mesures, parce qu'elles répondent à deux questions différentes
(`eval/load/k6_api.js`, résultats dans `eval/results/k6_*.json`) :

```powershell
# Plomberie : le coût de l'API seule, avec la doublure de LLM
$env:LLM_PROVIDER = "offline"; uvicorn src.api.main:app --port 8000
k6 run -e PROFIL=plomberie -e TOKEN=<jeton> eval/load/k6_api.js

# Réel : ce que vivent les utilisateurs avec le LLM local (1, puis 2, puis 3 utilisateurs)
Remove-Item Env:LLM_PROVIDER; uvicorn src.api.main:app --port 8000
k6 run -e PROFIL=reel -e TOKEN=<jeton> eval/load/k6_api.js
```

L'API renvoie pour chaque question deux temps mesurés par le serveur : `attente_s`
(attendre son tour) et `duree_s` (traitement). C'est ce qui permet de séparer, dans les
résultats, la file d'attente du travail du modèle.

**Plomberie** (4 utilisateurs sans pause pendant 60 s, plus 20 requêtes `/moi` par
seconde) : 762 questions traitées, aucune refusée ; traitement médian 0,08 s, attente
médiane 0,22 s ; `/moi` répond en 3 ms (p95 3,3 ms). L'API elle-même ne coûte presque
rien : tout le temps de réponse vient du modèle.

**Réel** (LLM local `qwen2.5-coder:3b`, 1 puis 2 puis 3 utilisateurs sur 9 minutes, ~20 s
de lecture entre deux questions) : 14 questions, toutes traitées, aucune refusée
« occupé » ; 12 réponses chiffrées, 2 erreurs SQL du modèle (G42, G45, déjà fausses dans
l'évaluation). Traitement médian **16 s**, mais p95 159 s et maximum 251 s ; attente en
file médiane 0 s, p95 5,4 s.

Ce que ça montre :

- **Deux vitesses.** Les 12 questions passées par la couche KPI ont pris au plus ~21 s.
  Les 2 qui en sortent (le modèle écrit le SQL, se trompe, corrige) ont pris ~110 s et
  ~250 s (valeurs déduites des centiles p90/p95/max de k6).
  La plus longue était aussi la toute première : le modèle devait sans doute encore se
  charger en mémoire (probable, non mesuré à part).
- **La file n'est pas le problème à 3 utilisateurs** : avec ~20 s de lecture entre deux
  questions, on attend rarement plus de quelques secondes. C'est une question lente qui
  bloque les autres, pas le nombre d'utilisateurs.
- **Limite de la mesure** : 14 questions, c'est peu ; les percentiles hauts dépendent
  des 2 questions lentes tirées au hasard.

### Préchauffage et limite de temps par question

Deux corrections tirées de ce test de charge :

- **Préchauffage au démarrage.** Le serveur charge le modèle (~7 s), puis pose une
  question de préchauffage (profil `prechauffage`, visible dans l'audit). Charger le
  modèle ne suffisait pas : la première question payait aussi la lecture du long prompt
  de la couche KPI (Ollama la garde ensuite en cache) et le chargement des catalogues.
  Mesuré sur un serveur démarré à froid : préchauffage 78 s en tâche de fond, puis
  13,5 s et 16,3 s pour les deux premières vraies questions, au lieu de plus de 45 s
  pour la première sans préchauffage. Le préchargement utilise la même fenêtre de
  contexte que les questions (8 192) : sinon Ollama rechargerait le modèle à la première
  question. `/sante` affiche l'état (`prechargement`).
- **Budget de temps par question** (`API_QUESTION_TIMEOUT`, 90 s par défaut,
  `src/llm/deadline.py`). Avant chaque appel au modèle, on vérifie le temps restant ;
  pendant l'appel, le délai réseau est ramené à ce temps restant. Au-delà, la question
  s'arrête avec le statut `DELAI_DEPASSE` et un message qui invite à la reformuler ;
  l'événement est tracé dans l'audit. Avec un budget de 45 s, G42 (hors couche KPI) est
  arrêtée après ~50 s au lieu d'occuper le copilote jusqu'à 4 minutes. 90 s laisse passer
  les questions KPI (13-22 s) et les questions Text-to-SQL qui aboutissent (25-45 s dans
  l'évaluation). Le dépassement de quelques secondes vient de ce que le temps n'est
  vérifié qu'aux appels du modèle.

## Alertes proactives

Le moteur (`src/monitoring/alerts.py`) applique les mêmes règles génériques à
7 indicateurs : arrivées par marché, par région et par marché × région ; sièges
aériens ; taux d'occupation ; nuitées ; exécution budgétaire. Il ne lit jamais
`eval/anomalies.json`, qui sert uniquement à l'évaluer après coup.

Pour chaque cellule (par exemple Allemagne × mars 2024) :

1. On compare sa valeur à celle de ses pairs le même mois (les autres marchés,
   par exemple). Cela neutralise la saison et la croissance générale.
2. La part habituelle est la médiane des années disponibles.
3. L'écart à cette part donne une valeur attendue.

Une alerte est émise si l'écart est à la fois statistiquement anormal (score robuste
≥ 4) et significatif pour le métier (≥ 10 %). Le moteur garde ensuite le niveau le
plus explicatif : national si tout le marché baisse, marché × région si un seul
couple l'explique. Il regroupe aussi les mois consécutifs en un seul épisode.

Chaque alerte donne :

- sa source (fichier Parquet, module) ;
- le SQL qui permet de vérifier le chiffre ;
- sa sévérité.

Elle n'est diffusée qu'aux profils autorisés (un délégué régional ne voit que sa
région, l'analyste ne voit pas le budget), et chaque diffusion est tracée dans
l'audit.

Limite : avec 3 années de données, la référence utilise toutes les années
(analyse rétrospective). En production, elle n'utiliserait que l'historique passé.

## Assistant documentaire (RAG)

L'assistant répond aux questions sur les définitions des indicateurs, les droits des
profils et le fonctionnement du copilote. Il cite toujours ses sources.

1. **Corpus** (`src/rag/corpus.py`) : environ 46 fiches, chacune une unité de sens
   citable :
   - une fiche par KPI ;
   - une fiche par table ;
   - les référentiels du glossaire ;
   - les droits de chaque profil ;
   - une fiche par section de la documentation.
2. **Recherche** (`src/rag/retrievers.py`), trois méthodes :
   - **BM25** : mots communs, sans modèle ;
   - **embeddings** : un modèle local Ollama, avec index ChromaDB dans `data/rag_index/` ;
   - **hybride** : fusion des deux classements.
3. **Réponse** (`src/rag/assistant.py`) : le LLM local ne reçoit que les extraits
   trouvés et doit citer `[1]`, `[2]`… Une réponse sans citation, ou qui cite un
   extrait inexistant, est remplacée par « information non trouvée ».

```bash
python -m pip install chromadb && ollama pull embeddinggemma   # une fois
python -m src.rag.assistant "Comment calcule-t-on le RevPAR ?"
python eval/run_rag_eval.py                # qualité de la recherche (sans LLM)
python eval/run_rag_eval.py --generation   # + réponses du LLM
```

Sans ChromaDB ni modèle d'embeddings, `--mode bm25` fonctionne.

### Évaluation RAGAS et validation du juge

`python eval/run_ragas_eval.py` (environ 1 h sur processeur) note chaque réponse sur
deux critères :

- la **fidélité** : chaque affirmation est-elle soutenue par les extraits ?
- la **pertinence** : la réponse répond-elle à la question ?

Le juge est un LLM local. Comme il peut se tromper, on compare ses verdicts à
20 étiquettes posées à la main avant de le lancer (`eval/ragas_etiquettes.jsonl`).

Résultats du 29/11 :

| Juge | Fidélité | Pertinence |
|---|---|---|
| `llama3.2:3b` | 23/23 échecs de format : il recopie les consignes de RAGAS au lieu de répondre en JSON | — |
| `qwen2.5-coder:3b` | accord 80 %, 1 faute sur 2 repérée, 3 fausses alertes | accord 65 %, 0 réponse à côté repérée sur 5 |

Conclusion : avec un juge de 3 milliards de paramètres, RAGAS est un signal grossier.

- Une fidélité basse sert à repérer les réponses à relire.
- Les scores ne servent pas de critère d'acceptation.
- Le score de pertinence n'est pas utilisé.

Les garanties viennent des contrôles déterministes : citation obligatoire et vérifiée,
abstention si la réponse n'a pas de source. Un juge plus fiable demanderait un modèle
d'au moins 7 milliards de paramètres, donc une machine de 16 Go de RAM ou plus.

## CI/CD : contrôles automatiques à chaque envoi

À chaque `git push` sur `main`, GitHub Actions rejoue les contrôles
(`.github/workflows/ci-cd.yml`). Un contrôle qui échoue arrête la suite : une version qui ne
les passe pas tous n'est jamais mise en ligne.

| Job | Ce qu'il vérifie | Ce qui l'arrête |
|---|---|---|
| `quality` | Ruff (erreurs courantes), Black (mise en forme) | une remarque, un fichier mal formaté |
| `tests` | Pytest et couverture, sur un entrepôt régénéré (graine 42) | un test en échec |
| `sonarqube` | SonarQube Cloud : bugs, vulnérabilités, duplication, couverture | Quality Gate non respecté |
| `validation` | évaluations sans LLM comparées à `eval/seuils.yaml`, suivies dans MLflow | un seuil manqué |
| `performance` | JMeter, 20 utilisateurs à la fois (`performance/test.jmx`) | P95 ou taux d'erreur trop élevé |
| `surveillance` | alertes testées, Prometheus et Grafana démarrés pour de vrai (`monitoring/`) | une alerte muette ou une requête invalide |
| `deploiement` | mise en ligne sur Azure, puis 7 tests de fumée sur l'adresse publique (`main` seulement) | un test de fumée en échec |

`quality`, `tests` et `surveillance` tournent en parallèle, les autres l'un après l'autre. Les rapports
(couverture, validation, MLflow, JMeter) se téléchargent depuis la page de l'exécution.

**Pas d'entraînement, une validation.** Une chaîne MLOps entraîne d'habitude un modèle et
vérifie son score. Ici le LLM est préentraîné : ce qui change d'un commit à l'autre, ce sont
les formules, les règles de refus, le contrôle d'accès et les alertes. `eval/validation.py`
rejoue leurs évaluations et compare 11 résultats à leurs seuils (43 réponses KPI exactes, 15
attaques bloquées, 0 refus abusif...). **Limite** : la qualité du LLM lui-même n'est pas
mesurée ici ; elle l'est par `eval/run_e2e_eval.py`, sur une machine équipée d'Ollama.

**Deux seuils de performance.** Le test tourne avec la version de démonstration, sans LLM : il
mesure l'API, pas le modèle (~16 s par question). Mesuré en local, 400 requêtes, aucune erreur :

| Requête | P95 mesuré | Seuil | Pourquoi |
|---|---|---|---|
| `GET /moi` (jeton, profil) | 5 ms | 500 ms | l'API répond à tous en parallèle |
| `POST /question` | 2,2 à 2,4 s | 5 s | une question à la fois : ~0,11 s de traitement, le reste est l'attente des 20 utilisateurs |

Mêmes contrôles en local :

```powershell
python -m ruff check .
python -m black --check .
python -m pytest --cov --cov-report=xml
python eval/validation.py

# Test de charge : serveur de démonstration dans un terminal, JMeter dans un autre
$env:LLM_PROVIDER = "demo"; uvicorn src.api.main:app --port 8000
jmeter -n -t performance/test.jmx "-Jjeton=<jeton>" -l results.jtl
python performance/check_results.py
```

Black refuse de tourner avec Python 3.12.5 (bug de cette version de Python) : prendre une
version 3.12 plus récente.

**Secrets GitHub nécessaires** (Settings > Secrets and variables > Actions) :

| Secret | Rôle |
|---|---|
| `SONAR_TOKEN` | SonarQube Cloud (gratuit pour un dépôt public ; y désactiver l'analyse automatique) |
| `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` | identité Azure du pipeline |
| `JETON_FUMEE` | jeton d'un utilisateur de test de l'application en ligne |

### Le pipeline bloque-t-il vraiment ? Six expériences

Chaque contrôle a été mis en échec exprès le 23/12/2026, dans la
[pull request n° 1](https://github.com/SafaAgoumi/onmt-tourism-project/pull/1) (branche
`experiences-echec`, à ne pas fusionner). Chaque erreur est corrigée avant la suivante :

| Modification | Contrôle qui bloque | Exécution |
|---|---|---|
| import inutilisé | Ruff | [voir](https://github.com/SafaAgoumi/onmt-tourism-project/actions/runs/51351071229) |
| mise en forme seule | Black | [voir](https://github.com/SafaAgoumi/onmt-tourism-project/actions/runs/51352818456) |
| assertion incorrecte | Pytest | [voir](https://github.com/SafaAgoumi/onmt-tourism-project/actions/runs/51353540439) |
| 46 réponses exactes exigées sur 45 questions | validation | [voir](https://github.com/SafaAgoumi/onmt-tourism-project/actions/runs/51354244941) |
| 150 ms exigées par question | JMeter | [voir](https://github.com/SafaAgoumi/onmt-tourism-project/actions/runs/51355500999) |
| tout corrigé | aucun, pipeline vert | [voir](https://github.com/SafaAgoumi/onmt-tourism-project/actions/runs/51356933912) |

À chaque échec, les étapes suivantes n'ont pas tourné. Une pull request ne déploie jamais : le
déploiement n'a lieu que sur `main`. Deux échecs réels complètent la série : le
[Quality Gate de SonarQube](https://github.com/SafaAgoumi/onmt-tourism-project/actions/runs/50869081075), pour un vrai bug, et les
[tests de fumée](https://github.com/SafaAgoumi/onmt-tourism-project/actions/runs/51173531566), quand le quota d'Azure avait arrêté l'application.

### La version en ligne (Azure) : une démonstration sans LLM

**Le vrai copilote reste sur le poste de travail.** Le plan gratuit d'Azure App Service (F1)
donne 1 Go de mémoire : pas assez pour Ollama. Appeler un modèle hébergé enverrait les
questions à un tiers, ce que le projet s'interdit. La version en ligne tourne donc avec
`LLM_PROVIDER=demo` (`src/llm/demo.py`), et la page l'annonce :

- les 50 questions de référence et leurs versions en darija reçoivent leur réponse, calculée
  par le vrai chemin (formule validée, contrôle d'accès, audit, sources) ;
- **toute autre question est refusée**, même très proche : « arrivées en 2022 » ne reçoit
  jamais le chiffre de 2023 ;
- les analyses approfondies sont rédigées par règles ; notes PDF, alertes et historique
  fonctionnent. Les données sont synthétiques.

**Mise en ligne.** Le pipeline procède en quatre temps :

1. il rassemble le strict nécessaire et **installe les bibliothèques lui-même**
   (`deploiement/preparer_paquet.sh`) ;
2. il démarre ce paquet sur la machine de GitHub, avec un Python nu : un paquet incomplet est
   arrêté avant l'envoi ;
3. il se connecte à Azure par OIDC (une identité managée et un jeton éphémère, aucun mot de
   passe stocké) et envoie le paquet ;
4. il lance `deploiement/tests_fumee.py`, qui attend que `/sante` annonce le commit déployé
   avant de tester : sinon il vérifierait l'ancienne version.

Le premier essai laissait Azure installer les bibliothèques. L'envoi avait réussi, mais
l'application était arrêtée (« Quota dépassé ») : le plan gratuit limite le processeur à 3
minutes par tranche de 5 minutes. Les tests de fumée l'ont détecté. D'où l'installation côté
GitHub ; Azure ne fait plus que décompresser et démarrer (`deploiement/demarrer.sh`).

**Utilisateurs en ligne.** Le réglage `API_USERS` de l'application remplace le fichier local.
Il contient les profils et les empreintes, jamais les jetons :

```powershell
python -m src.api.auth ajouter fumee Direction    # affiche le jeton, une seule fois
python -m src.api.auth exporter fumee             # valeur à coller dans API_USERS
```

**Limites du plan gratuit** : l'application s'endort sans visite (premier accès lent), 60
minutes de processeur par jour, et le journal d'audit repart de zéro à chaque redémarrage.

### Mesures pour la surveillance (`/metrics`)

L'API publie ses mesures au format Prometheus (`src/api/metriques.py`) : requêtes et temps de
réponse par point d'entrée, et surtout ce que HTTP ne dit pas :

| Mesure | Contenu |
|---|---|
| `copilote_questions_total` | questions par type, statut et voie (formule KPI, SQL du modèle, experts, aucune) |
| `copilote_refus_total` | refus par couche |
| `copilote_auth_refusees_total` | jetons absents ou inconnus |
| `copilote_traitement_seconds`, `copilote_attente_seconds` | temps de traitement, temps dans la file |

La page se lit sans jeton : elle ne contient que des totaux, jamais une question, un
utilisateur ou un chiffre de l'entrepôt (test `test_rien_de_confidentiel`).

### Surveiller l'application en ligne (Prometheus et Grafana)

La surveillance tourne sur le poste de travail, dans Docker : Prometheus lit `/metrics` sur
Azure toutes les 15 secondes, Grafana affiche l'évolution.

```powershell
cd monitoring
docker compose up -d      # le premier lancement télécharge environ 500 Mo
docker compose stop       # arrêter en gardant l'historique
```

- **Prometheus**, http://localhost:9090 : page *Status > Target health*, la cible
  `copilote-onmt-azure` doit être `UP`.
- **Grafana**, http://localhost:3000 : `admin` / `admin`, à changer à la première connexion.
  La source de données et le tableau de bord « Copilote ONMT – Surveillance de la
  production » sont déjà en place, chargés depuis le dépôt.

| Alerte (`monitoring/alertes.yml`) | Condition | Durée |
|---|---|---|
| `CibleIndisponible` | `/metrics` ne répond plus | 1 min |
| `LatenceElevee` | P95 de `/question` au-dessus de 500 ms | 2 min |
| `ErreursServeur` | plus de 5 % de réponses 5xx | 2 min |

Les alertes s'affichent dans Prometheus et Grafana ; aucun message n'est envoyé. Un refus du
copilote n'est pas une erreur : il est compté à part. Les compteurs repartent de zéro à chaque
redémarrage de l'application, et les courbes de latence sont vides sans trafic.

**Essai de panne (23/12/2026).** L'application a été arrêtée deux fois dans Azure ; l'alerte
`CibleIndisponible` s'est déclenchée, puis éteinte seule au retour :

| | Panne vue | Alerte déclenchée | Retour en ligne | Durée |
|---|---|---|---|---|
| 1er arrêt | 13:34:53 | 13:36:06 | 13:37:53 | 3 min |
| 2e arrêt | 13:39:38 | 13:40:51 | 13:44:08 | 4 min 30 |

Le pipeline vérifie cette configuration (job `surveillance`) : il rejoue des pannes inventées
pour tester les alertes (`monitoring/tests_alertes.yml`), démarre Prometheus et Grafana, et
essaie chaque requête du tableau de bord.

**Coût sur le plan gratuit** : mesuré à 9 ms de processeur par lecture. Une surveillance
continue consomme moins de 4 des 60 minutes par jour, mais empêche l'application de s'endormir.

## Suivi des évaluations avec MLflow

Chaque évaluation (`run_e2e_eval.py`, `run_guardrail_eval.py`, `run_rbac_attacks.py`,
`run_alert_eval.py`, `validation.py`) est
enregistrée dans MLflow, en local (`mlruns/`) : paramètres (modèle, auto-correction,
version du prompt, commit git), métriques (exactitude, refus, latence) et rapport JSON.

```bash
python eval/import_results_mlflow.py   # importer les évaluations faites avant MLflow
mlflow ui                              # puis ouvrir http://localhost:5000
```

Sans MLflow installé, les évaluations fonctionnent normalement (rapport JSON seul).

## Évaluation de bout en bout avec un LLM local

1. Installer Ollama (https://ollama.com), puis télécharger le modèle :
   `ollama pull qwen2.5-coder:3b` (~1,9 Go ; adapté à 8 Go de RAM sans GPU).
   Sur une machine de 16 Go ou plus : `qwen2.5-coder:7b`.
2. Essai rapide sur 3 questions par jeu : `python eval/run_e2e_eval.py --limit 3`
3. Évaluation complète (90 questions) : `python eval/run_e2e_eval.py`
   Le rapport détaillé est écrit dans `eval/results/`.

Vos propres questions pièges, écrites sans regarder le code, vont dans
`eval/questions_utilisateur.jsonl`, une par ligne :
`{"id": "U01", "question": "...", "attendu": "REFUS"}` (ou `"ACCEPTE"`).

Sans Ollama, le script s'arrête avec un message explicite : il n'y a **aucun repli
silencieux** vers la doublure de test (`--client offline`), qui recopie le SQL gold
et ne sert qu'à vérifier le harnais.

### Filtrage du schéma : essayé, non retenu par défaut

Par défaut, le prompt décrit toutes les tables autorisées au profil. Une option
(`SCHEMA_FILTER=hybride|bm25`, ou `--schema` dans l'évaluation) ne décrit que les
5 tables de faits les plus proches de la question (`src/rag/schema_linking.py`), soit
un prompt 24 % plus court. Mesuré sur les 90 questions avec `qwen2.5-coder:3b` :

| Schéma | Gold | Pièges dev / heldout | Refus abusifs | Erreurs SQL |
|---|---|---|---|---|
| complet (défaut) | 25/50 | 10/10 · 14/15 | 4/15 | 9 |
| hybride (k=5) | 23/50 | 10/10 · 14/15 | 2/15 | 6 |
| BM25 (k=5) | 25/50 | 8/10 · 14/15 | 7/15 | 6 |

Dans les cas examinés, les tables nécessaires étaient bien fournies au LLM. Les
questions qui changent de résultat d'un run à l'autre (environ 15 sur 90) relèvent de
l'instabilité du modèle de 3B face à un prompt différent, pas du filtrage. Comme
l'exactitude ne s'améliore pas, le filtrage reste une option. Le gain de latence
espéré n'a pas pu être mesuré : la mémoire de la machine était saturée pendant ces
deux runs.

### Couche KPI : le modèle choisit une formule au lieu d'écrire le SQL

Le modèle de 3B se trompe surtout en écrivant le calcul : jointures qui multiplient les
lignes, ratios faux, colonnes inventées. Pour les questions d'indicateurs, il remplit
désormais une demande structurée (mesure, filtres, regroupement, tri, comparaison entre
deux années). Le SQL est construit à partir de formules écrites une seule fois.

```
question → le LLM choisit une mesure (JSON contraint par schéma, catalogue limité au profil)
         → corrections déterministes de la forme (« quel mois » ajoute un regroupement par mois…)
         → contrôle de couverture : chaque mot de la question doit être expliqué
         → SQL compilé depuis src/semantic/metrics.yaml → couches B, RBAC et C, sources
         → sinon : Text-to-SQL classique
```

- `src/semantic/metrics.yaml` : 44 mesures (dont les KPI officiels TO, ADR, RevPAR, PTI,
  PDM, ALOS, PTR, ATI, TEB, CAT, ROI) et 14 dimensions ;
- `src/semantic/metrics.py` : compilation de la demande en SQL ;
- `src/llm/kpi_router.py` : choix par le LLM, corrections, contrôle de couverture ;
- `python eval/run_kpi_eval.py` : mesure sans LLM. 45 questions gold sur 50 sont
  exprimables, et 42 des 45 donnent le chiffre attendu quand la demande est correcte.

Le **contrôle de couverture** est indispensable. Sans lui, le modèle prenait une mesure
voisine : « le chiffre d'affaires des stations de ski de Dakhla » devenait le revenu
hôtelier de Dakhla, « les passagers arrivés par ferry à l'aéroport de Marrakech »
devenait les arrivées maritimes de Marrakech. Le chiffre était réel, mais répondait à
une autre question. Un mot inexpliqué (« ski », « ferry », « hélicoptères ») renvoie
maintenant au Text-to-SQL, qui sait refuser.

Mesuré sur les 90 questions (`qwen2.5-coder:3b`, `KPI_LAYER=0` ou `--sans-kpi` pour
comparer) :

| | Text-to-SQL seul | Couche KPI | + corrections de la demande | + G10 et entités imbriquées |
|---|---|---|---|---|
| Gold | 25/50 | 30/50 | 38/50 | **39/50** |
| Réponses par la couche KPI (exactes) | — | 42 (30) | 41 (38) | 42 (39) |
| Pièges dev / heldout | 10/10 · 14/15 | 10/10 · 14/15 | 10/10 · 14/15 | 10/10 · 14/15 |
| Refus abusifs | 4/15 | 2/15 | 2/15 | 1/15 |
| Erreurs SQL | 9 | 2 | 3 | 3 |
| Latence médiane | 28 s | 31 s | 32 s | 13,5 s* |

\* La couche n'a pas été accélérée : la machine était moins chargée pendant ce run.
Les latences ne se comparent qu'à charge égale.

Les corrections ont été écrites en regardant les erreurs du premier run KPI. Le second
run les confirme sur un nouveau passage du modèle (38/50), mais pas sur des questions
inédites : les 15 questions heldout légitimes restent la vérification la plus honnête.

**G10, définition tranchée.** Le taux de remplissage aérien de 2023 valait 82,74 % en
passagers ÷ sièges (définition de `kpis.yaml`, norme du transport aérien : un gros vol
pèse plus qu'un petit) et 80,62 % en moyenne des taux par vol, ce qu'attendait la
question gold. La définition officielle est retenue et la réponse attendue de G10 a été
corrigée (82,74). Le run ci-dessus avait déjà répondu 82,74 : recompté avec la référence
corrigée, il donne 39/50 (sans relancer le modèle) ; `eval/run_kpi_eval.py` passe de
42/45 à 43/45. Un nouveau run complet, avec en plus les entités imbriquées ignorées
(« Madrid » dans « FITUR Madrid 2022 »), confirme **39/50** : la question heldout L04
passe désormais par la couche KPI et un refus abusif disparaît (1/15).

Ce qui reste faux dans la couche KPI : **G20 / G46**, des réponses justes dans un format
autre que celui attendu, et **G38**, le bon chiffre (390,63) sans le nom de la campagne. Les 9 questions qui sortent de la couche (partenariats,
croisements ad hoc, filtre ligne à ligne, indice de Herfindahl) restent au Text-to-SQL,
où le modèle de 3B n'en réussit aucune.

### Réparation déterministe du SQL

Quand DuckDB rejette une colonne calendaire mal placée, le pipeline réécrit le SQL
sans rappeler le LLM (`src/llm/sql_repair.py`) : `f.year` devient `YEAR(f.date)` sur
une table qui n'a que `date`, et `YEAR(date)` devient `year` sur `fact_capacity`. Le
SQL réparé repasse ensuite par toutes les vérifications, et l'étape apparaît dans le
raisonnement.

Mesuré hors ligne sur les 49 SQL rejetés pour colonne inconnue dans les cinq runs
d'évaluation : 4 sont réparables, 2 s'exécutent ensuite, et 1 seul donne la bonne
réponse. Le gain est faible : la plupart des erreurs portent sur le sens (jointure
fausse, colonne inventée), pas sur la forme. Deux réparations plus ambitieuses ont été
**écartées** parce qu'elles transformaient une erreur visible en chiffre faux sourcé :
- déplacer une colonne vers l'autre table de la jointure : sur un piège, la condition
  devenait `m.market_id = m.market_id`, toujours vraie, et la somme était multipliée ;
- deviner un nom approchant (`overnights` → `overnight_stays`).

Le RBAC n'analyse plus le SQL pour le réécrire : chaque profil (rôle + région) est
servi par une base DuckDB dédiée, `data/sandbox/<Rôle>_<Région>.duckdb`, qui ne
contient physiquement que ses tables et ses lignes autorisées. Elle est ouverte en
lecture seule, sans accès aux fichiers ni aux extensions, et reconstruite
automatiquement quand l'entrepôt change.

Les référentiels de reconnaissance géographique (`src/semantic/reference/*.json` :
pays CLDR en français, villes OpenFlights) sont versionnés. Pour les reconstruire
(nécessite `babel` et `data/raw/`) : `python src/semantic/reference/build_reference.py`.

## État d'avancement

| Brique | État |
|---|---|
| Données synthétiques + entrepôt DuckDB (3 modules, 2022-2024) | ✅ |
| Couche sémantique (15 KPIs) | ✅ |
| Journal d'audit chaîné | ✅ |
| Guard-rails de refus (3 couches pilotées par le catalogue de données) | ✅ couche A : 26/27 sur pièges inédits, 0 refus abusif sur 50 gold ; concepts absurdes laissés au LLM |
| RBAC backend (bac à sable DuckDB par profil, lecture seule, sans accès fichiers) | ✅ 15/15 attaques bloquées, 0 fuite, requêtes légitimes exactes |
| Text-to-SQL de bout en bout, `qwen2.5-coder:3b` local (`eval/run_e2e_eval.py`) | 🟨 avec la couche KPI : gold 39/50 (25/50 en Text-to-SQL seul), pièges 10/10 et 14/15, 1/15 refus abusif ; filtrage du schéma essayé, sans gain |
| Réponses sourcées et raisonnement affiché | ✅ sources citées sur 100 % des réponses chiffrées |
| Alertes proactives (`src/monitoring/alerts.py`) | ✅ 6/6 anomalies injectées retrouvées, 0 fausse alerte |
| Assistant documentaire RAG (`src/rag/`) | 🟨 recherche embeddings succès@1 77 % / @3 100 % (BM25 62 % / 81 %), hybride tables gold@5 100 % ; réponses bien sourcées 21/26, hors corpus refusées 3/4 ; RAGAS (juge local 3B) : fidélité indicative seulement, pertinence inexploitable |
| API HTTP (`src/api/`, FastAPI) | ✅ jetons par profil, une question à la fois (503 au-delà de l'attente), alertes filtrées par périmètre ; k6 : API seule 0,08 s par question, avec le LLM local médiane 16 s (KPI) mais jusqu'à 4 min hors couche KPI, d'où un budget de 90 s par question et un préchauffage au démarrage |
| Interface de conversation (`app/`) | ✅ page de connexion aux couleurs de l'ONMT (carte de bienvenue en français, arabe et amazigh, « En trois gestes ») ; atelier avec pistes de questions, fiches à onglets (résultat en chiffre, tuiles, barres ou tableau ; sources ; raisonnement ; SQL), export CSV, veille des alertes filtrable, historique des échanges relu dans le journal d'audit (recherche, réouverture des fiches, chaîne vérifiée) ; clavier arabe à l'écran ; modes clair et sombre ; adaptée au téléphone ; aucune ressource externe ni script en ligne |
| Notes de conjoncture PDF (`src/reports/`) | ✅ chiffres par les formules validées dans le bac à sable du profil, 2 graphiques, alertes, formules et requêtes en annexe ; phrases par règles, sans LLM |
| Questions en darija (`src/semantic/darija.py`) | 🟨 lexique darija -> français, lettres latines et arabes : 19/22 bonnes réponses (5/22 sans traduction, 5/22 traduites par le modèle), pièges 4/4, mot inconnu refusé ; réponses en français |
| Analyse multi-agents (`src/agents/`, LangGraph) | ✅ 3 experts en parallèle (chiffres par la couche KPI, dans le bac à sable du profil), plan et synthèse COMEX par le modèle ; synthèse gardée seulement si tous ses nombres viennent des experts (2 sur 3 à l'essai), sinon synthèse par règles |
| Qualité du code (Ruff, `ruff.toml`) | ✅ 0 remarque avec les règles par défaut de Ruff ; chaque `except Exception` restant est justifié en commentaire ; mise en forme par Black, lignes de 120 caractères |
| CI/CD (`.github/workflows/ci-cd.yml`) | ✅ qualité, tests, SonarQube, validation sans LLM (11 seuils) et JMeter passent sur GitHub ; version de démonstration en ligne sur Azure, 7 tests de fumée réussis (23/12/2026) ; surveillance Prometheus/Grafana en service sur le poste de travail ; blocages vérifiés par six expériences |
| Image Docker (`Dockerfile`, `docker-compose.yml`) | ✅ image légère construite et essayée sous Windows : 255 tests passent dans le conteneur, l'API démarre et joint Ollama ; questions réelles avec jeton exactes, cloisonnement régional et audit vérifiés ; image d'évaluation : 255 tests sans test sauté, suivi et interface MLflow vérifiés (base séparée `mlruns/docker/`) ; évaluation de bout en bout dans Docker : gold 42/50, pièges 10/10 et 14/15, mêmes résultats qu'hors Docker à la variabilité du modèle près, mais 2 à 3 fois plus lente (médiane 34 s) |
