# Cahier des Charges Pédagogique - Tourism Copilot (ONMT)

## 1. Contexte & Objectif
Le projet consiste à concevoir un assistant conversationnel et analytique intelligent (« Tourism Copilot ») pour l'Office National Marocain du Tourisme (ONMT), adapté aux contraintes d'un projet pédagogique d'ingénierie IA.

## 2. Périmètre des Données
- **Période temporelle** : 2022 à 2024 (36 mois d'historique).
- **Entités géographiques** : 12 régions marocaines.
- **Marchés cibles** : 15 marchés émetteurs internationaux.
- **Sources réelles de calibrage** : World Bank (totaux annuels), Kaggle Hotel Booking Demand (courbes d'occupation), OpenFlights (aéroports et routes).

## 3. Exigences Fonctionnelles
1. **Couche Sémantique & KPIs** : Calcul déterministe d'indicateurs standardisés (RevPAR, TCAM, ISM, Part de marché...).
2. **Text-to-SQL Robuste** : Génération de requêtes DuckDB sécurisées et refus immédiat sur données absentes.
3. **Architecture Multi-Agents** : Décomposition des requêtes complexes entre experts métier.
4. **Monitoring & Alertes** : Détection automatique des ruptures de tendance et anomalies.
5. **Génération de Rapports** : Production de notes de synthèse et documents PDF avec graphiques.
6. **Sécurité & Traçabilité** : Filtrage backend RBAC et registre d'audit append-only avec chaînage cryptographique.
