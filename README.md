# Track Shop Advice

Dis à Claude « sors-moi 5 commerces à Gràcia, Barcelone » : il trouve des
commerces indépendants **sans site web**, vérifie chacun et te remet un constat
avec l'adresse, l'activité, les contacts publics et les pages vues.

*In English: ask Claude "find me 5 local shops without a website in Gràcia,
Barcelona". It works in any city covered by OpenStreetMap and answers in your
language. The setup steps below are the same; the command line is in French.*

## Première utilisation

Il faut Python 3.12 ou plus récent et Claude Code, sur un Mac. Linux devrait
marcher mais n'a pas été essayé ; Windows n'est pas pris en charge.

1. **Installer le plugin** :

   ```sh
   claude plugin marketplace add nidhallat123-dev/track-shop-advice
   claude plugin install track-shop-advice@track-shop-advice
   ```

2. **Créer sa propre clé Google** sur [console.cloud.google.com](https://console.cloud.google.com) :
   créer un projet, activer **Places API (New)**, créer une clé API et la
   limiter à cette seule API. Google demande un compte de facturation, même pour
   rester dans la partie gratuite.
3. **Enregistrer la clé.** Dans une nouvelle session de Claude Code, demander
   « donne-moi la commande pour enregistrer ma clé du tracker », puis coller cette
   commande dans un terminal. Ne jamais écrire la clé dans la conversation.
4. Dire à Claude : « sors-moi 5 commerces à … ».

**Coût :** Google offre par mois 1 000 recherches du type utilisé ici (vérifié en
décembre 2026). L'outil s'arrête à 32 par jour et 990 par mois. Ce compteur est sur
l'ordinateur : il ne voit pas une clé utilisée ailleurs, sauf avec la lecture Google
Cloud décrite plus bas. Avec un compte payant, mettre aussi la limite SearchText à
32 par jour dans la page Quotas de Google Maps Platform.

**Données :** tout reste sur l'ordinateur, dans `~/.local/share/track-shop-advice/`
(ou `data/` si l'outil est utilisé depuis son dossier de développement).

## Commandes

Depuis la racine du projet :

```sh
python3 -m tsa importer --zone "Le Plateau-Mont-Royal"
python3 -m tsa verifier --zone "Le Plateau-Mont-Royal" --limite 20 --dry-run
python3 -m tsa verifier --zone "Le Plateau-Mont-Royal" --limite 20
python3 -m tsa chercher --zone "Le Plateau-Mont-Royal" --csv
python3 -m tsa constat --zone "Le Plateau-Mont-Royal"
python3 -m tsa constat --zone "Le Plateau-Mont-Royal" --nombre 5 --appels-max 40 --json
python3 -m tsa constat --zone "Le Plateau-Mont-Royal" --sans-site --appels-max 20
python3 -m tsa quota
```

`--dry-run` montre le nombre d'appels prévus sans contacter Google.
`chercher` accepte aussi `--couleur` et `--type` ; `--csv` écrit dans `exports/`.

`constat --sans-site` retient les fiches Google sans site à elles (jaune), en plus
des commerces sans fiche trouvée (rouge). Une page Facebook ou une plateforme de
livraison ne compte pas comme un site. Demander le site coûte le tarif Enterprise :
plafonds séparés de 32 par jour et 990 par mois.

`constat` présente par défaut 5 commerces vérifiés, rouges puis orange, hors
chaînes et hors commerces déjà présentés. Il accepte `--type` (valeur stockée
exacte), `--nombre` et `--deja-vus`. Sans `--appels-max` (défaut : 0), il reste
local et ne lit aucune clé. Avec un plafond positif, il vérifie les commerces
manquants un par un, sous QuotaGuard, et s'arrête dès le nombre atteint. Les
fiches récentes passent d'abord ; une fiche OSM inchangée depuis 3 ans passe en
dernier, avec un avertissement. Un arrêt
quota/Google affiche les constats disponibles et retourne 1. Un lot insuffisant
sans erreur retourne 0 ; comparer `trouves` à `demandes` en JSON.
Pour ces appels, `constat` vérifie d’abord les commerces sans site ni réseau connu dans la source, en commençant par ceux sans téléphone ni courriel, puis les commerces avec un site ou un réseau connu, par identifiant croissant dans chaque groupe.

Chaque constat donne les contacts OSM, liens connus, raisons, date et sources.
La recherche Google Maps proposée reste une recherche à faire. « Rien trouvé »
ne prouve pas une absence sur Internet ; la source Ville ne fournit jamais de
site, téléphone ou réseau. Les contacts et tous les liens OSM sont conservés au
prochain import ; une ancienne base migre automatiquement sans nouvel appel.
En JSON, stdout contient seulement `{demandes, trouves, constats, appels, tarif,
quota, attribution}` ; les diagnostics vont sur stderr. Un affichage réussi et vidé
sur stdout inscrit les commerces dans `constats` pour les prochaines demandes.

## Autres villes

```sh
python3 -m tsa importer --ville "Barcelone, Espagne" --zone "Gràcia"
python3 -m tsa constat --ville "Barcelone, Espagne" --zone "Gràcia" --appels-max 40
```

Le noyau est le même ; Nominatim trouve la limite administrative et OSM fournit
les commerces. Le pays est obligatoire, `--zone` est un quartier facultatif. Une
très grande ville entière peut être refusée par OSM : préciser un quartier.
Un commerce appartient à la dernière zone importée qui le contient : réimporter
la ville après un de ses quartiers, ou l'inverse, le déplace.
Hors Québec, `config/chaines.txt` ne s'applique pas : seuls la marque OSM et le
nom répété à 3 emplacements du même pays comptent. La couverture OSM varie selon
la ville. Chaque utilisateur doit avoir sa propre clé Google.

## Skill Claude

[SKILL.md](skill/track-shop-advice/SKILL.md) décrit le parcours complet : import
gratuit si nécessaire, constat, puis recherche web et ouverture des pages par
Claude pour chaque commerce. Le programme seul ne fait pas cette recherche web.

## Chaînes et franchises

Elles ne sont jamais envoyées à Google et n'apparaissent pas dans les résultats.
Un commerce est exclu si une seule de ces règles s'applique :

1. OpenStreetMap lui donne une marque ;
2. son nom est dans `config/chaines.txt` ;
3. le même nom, non générique, existe à au moins 3 emplacements.

Pour exclure une autre chaîne, ajouter une ligne dans `config/chaines.txt`.
`=Nom` exige le nom exact ; sans `=`, il suffit que le nom contienne ces mots.
Le filtre peut laisser passer une chaîne peu connue ou exclure un indépendant.

## Consommation réelle Google Cloud

`python3 -m tsa quota --google` lit dans Cloud Monitoring les appels Google Places
comptés par Google. Il faut un compte de service du même projet que la clé
Places, avec le seul rôle « Lecteur Monitoring », et son fichier JSON dans
`~/.config/track-shop-advice/` (droits 600). Le projet est lu dans ce fichier.
Les chiffres ont environ 5 minutes de retard : le compteur local reste le frein.
Avec ce fichier, chaque lot de recherches commence par remonter le compteur local
au compte de Google s'il est plus élevé (base effacée, clé utilisée ailleurs). Si
la lecture échoue, aucune recherche n'est lancée. Sans fichier, seul le compteur
local protège.

Avec un compte Google Cloud en essai gratuit, la limite SearchText par jour n'a
pas pu être abaissée (constaté le 2026-12-24, valeur : 75 000). En passant à un
compte payant, la mettre à 160 dans la page Quotas avant toute recherche.

## Limites

Le quota réserve chaque appel avant son envoi, sans remboursement : alerte à
4 000 appels par mois, arrêt à 4 990 par mois ou 160 par jour, selon le fuseau
America/Los_Angeles. L'alerte et l'arrêt affichent aussi une notification macOS.
Le nom, l'adresse et la position fournis par Google ne sont pas enregistrés.
Une fiche introuvable ne prouve pas que le commerce est absent d'Internet.

## Tests

`python3 -m unittest discover -s tests`

Sources : © les contributeurs d'OpenStreetMap (ODbL) · Ville de Montréal (CC-BY 4.0) · Google Maps

## Licence

Code sous licence [MIT](LICENSE). Les données d'OpenStreetMap restent sous ODbL.
