# Color layers

<p align="center"><img src="logo.png" width="96" alt=""></p>

<details open>
<summary><b>English</b></summary>

Vectorizes an image (PNG, JPG, WebP, BMP, GIF) by splitting its colors into layers, HueForge style. Opens from the **Plugins** menu in the left bar.

**What it does:** Turns an image into printable color layers: SVG layers or colored 3MF objects (one per color), HueForge-style relief (filament change at each height) or light box / lightbox (thin sheets stacked in front of a light source, multi-plate 3MF for Bambu Studio / OrcaSlicer).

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

**Ce que fait le plugin :** Transforme une image en couches de couleurs à imprimer : calques SVG ou objets 3MF colorés (un par couleur), relief façon HueForge (changement de filament à chaque hauteur) ou boîte lumineuse / lightbox (feuilles fines empilées devant une source de lumière, 3MF multi-plateaux Bambu Studio / OrcaSlicer).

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

- **Deutsch**: Verwandelt ein Bild in druckbare Farbebenen: SVG-Ebenen oder farbige 3MF-Objekte (eines pro Farbe), Relief im HueForge-Stil (Filamentwechsel je Höhe) oder Leuchtkasten / Lightbox (dünne Platten vor einer Lichtquelle, 3MF mit mehreren Platten für Bambu Studio / OrcaSlicer).
- **Español**: Convierte una imagen en capas de color imprimibles: capas SVG u objetos 3MF de color (uno por color), relieve al estilo HueForge (cambio de filamento a cada altura) o caja de luz / lightbox (láminas finas apiladas delante de una fuente de luz, 3MF multiplaca para Bambu Studio / OrcaSlicer).
- **Português**: Transforma uma imagem em camadas de cor imprimíveis: camadas SVG ou objetos 3MF coloridos (um por cor), relevo ao estilo HueForge (troca de filamento a cada altura) ou caixa de luz / lightbox (folhas finas empilhadas diante de uma fonte de luz, 3MF multiplaca para Bambu Studio / OrcaSlicer).
- **Italiano**: Trasforma un'immagine in livelli di colore stampabili: livelli SVG od oggetti 3MF colorati (uno per colore), rilievo in stile HueForge (cambio di filamento a ogni altezza) o scatola luminosa / lightbox (fogli sottili impilati davanti a una fonte di luce, 3MF multipiatto per Bambu Studio / OrcaSlicer).
- **中文**：把图片变成可打印的颜色分层：SVG 图层或带颜色的 3MF 对象（每色一个）、HueForge 风格浮雕（每个高度换一次耗材），或灯箱 / lightbox（薄片叠放在光源前，适用于 Bambu Studio / OrcaSlicer 的多盘 3MF）。
- **日本語**：画像を印刷用の色レイヤーに変換：SVG レイヤーまたは色付き 3MF オブジェクト（色ごとに 1 つ）、HueForge 風レリーフ（高さごとにフィラメント交換）、またはライトボックス（光源の前に薄いシートを重ねる、Bambu Studio / OrcaSlicer 用のマルチプレート 3MF）。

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
