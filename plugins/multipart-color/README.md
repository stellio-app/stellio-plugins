# Multi-parts to Multicolor

Stellio plugin: assembles a multi-part model into one multicolor file, ready to print in a single go.

- Input: 3MF with several objects / parts (colors from 3MF materials or from Bambu Studio / OrcaSlicer / PrusaSlicer extruder settings), or STL / OBJ made of several pieces (unconnected shells are split automatically)
- Colors are read from the file only; no filament from the stock is used
- Colors are grouped into filaments (merge tolerance and maximum filament count are adjustable); each part can be moved to another filament, excluded or renamed
- 3D preview with the assigned colors
- Output: Bambu Studio / OrcaSlicer 3MF (one object, one colored part per piece, filament list in the project) or standard 3MF (color per triangle)
- Part positions of the source model are kept; the model is centered on the bed and laid on the plate

Limits: not tested in a slicer or on a printer; a part layout that overlaps is kept as is.

---

# Multi-parts vers Multicolore

Plugin Stellio : assemble un modèle multi-pièces en un seul fichier multicolore, prêt à imprimer en une fois.

- Entrée : 3MF avec plusieurs objets / parties (couleurs des matériaux 3MF ou des extrudeurs Bambu Studio / OrcaSlicer / PrusaSlicer), ou STL / OBJ en plusieurs morceaux (les morceaux non reliés sont séparés automatiquement)
- Les couleurs viennent uniquement du fichier ; aucun filament du stock n'est utilisé
- Les couleurs sont regroupées en filaments (tolérance de fusion et nombre maximum réglables) ; chaque pièce peut changer de filament, être exclue ou renommée
- Aperçu 3D avec les couleurs attribuées
- Sortie : 3MF Bambu Studio / OrcaSlicer (un objet, une partie colorée par pièce, liste des filaments dans le projet) ou 3MF standard (couleur par triangle)
- Les positions des pièces du modèle d'origine sont conservées ; le modèle est centré sur le plateau et posé à plat

Limites : non testé dans un slicer ni sur imprimante ; une disposition où les pièces se chevauchent est conservée telle quelle.
