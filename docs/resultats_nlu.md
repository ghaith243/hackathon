# Résultats NLU darija

- Date de mesure (Tunis) · 2026-12-12
- Moteur voix configuré · off (évaluation sur texte)
- Modèle Gemini · non exécuté
- Embeddings · lexical seul
- Répétitions par phrase · 3

| Mode | Écriture | Intention | Top 1 | Top 3 | Clarifications / essai | Inversions | Accord 3/3 | pass^k | p50 ms | p95 ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Règles | Toutes | 45/45 | 30/30 | 30/30 | 0.13 | 0 | — | 15/15 | 7.93 | 14.59 |
| Règles | arabe | 15/15 | 9/9 | 9/9 | 0.20 | 0 | — | 5/5 | 5.00 | 13.13 |
| Règles | latine | 21/21 | 15/15 | 15/15 | 0.14 | 0 | — | 7/7 | 8.20 | 11.93 |
| Règles | mixte | 9/9 | 6/6 | 6/6 | 0.00 | 0 | — | 3/3 | 9.63 | 16.36 |

Comparaison Gemini et mesures voix à effectuer sur l’environnement connecté.

Limites. Corpus court rédigé pour le hackathon, sans essais avec de vrais passagers. La mesure de latence couvre le pipeline texte → décision, après chargement des services.
