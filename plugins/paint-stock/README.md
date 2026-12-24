# Filament painter

<p align="center"><img src="logo.png" width="96" alt=""></p>

<details open>
<summary><b>English</b></summary>

3D print tool for Stellio (opens from the **Plugins** menu). Paints an STL / 3MF model with the colors of the spools in your filament stock and creates a painted 3MF (one color = one filament) for Bambu Studio / OrcaSlicer.

- Brush, paint bucket, fill all, eraser, undo/redo; colors come from your stock (manual, Spoolman, TigerTag)
- Navigation cube: click a face, edge or corner to snap the view, drag it to rotate, ⌂ to reset
- Send the painted file to your slicer, or open it directly in Mesh cut (Stellio 1.4.3 or later for Mesh cut)
- Optional printer choice when sending to the slicer: with Stellio 1.4.3 or later, its printer, process and filament settings are embedded in a temporary copy that is deleted automatically
- Per-face painting: painting the top does not color the sides; large faces are subdivided so part of a face can be painted
- Automatic region detection (sensitivity slider, target region count) and export profiles: Orca / Bambu (16 filaments), Snapmaker Orca (4), PrusaSlicer (8; experimental)
- Image stamp ("Image" tool, also Stencil › Image; option to ignore a white background): place a picture (a face on a figurine, a logo…) on the model, either as a one-colour shape or keeping the image colours matched to the filaments you picked; the image is sampled at full resolution and the mesh is subdivided only along colour edges (quality Standard / High / Maximum), the filament of each image colour can be chosen, and the stamp preview disappears when the pointer leaves the view
- Share of each filament shown while you paint; the original file is never modified
- Color lab recipes: the "Color lab recipes" panel lists the recipes of the Color lab plugin; one click adds the base filaments to the palette and creates the mix, which is sent to the slicer as a mixed-filament formula (Orca / Bambu and Snapmaker Orca profiles, not PrusaSlicer)
- Catalog of 151 patterns with filters (Animals, Camouflage, Nature, Geometric, Gradients, Art, Fun, Traditional), search and thumbnails: tiger, zebra, leopard, giraffe, python, peacock, camouflages, wood, marble, lava, tartans, bricks, cubes, stained glass, Mondrian, talavera, Greek key… (about 70 generators in many colors and settings), projected as box, plane, cylinder or sphere. Pattern colors are free: they are added to the palette even without the matching spool. Size, rotation, offset and fineness are adjustable; "My patterns" saves your settings (JSON export / import); undoable
- Needs the `ui`, `api:read` and `api:write` permissions (writes only the new 3MF), no network
- Face limit adapted to the machine (free RAM and core count: about 1,000,000 faces on a Raspberry Pi, up to 2,000,000 on a powerful PC; `STELLIO_PLUGIN_MAX_FACES` to force it): above it the model is simplified with a notice; step-by-step progress bar while loading and computing

Signed plugin with built-in code: it installs only if its signature is valid and Stellio trusts the key (Stellio 1.2.0 or later).

Install: Plugins › Catalogue › Filament painter › Install, then enable it.
</details>

<details>
<summary><b>Français</b></summary>

Outil d'impression 3D pour Stellio (menu **Plugins**). Peint un modèle STL / 3MF avec les couleurs des bobines de votre stock et crée un 3MF peint (une couleur = un filament) pour Bambu Studio / OrcaSlicer.

- Pinceau, pot de peinture, tout remplir, gomme, annuler/rétablir ; couleurs issues de votre stock (manuel, Spoolman, TigerTag)
- Cube de navigation : cliquez une face, une arête ou un coin pour changer de vue, glissez-le pour pivoter, ⌂ pour revenir à la vue initiale
- Envoi du fichier peint vers votre slicer, ou ouverture directe dans Mesh cut (Stellio 1.4.3 ou plus pour Mesh cut)
- Choix facultatif de l'imprimante à l'envoi au slicer : avec Stellio 1.4.3 ou plus, ses réglages imprimante, process et filament sont embarqués dans une copie temporaire supprimée automatiquement
- Peinture par face : peindre le dessus ne colore pas les côtés ; les grandes faces sont subdivisées pour en peindre une partie
- Détection automatique des régions (sensibilité, nombre de régions visé) et profils d'export : Orca / Bambu (16 filaments), Snapmaker Orca (4), PrusaSlicer (8 ; expérimental)
- Tampon d'image (outil « Image », aussi Pochoir › Image ; option pour ignorer un fond blanc) : pose une image (un visage sur une figurine, un logo…) sur le modèle, en une seule couleur ou en gardant les couleurs de l'image réparties sur les filaments choisis ; l'image est lue en pleine résolution et le maillage n'est subdivisé que le long des contours de couleur (qualité Standard / Haute / Maximale), le filament de chaque couleur de l'image se choisit, et l'aperçu du tampon disparaît quand la souris quitte la vue
- Part de chaque filament affichée pendant la peinture ; le fichier d'origine n'est jamais modifié
- Recettes Color lab : le panneau « Recettes Color lab » liste les recettes du plugin Color lab ; un clic ajoute les filaments de base à la palette et crée le mélange, envoyé au slicer sous forme de formule de filament mixte (profils Orca / Bambu et Snapmaker Orca, pas PrusaSlicer)
- Catalogue de 151 motifs avec filtres (Animaux, Camouflage, Nature, Géométriques, Dégradés, Art, Amusants, Traditionnels), recherche et vignettes : tigre, zèbre, léopard, girafe, python, paon, camouflages, bois, marbre, lave, tartans, briques, cubes, vitrail, Mondrian, talavera, grecque… (environ 70 générateurs déclinés en couleurs et réglages), projetés en boîte, plan, cylindre ou sphère. Les couleurs du motif sont libres : elles sont ajoutées à la palette même sans la bobine correspondante. Taille, rotation, décalage, finesse réglables ; « Mes motifs » enregistre vos réglages (export / import JSON) ; annulable
- Permissions `ui`, `api:read`, `api:write` (n'écrit que le nouveau 3MF), aucun réseau
- Plafond de faces adapté à la machine (RAM libre et nombre de cœurs : environ 1 000 000 de faces sur un Raspberry Pi, jusqu'à 2 000 000 sur un PC puissant ; `STELLIO_PLUGIN_MAX_FACES` pour l'imposer) : au-delà, le modèle est simplifié avec un avis ; barre de progression par étapes pendant le chargement et le calcul

Plugin signé à code intégré : il ne s'installe que si sa signature est valide et que Stellio fait confiance à la clé (Stellio 1.2.0 ou plus).

Installation : Plugins › Catalogue › Peinture filaments › Installer, puis l'activer.
</details>
