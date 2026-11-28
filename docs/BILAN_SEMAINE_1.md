# Bilan de la première semaine de collecte

Période : du 22 novembre 2026 19:22 UTC au 28 novembre 2026 13:05 UTC (environ 5 jours 18 heures). Les ordres réels de `forced:director` ont commencé le 23 novembre à 08:52 UTC ; avant, la méthode des ordres réels était `skills:director`, qui n'a passé aucun ordre.

Réglages gelés : démo automatique, 7 instruments analysés et tradés, consultation de l'IA toutes les 60 minutes, trois variantes (compétences, forcé, forcé sans compétences), panier en simulation seule, étude des sorties active, risque 0,5 % par ordre, perte maximale 10 % par jour, risque ouvert 3,5 %, 7 positions au plus.

## 1. Ce que le bot a fait

- 24 744 cycles d'analyse, 984 consultations de l'IA, plusieurs dizaines de milliers de décisions simulées. Aucune erreur du pilote lui-même.
- Disponibilité : environ 81 %. Onze interruptions de plus de 20 minutes, 1 574 minutes au total (26 heures) : une ou deux par jour vers 07:30-09:00 et 13:30-16:00 UTC, et une nuit entière (28 novembre 03:49 à 11:39). Cause probable : mise en veille du PC ou perte de connexion à MetaTrader (394 refus de connexion « code -6 », surtout à la fin de ces trous). Non confirmé. Le rapport automatique affiche « 8 interruptions » car sa liste est limitée à 8 : le vrai chiffre est 11 (défaut mineur à corriger).
- Pannes de l'IA : environ 490 appels en échec, surtout le 26 novembre de 06:00 à 16:00 UTC (erreurs HTTP du service d'IA). 47 consultations ont eu moins de deux analystes qui répondent.
- Coût de l'IA sur la période : environ 38 $ (graphique 16,35 $, quantitatif 14,20 $, directeur 6,04 $, actualités 1,34 $), soit 6 à 7 $ par jour.
- Sécurité : 51 ordres refusés par les barrières (normal), 2 ordres « incertains » (un ancien du 22 novembre, un sur l'or le 27 novembre à 19:46 qui a déclenché le kill switch pendant 2 h 16, relâché par toi à 22:02). Le courtier ne montre aucune position sur l'or : l'ordre incertain n'a pas ouvert de position.
- Cinq positions étaient ouvertes au moment du bilan (toutes à la vente, −46 $ flottants), avec stop et objectif chez le courtier.

## 2. Résultats des ordres réels (compte démo)

Depuis le 23 novembre 08:52 (méthode `forced:director`) : 355 ordres fermés, **+709 $ net**, 45 % de gagnants, gain moyen +49,5 $, perte moyenne −37,5 $.

| Sortie | Nombre | Résultat |
|---|---|---|
| Objectif | 59 | +5 590 $ |
| Stop | 126 | −6 215 $ |
| Fermeture programmée à l'horizon | 170 | +1 334 $ |

Par jour : 23/11 +29, 24/11 +37, **25/11 +725**, 26/11 +383, 27/11 −462, 28/11 −3. Sans le 25 novembre, le total est de −16 $. Perte maximale cumulée en cours de semaine : −805 $.

Par instrument : Crash 500 +668 (48 ordres), XAUUSD +543 (28), Drift Switch 10 +367 (59), Boom 500 +86 (45), Drift Switch 20 −62 (56), Drift Switch 30 −399 (72), Volatility 10 −495 (47, 28 % de gagnants). Achats +1 208 $ (168 ordres), ventes −499 $ (187).

**Ce résultat n'est pas statistiquement différent de zéro** : gain moyen par ordre +2,0 $, intervalle à 95 % de −2,9 $ à +6,6 $ (calculé par jour), statistique t = 0,71. Il dépend d'une seule journée.

Fidélité de la simulation : sur 345 ordres réels reliés à leur double simulé, 312 (90 %) ont le même signe. La simulation reproduit donc bien le réel ; le résultat moyen simulé sur ces mêmes décisions est de +0,07 R, c'est-à-dire presque nul.

## 3. Résultats des simulations et comparaisons

Règles du rapport (fixées avant de lire les données) : aucun instrument ne ressort, aucun effet des compétences démontré, délai et objectif à garder.

Comparaison avec la pièce de monnaie, tous instruments confondus (analyse complémentaire, non prévue d'avance, intervalles calculés par instrument et par jour) :

- **Positions simulées (R)** : aucune méthode ne se distingue du hasard. Par exemple `forced:director` +0,06 R, intervalle [−0,28 ; +0,41].
- **Direction à 6 bougies** (déplacement signé en distances de stop, après écart d'achat-vente) : toutes les méthodes battent légèrement la pièce, de +0,2 à +0,3 distance de stop. Les chiffres : `det:graph` (règle sans IA) +0,31 [+0,14 ; +0,50], `forced:quant` +0,28, `forced:director` +0,25 [+0,07 ; +0,44], `plainforced:director` +0,28. La pièce perd 0,20 (le coût de l'écart) ; les méthodes tournent autour de zéro. Le signal existe donc mais il a la taille du coût : il ne rapporte presque rien.
- **La règle sans IA (`det:graph`) fait aussi bien que l'IA.** Les analystes IA n'apportent rien de démontré par rapport à elle.
- **Effet des compétences** (forcé avec contre forcé sans) : quantitatif +0,045 R [+0,001 ; +0,088], graphique −0,042 R [−0,099 ; +0,011], directeur −0,008 R [−0,036 ; +0,019]. Aucun effet constant. Un seul intervalle effleure zéro, sans correction du nombre de comparaisons.
- **Étude des sorties** : les 9 combinaisons (24, 48, 96 bougies × objectif 1, 1,5, 2) donnent entre −0,06 et −0,01 R. Aucune ne bat le réglage actuel (48 bougies, 2×).
- **Paniers simulés** : 488 paniers, −1,14 $ par panier (170 objectifs, 173 stops, 145 fins de délai). Aucun intérêt démontré.

Par instrument (positions simulées de `forced:director`) : XAUUSD +0,59 R (31 positions), Crash 500 +0,04, Drift Switch 20 −0,02, Drift Switch 10 −0,03, Boom 500 −0,07, Drift Switch 30 −0,10, Volatility 10 −0,20. Volatility 10 et Drift Switch 30 sont négatifs en simulation et en réel. L'or est positif dans les deux, avec peu de données. Crash 500 est très positif en réel (+668 $) et nul en simulation : probablement de la chance.

## 4. L'analyse est-elle bonne ?

Elle n'est pas prouvée bonne. Elle n'est pas non plus prouvée mauvaise.

- Il existe un petit signal de direction à court terme, de l'ordre du coût d'un achat-vente. Il est présent chez toutes les méthodes, y compris la règle simple sans IA.
- Aucune méthode ne démontre un gain en positions complètes (stop, objectif, délai).
- **Les analystes avec compétences n'ont jamais pris position** : 775 réponses « attendre » sur 775, pour le graphique, le quantitatif, le directeur de consensus et le directeur IA. Les raisons, relevées dans leurs textes : le coût en R est impossible à calculer « sans distance de stop prévue » (information qui ne leur est pas donnée), l'échantillon est trop petit (la compétence exige 30 pics, la fenêtre de 199 bougies n'en contient que 3 à 5), aucun test corrigé n'est fourni. Les compétences exigent donc des données que le système ne leur donne pas. L'effet des compétences n'est pas réfuté : il n'a pas pu être testé dans ce format.
- Le « directeur » des variantes avec compétences, forcé et forcé sans compétences est une règle de consensus (deux analystes d'accord, aucun contre), pas une IA. Seul `ai:director` est une IA, et il a répondu « attendre » 775 fois en coûtant 6 $.
- Pour l'ordre réel, `forced:director` suit donc le vote des deux analystes graphique et quantitatif.

## 5. Ce que je recommande de décider

1. Continuer une deuxième semaine avec les mêmes réglages : une semaine ne suffit pas (100 à 150 paires par instrument, intervalles larges). Ne rien changer pendant ce temps.
2. Avant de juger les compétences : leur fournir la distance de stop prévue, les statistiques déjà calculées (spikes sur une fenêtre assez longue, test corrigé). Aujourd'hui elles ne peuvent pas dire acheter ou vendre. C'est du code, à faire seulement si tu le demandes.
3. Réduire le coût : `ai:director` (6 $) n'a jamais décidé. La règle sans IA (`det:graph`) fait aussi bien que les analystes IA sur la direction.
4. Stabiliser le PC : réglages d'alimentation (aucune mise en veille, fermeture du capot sans effet) et reprise après coupure, pour passer de 81 % à plus de 95 % de disponibilité.
5. Corriger le défaut du rapport (liste des interruptions limitée à 8).
6. Ne pas activer le panier réel : aucun intérêt démontré.
