# Color lab

Plugin for [Stellio](https://github.com/stellio-app/stellio). Create your own colors from the spools of **your** filament stock.

- **My lab**: click spools of your stock (up to 4), set their shares with sliders, see the resulting color live (same blending as the Filament painter mixer), add optional temperatures and a note, save the recipe.
- **Match a color**: pick any color; the lab searches the best recipe (1 to 3 spools, 5 % steps) with the spools you actually have and tells how close it is.
- **Random**: *achievable random color* draws a random color and finds how to make it with your stock; *random mix* draws spools and shares at random. Open a result in the lab or save it.
- **My recipes**: export / import as JSON (recipes already present are skipped).
- **Community**: recipes published by other makers (public domain, CC0). Each card tells whether you own every spool of the mix. Add it to your recipes or open it in the lab.
- **Share**: no GitHub account needed. The recipe (name, brand, material, exact color, mix, temperatures, note, your chosen nickname) goes to a dedicated relay that files it in a public repository dedicated to color profiles, where it is checked before appearing on the profiles site. Price, stock quantities and locations are never sent.
- **Remove from site**: a shared recipe shows a *Shared* tag and a *Remove from site* button (second click to confirm). The plugin keeps a secret key per shared recipe on your computer; only its SHA-256 hash is published, so only you can remove your recipe. A recipe not yet published is simply cancelled.

Permissions: `ui`, `api:read` (reads your filament stock), `api:write`, `network` (community list and sharing). Routes: `/api/x/color-lab/…`.

# Laboratoire de couleurs

Plugin pour [Stellio](https://github.com/stellio-app/stellio). Crée tes propres couleurs avec les bobines de **ton** stock de filament.

- **Mon labo** : clique des bobines de ton stock (4 au plus), règle leurs parts avec les curseurs, vois la couleur obtenue en direct (même mélange que celui de Filament painter), ajoute des températures et une note facultatives, enregistre la recette.
- **Approcher une couleur** : choisis une couleur ; le labo cherche la meilleure recette (1 à 3 bobines, par pas de 5 %) avec les bobines que tu possèdes et indique à quel point elle s'en approche.
- **Au hasard** : *couleur aléatoire réalisable* tire une couleur et cherche comment la faire avec ton stock ; *mélange au hasard* tire des bobines et des parts. Ouvre un résultat dans le labo ou enregistre-le.
- **Mes recettes** : export / import en JSON (les recettes déjà présentes sont ignorées).
- **Communauté** : recettes publiées par d'autres makers (domaine public, CC0). Chaque carte indique si tu possèdes toutes les bobines du mélange. Ajoute-la à tes recettes ou ouvre-la dans le labo.
- **Partager** : aucun compte GitHub nécessaire. La recette (nom, marque, matière, couleur exacte, mélange, températures, note, ton pseudo) part vers un relais dédié qui la dépose dans un dépôt public réservé aux profils de couleur ; elle est vérifiée avant d'apparaître sur le site. Prix, quantités en stock et emplacements ne sont jamais envoyés.
- **Retirer du site** : une recette partagée affiche l'étiquette *Partagée* et un bouton *Retirer du site* (second clic pour confirmer). Le plugin garde sur ton ordinateur une clé secrète par recette partagée ; seul son hash SHA-256 est publié, donc toi seul peux retirer ta recette. Une recette pas encore publiée est simplement annulée.

Permissions : `ui`, `api:read` (lit ton stock de filament), `api:write`, `network` (liste communautaire et partage). Routes : `/api/x/color-lab/…`.
