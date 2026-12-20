# 3D cutter

<p align="center"><img src="logo.png" width="96" alt=""></p>

<details open>
<summary><b>English</b></summary>

3D print tool for Stellio (opens from the **Plugins** menu). Cuts an STL / 3MF model with one or more planes so that it fits your print bed.

- Preview (WebGL) with a different color on each side of every cut plane; automatic cuts for the bed size
- Navigation cube: click a face, edge or corner to snap the view, drag it to rotate, ⌂ to reset
- Connectors between the pieces: pegs, dowels, magnet pockets or none; round, square or cross shapes; adjustable clearance
- Pieces laid flat on their cut face and packed on plates; assembly guide as a PDF (optional, off by default); each piece is closed and cleaned of flat triangles, and the 3MF keeps its colours
- Zone cut (new tab): detach a free-form zone of the surface as a separate piece, picked by clicking auto-detected regions (sensitivity slider, target count) or by tracing a closed contour point by point that follows the mesh edges and is attracted to creases
- Region list (size and dimensions of each region, multi-select, merge, subdivide), smooth shading, a confirmation window before each cut, and one piece per separate zone of the selection, optional locking studs (bumps fitting into pits, one larger stud acts as a key)
- Horizontal and vertical rings (zone cut): one click on the model draws the ring where the plane through that point meets the surface (for example around a wrist) and splits the surface in two; arrow buttons or keys move it by a set step (1 mm by default) for a precise position; pick the side to detach; a ring can be turned into editable points, a section of it deleted and the gap completed with your own points, and rings can be combined with points; the ring is drawn as a flat line and, with the "Flat cut" option, the cut is a true plane (the clearance is taken on the flat face)
- Adjustable thickness, assembly clearance (0 = gapless, for multicolour parts), joint smoothing and voxel resolution; successive cuts with undo / redo; exploded view; a check of the pieces (closed, no overlap, volume); 3MF export with one colour per piece, laid flat or assembled
- The original file is never modified. Needs the `ui`, `api:read` and `api:write` permissions (writes only the new file), no network

Signed plugin with built-in code: it installs only if its signature is valid and Stellio trusts the key (Stellio 1.2.0 or later). Heavy cuts run in the background when Stellio 1.2.2 or later provides it.

Install: Plugins › Catalogue › 3D cutter › Install, then enable it.
</details>

<details>
<summary><b>Français</b></summary>

Outil d'impression 3D pour Stellio (menu **Plugins**). Découpe un modèle STL / 3MF avec un ou plusieurs plans pour qu'il tienne sur votre plateau.

- Aperçu WebGL avec une couleur de chaque côté du plan de coupe ; coupes automatiques selon la taille du plateau
- Cube de navigation : cliquez une face, une arête ou un coin pour changer de vue, glissez-le pour pivoter, ⌂ pour revenir à la vue initiale
- Connecteurs entre les pièces : tenons, goujons, logements d'aimants ou aucun ; formes ronde, carrée ou croix ; jeu réglable
- Pièces posées à plat sur leur face de coupe et rangées sur des plateaux ; guide d'assemblage en PDF (facultatif, décoché par défaut) ; chaque pièce est refermée et débarrassée des triangles plats, et le 3MF garde ses couleurs
- Découpe par zones (nouvel onglet) : détachez une zone libre de la surface en pièce séparée, choisie en cliquant des régions détectées automatiquement (sensibilité, nombre visé) ou en traçant point par point un contour fermé qui suit les arêtes du maillage et se laisse attirer par les plis
- Liste des régions (taille et dimensions de chaque région, sélection multiple, fusion, subdivision), rendu lissé, fenêtre de confirmation avant chaque découpe et une pièce par zone séparée de la sélection, verrouillage optionnel par ergots (bossettes dans des alvéoles, un ergot plus gros sert de détrompeur)
- Anneaux horizontal et vertical (découpe par zones) : un clic sur le modèle trace l'anneau où le plan passant par ce point coupe la surface (par exemple le tour d'un poignet) et sépare la surface en deux ; les flèches (boutons ou clavier) le déplacent d'un pas réglable (1 mm par défaut) pour une position précise ; on choisit le côté à détacher ; un anneau peut être converti en points modifiables, un morceau supprimé et le vide complété par vos propres points, et les anneaux se combinent avec des points ; l'anneau est tracé en ligne plate et, avec l'option « Coupe plane », la découpe est un vrai plan (le jeu est pris sur la face plane)
- Épaisseur, jeu d'assemblage (0 = sans jeu, pour le multicolore), lissage de la jonction et résolution voxel réglables ; découpes successives avec annuler / rétablir ; vue éclatée ; contrôle des pièces (fermées, sans chevauchement, volume) ; export 3MF à une couleur par pièce, à plat ou assemblées
- Le fichier d'origine n'est jamais modifié. Permissions `ui`, `api:read`, `api:write` (n'écrit que le nouveau fichier), aucun réseau

Plugin signé à code intégré : il ne s'installe que si sa signature est valide et que Stellio fait confiance à la clé (Stellio 1.2.0 ou plus). Les découpes lourdes passent en tâche de fond avec Stellio 1.2.2 ou plus.

Installation : Plugins › Catalogue › Découpe 3D › Installer, puis l'activer.
</details>
