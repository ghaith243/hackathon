# Jeu de test darija pour Rafik

Le corpus propose 20 demandes écrites pour le hackathon. Il couvre 8 demandes en arabe, 8 en alphabet latin et 4 demandes mêlant darija et français. Il contient quatre demandes ambiguës, quatre négations ou annulations, cinq demandes avec un indice horaire et deux graphies volontairement fautives (`pastuer`, `rabtah`).

Les cinq lignes marquées `exemple` alimentent `app/nlu/data/prompt_examples.json`. Une demande générique conserve une destination JSON nulle dans les exemples. Les quinze lignes `mesure` servent à l'évaluation. Le jeu reste à relire par un locuteur tunisien, y compris les variantes du glossaire et la table arabizi. Les phrases et les labels ont été préparés ensemble pour la démo. Cette proximité avec le catalogue favorise le score de référence.

Le catalogue utilise des points de démonstration dans le Grand Tunis. Pour les quartiers, le point représente la localité. Pour les établissements, le point représente le lieu cartographié. L'entrée accessible et le point de dépose restent à vérifier sur le terrain.

| Lieu | Source du point |
|---|---|
| Clinique Pasteur | [Site de la clinique](https://cliniquepasteurtunis.com/la-clinique/), [point cartographique R5XX+PC7](https://www.google.com/maps/search/?api=1&query=R5XX%2BPC7%2C+Tunis) |
| Clinique Taoufik | [OpenStreetMap](https://www.openstreetmap.org/node/6356955485) |
| Hôpital Charles Nicolle | [Ministère de la Santé](https://santetunisie.rns.tn/fr/component/eps/?idg=100), [OpenStreetMap](https://www.openstreetmap.org/way/95130049) |
| Hôpital La Rabta | [Ministère de la Santé](https://santetunisie.rns.tn/fr/component/eps/?idg=100), [OpenStreetMap](https://www.openstreetmap.org/way/95139152) |
| La Marsa et Le Bardo | [La Marsa](https://www.openstreetmap.org/node/287547219), [Le Bardo](https://www.openstreetmap.org/node/287558953) |
| Gare de Tunis | [Point cartographique](https://www.openstreetmap.org/?mlat=36.795128&mlon=10.180656#map=18/36.795128/10.180656) |

## Audio

Placer dix enregistrements de l'équipe dans `tests/darija/audio/`, sans données personnelles. Depuis `backend` avec FFmpeg et FFprobe disponibles dans le PATH, lancer `python -m scripts.compare_stt`. Renseigner les variables LLM Gemini et la clé Groq dans `.env`. Conserver les temps mesurés et relire les transcriptions avant de choisir un moteur.
