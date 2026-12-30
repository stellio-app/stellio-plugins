# Color layers

<p align="center"><img src="logo.png" width="96" alt=""></p>

<details open>
<summary><b>English</b></summary>

Vectorizes an image (PNG, JPG, WebP, BMP, GIF) by splitting its colors into layers, HueForge style. Opens from the **Plugins** menu in the left bar.

- Colors are reduced to 2–16 with a deterministic clustering, then each color is traced as vector outlines
- **Stacked** mode: each layer covers the areas of its color and of all the following ones (no gap between colors): print from bottom to top and change filament at each layer. **Flat** mode: each color only occupies its own area
- Layer order from darkest to lightest (or the opposite), layer height, optional base, background color ignored, smoothing, speck removal, path simplification
- Live preview with the detected palette and the final size
- Saves an SVG (one layer per color, editable in Inkscape), a 3MF (one colored object per layer) or an STL in a folder of your library
- Light box mode: multi-plate 3MF for Bambu Studio / OrcaSlicer, one part per plate
- Colors in the 3MF follow the 3MF materials specification; how a slicer assigns filaments from it depends on the slicer
- Needs the `ui`, `api:read` and `api:write` permissions, no network

License: GNU AGPL v3.

</details>

<details>
<summary><b>Français</b></summary>

Vectorise une image (PNG, JPG, WebP, BMP, GIF) en séparant ses couleurs par couche, façon HueForge. S'ouvre depuis le menu **Plugins** de la barre de gauche.

- Les couleurs sont réduites à 2–16 par un regroupement déterministe, puis chaque couleur est tracée en contours vectoriels
- Mode **Empilées** : chaque couche recouvre les zones de sa couleur et de toutes les suivantes (aucun trou entre les couleurs) : on imprime de bas en haut en changeant de filament à chaque couche. Mode **À plat** : chaque couleur n'occupe que sa zone
- Ordre des couches du plus foncé au plus clair (ou l'inverse), hauteur de couche, socle facultatif, fond ignoré, lissage, suppression des taches, simplification des tracés
- Aperçu en direct avec la palette détectée et la taille finale
- Enregistre un SVG (un calque par couleur, modifiable dans Inkscape), un 3MF (un objet coloré par couche) ou un STL dans un dossier de ta bibliothèque
- Mode boîte lumineuse : 3MF multi-plateaux pour Bambu Studio / OrcaSlicer, une pièce par plateau
- Les couleurs du 3MF suivent la spécification des matériaux 3MF ; l'attribution des filaments dépend du slicer
- Demande les permissions `ui`, `api:read` et `api:write`, aucun accès réseau

Licence : GNU AGPL v3.

</details>

<details>
<summary><b>Deutsch · Español · Português · Italiano · 中文 · 日本語</b></summary>

- **Deutsch**: Vektorisiert ein Bild und trennt seine Farben in Ebenen (HueForge-Stil); Export als SVG, 3MF oder STL.
- **Español**: Vectoriza una imagen separando sus colores por capas (estilo HueForge); exporta SVG, 3MF o STL.
- **Português**: Vetoriza uma imagem separando as cores por camada (estilo HueForge); exporta SVG, 3MF ou STL.
- **Italiano**: Vettorializza un'immagine separando i colori per livello (stile HueForge); esporta SVG, 3MF o STL.
- **中文**：将图片矢量化并按颜色分层（HueForge 风格），可导出 SVG、3MF 或 STL。
- **日本語**：画像をベクター化して色ごとにレイヤー分け（HueForge 風）、SVG・3MF・STL で書き出し。

</details>

## Mode Relief HueForge

Troisième mode : un seul relief dont la hauteur varie par pixel. Les filaments sont superposés du plus foncé au plus clair et les teintes intermédiaires naissent de la translucidité (TD, en mm) de chaque filament. Le plugin :

- détecte une palette fidèle (les couleurs rares mais marquantes, comme un rouge sur fond noir, sont conservées) ;
- calcule automatiquement les hauteurs de changement de filament et la hauteur de chaque pixel pour approcher au mieux l'image ;
- affiche une simulation du rendu et la liste des changements de filament ;
- exporte un 3MF « HueForge (Bambu / Orca) » avec les changements de filament inscrits (profil de base : Bambu Lab A1, couches de 0,08 mm, 100 % de remplissage ; adapter l'imprimante dans le slicer).

Chaque filament peut être remplacé par une bobine du stock et son TD peut être ajusté. Le modèle de translucidité est une approximation : comparer avec un test d'impression.

## Mode Boîte lumineuse

Quatrième mode : N feuilles fines empilées devant une source de lumière (bande LED). La feuille j est pleine là où l'image est plus sombre que le niveau j, entourée d'un cadre plein ; les îlots flottants sont reliés au cadre par des ponts droits. Des entretoises espacent les feuilles et un boîtier LED (plancher, parois, passage de câble) est généré. Réglages : nombre de feuilles (2 à 9), épaisseur, écart, cadre, ponts, boîtier. L'aperçu est une simulation éclairée.

Limites : non testé en impression ; le principe de seuils (feuille j = tons ≤ j) est une interprétation, à valider avec un test ; les ponts sont des barres droites.

Aperçu 3D : le bouton « Aperçu 3D » (mode Boîte lumineuse) affiche la lampe assemblée en couleurs, avec un curseur pour écarter les pièces. Les feuilles prennent les couleurs de la palette (désactivable).
