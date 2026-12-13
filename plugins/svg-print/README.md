# SVG to 3D (SVG vers 3D)

Plugin Stellio : transforme un dessin SVG en pièce imprimable.

- **Extrusion** : le dessin est épaissi (logos, lettres, formes).
- **Plaque + relief** : plaque rectangulaire, ronde ou en contour, avec le dessin en relief ; trou de suspension optionnel (porte-clés).
- **Pochoir** : plaque avec le dessin découpé.
- Mise à l'échelle en mm, miroir (tampon), simplification, détail minimal, traits convertis en formes.
- Sortie STL ou 3MF dans une source de la bibliothèque.

Limites : le texte du SVG n'est pas converti (le convertir en chemins), les dégradés/couleurs ne sont pas conservés (pièce monochrome), les images intégrées sont ignorées.

Plugin à code hôte : il doit être signé pour être installé depuis le catalogue (permissions « ui », « api:read », « api:write », aucun réseau).
