# Split by color

<p align="center"><img src="logo.png" width="96" alt=""></p>

<details open>
<summary><b>English</b></summary>

3D print tool for Stellio. Opens from the **Plugins** menu in the left bar.

Splits a multicolor 3MF (Bambu Studio / OrcaSlicer) into a new 3MF with **one plate per color**.

- Pick the 3MF from your Stellio library, choose where to save the result and its name
- Navigation cube: click a face, edge or corner to snap the view, drag it to rotate, ⌂ to reset
- Color grouping with an adjustable tolerance; bed size taken into account
- Preview (analysis) before writing anything; the original file is never modified
- **By region tab** (replaces the former *Split by region* plugin): works on any 3MF or STL, even single-color. Interactive 3D preview; regions are found automatically, by separate piece, or from seeds you click on the model; pick a filament from your stock for each part. Output: a **painted 3MF** (one piece, a color per region) or **plates** (each region becomes a solid piece with a clean flat cut, interlocking connectors and its own plate). Adjustable crease sensitivity
- **By edges** region mode (eyes, mouth, head… separated at sharp edges, with a target number of parts) and, for plates, a **boolean extrusion** cut: each region outline is extruded inward by an adjustable depth (smooth cut following the outline, adjustable clearance) with an optional **central cylinder** (diameter, height, owned by the detached piece or the main body, hollowed on the other side with the clearance). The outline keeps up to 600 points with only light smoothing (corners preserved) and a warning is shown when two extrusions overlap. The same cut type (boolean extrusion, central cylinder) is also available in the **By color** tab
- Needs the `ui`, `api:read` and `api:write` permissions (writes only the new 3MF), no network
- Region mode **Painted colors** (3MF only): one region per painted color of the model, shown in its real colors and reassignable to your filament stock; recommended output: painted 3MF
- Face limit adapted to the machine (free RAM and core count: about 1,000,000 faces on a Raspberry Pi, up to 2,000,000 on a powerful PC; `STELLIO_PLUGIN_MAX_FACES` to force it): above it the model is simplified with a notice; step-by-step progress bar while loading and computing

Signed plugin with built-in code: it installs only if its signature is valid and Stellio trusts the key (Stellio 1.2.0 or later).

Install: Plugins › Catalogue › Split by color › Install, then enable it.

License: GNU AGPL v3.

</details>

<details>
<summary><b>Français</b></summary>

Outil d'impression 3D pour Stellio. S'ouvre depuis le menu **Plugins** de la barre de gauche.

Découpe un 3MF multicolore (Bambu Studio / OrcaSlicer) en un nouveau 3MF avec **un plateau par couleur**.

- Choisissez le 3MF dans votre bibliothèque Stellio, le dossier d'enregistrement et le nom du résultat
- Cube de navigation : cliquez une face, une arête ou un coin pour changer de vue, glissez-le pour pivoter, ⌂ pour revenir à la vue initiale
- Regroupement des couleurs avec tolérance réglable ; taille du plateau prise en compte
- Chaque morceau est réparé (trous refermés), posé sur le plateau et rangé près du centre ; chaque objet reçoit le filament de sa couleur
- Option **connecteurs d'emboîtement** : un tenon sur la plus petite pièce, le trou correspondant (avec jeu réglable) dans celle qui la reçoit
- Analyse (aperçu) avant toute écriture ; le fichier d'origine n'est jamais modifié
- **Onglet « Par régions »** (remplace l'ancien plugin *Split by region*) : fonctionne avec tout 3MF ou STL, même d'une seule couleur. Aperçu 3D interactif ; régions trouvées automatiquement, par pièce séparée ou à partir de graines posées d'un clic sur le modèle ; un filament de votre stock par partie. Sortie : **3MF peint** (une pièce, une couleur par région) ou **plateaux** (chaque région devient une pièce pleine à coupe plane nette, avec connecteurs d'emboîtement, sur son propre plateau). Sensibilité aux creux réglable
- Mode de régions **par arêtes** (yeux, bouche, tête… séparés aux arêtes vives, avec un nombre de parties visé) et, pour les plateaux, coupe par **extrusion booléenne** : le contour de chaque région est extrudé vers l'intérieur d'une profondeur réglable (coupe lisse qui suit le contour, jeu réglable) avec un **cylindre central** optionnel (diamètre, hauteur, porté par la pièce détachée ou par le corps, creusé de l'autre côté avec le jeu). Le contour garde jusqu'à 600 points avec un lissage léger (coins conservés) et un avertissement s'affiche quand deux extrusions se chevauchent. Le même type de coupe (extrusion booléenne, cylindre central) est aussi disponible dans l'onglet **Par couleurs**
- Permissions `ui`, `api:read` et `api:write` (n'écrit que le nouveau 3MF), aucun accès réseau
- Mode de régions **Couleurs peintes** (3MF uniquement) : une région par couleur peinte du modèle, affichée avec ses vraies couleurs et réassignable à ton stock de filament ; sortie conseillée : 3MF peint
- Plafond de faces adapté à la machine (RAM libre et nombre de cœurs : environ 1 000 000 de faces sur un Raspberry Pi, jusqu'à 2 000 000 sur un PC puissant ; `STELLIO_PLUGIN_MAX_FACES` pour l'imposer) : au-delà, le modèle est simplifié avec un avis ; barre de progression par étapes pendant le chargement et le calcul

Plugin signé à code intégré : il ne s'installe que si sa signature est valide et que Stellio fait confiance à la clé (Stellio 1.2.0 ou plus).

Installation : Plugins › Catalogue › Split by color › Installer, puis activez-le.

Licence : GNU AGPL v3.

</details>

<details>
<summary><b>Deutsch</b></summary>

3D-Druck-Werkzeug für Stellio. Wird über das Menü **Plugins** in der linken Leiste geöffnet.

Zerlegt eine mehrfarbige 3MF (Bambu Studio / OrcaSlicer) in eine neue 3MF mit **einer Platte pro Farbe**.

- 3MF aus Ihrer Stellio-Bibliothek wählen, Zielordner und Namen des Ergebnisses festlegen
- Navigationswürfel: Fläche, Kante oder Ecke anklicken für die Ansicht, ziehen zum Drehen, ⌂ setzt zurück
- Farbgruppierung mit einstellbarer Toleranz; Druckbettgröße wird berücksichtigt
- Analyse (Vorschau) vor jedem Schreiben; die Originaldatei wird nie verändert
- Benötigt die Berechtigungen `ui`, `api:read` und `api:write` (schreibt nur die neue 3MF), kein Netzwerk

Signiertes Plugin mit eingebautem Code: Es wird nur installiert, wenn die Signatur gültig ist und Stellio dem Schlüssel vertraut (Stellio 1.2.0 oder neuer).

Installation: Plugins › Katalog › Split by color › Installieren, dann aktivieren.

Lizenz: GNU AGPL v3.

</details>

<details>
<summary><b>Español</b></summary>

Herramienta de impresión 3D para Stellio. Se abre desde el menú **Plugins** de la barra izquierda.

Divide un 3MF multicolor (Bambu Studio / OrcaSlicer) en un nuevo 3MF con **una bandeja por color**.

- Elija el 3MF de su biblioteca de Stellio, la carpeta de destino y el nombre del resultado
- Cubo de navegación: haga clic en una cara, arista o esquina para cambiar la vista, arrástrelo para girar, ⌂ para restablecer
- Agrupación de colores con tolerancia ajustable; se tiene en cuenta el tamaño de la cama
- Análisis (vista previa) antes de escribir nada; el archivo original nunca se modifica
- Permisos `ui`, `api:read` y `api:write` (solo escribe el nuevo 3MF), sin red

Plugin firmado con código integrado: solo se instala si su firma es válida y Stellio confía en la clave (Stellio 1.2.0 o posterior).

Instalación: Plugins › Catálogo › Split by color › Instalar, luego actívelo.

Licencia: GNU AGPL v3.

</details>

<details>
<summary><b>Português</b></summary>

Ferramenta de impressão 3D para o Stellio. Abre-se a partir do menu **Plugins** da barra esquerda.

Divide um 3MF multicolor (Bambu Studio / OrcaSlicer) num novo 3MF com **uma mesa por cor**.

- Escolha o 3MF na sua biblioteca do Stellio, a pasta de destino e o nome do resultado
- Cubo de navegação: clique numa face, aresta ou canto para mudar a vista, arraste para rodar, ⌂ para repor
- Agrupamento de cores com tolerância ajustável; tamanho da mesa considerado
- Análise (pré-visualização) antes de escrever; o ficheiro original nunca é alterado
- Permissões `ui`, `api:read` e `api:write` (só escreve o novo 3MF), sem rede

Plugin assinado com código integrado: só se instala se a assinatura for válida e o Stellio confiar na chave (Stellio 1.2.0 ou superior).

Instalação: Plugins › Catálogo › Split by color › Instalar e depois ative-o.

Licença: GNU AGPL v3.

</details>

<details>
<summary><b>Italiano</b></summary>

Strumento di stampa 3D per Stellio. Si apre dal menu **Plugins** della barra sinistra.

Divide un 3MF multicolore (Bambu Studio / OrcaSlicer) in un nuovo 3MF con **un piatto per colore**.

- Scegli il 3MF dalla libreria di Stellio, la cartella di destinazione e il nome del risultato
- Cubo di navigazione: clicca una faccia, uno spigolo o un angolo per cambiare vista, trascinalo per ruotare, ⌂ per ripristinare
- Raggruppamento dei colori con tolleranza regolabile; dimensione del piatto considerata
- Analisi (anteprima) prima di scrivere qualsiasi cosa; il file originale non viene mai modificato
- Permessi `ui`, `api:read` e `api:write` (scrive solo il nuovo 3MF), nessuna rete

Plugin firmato con codice integrato: si installa solo se la firma è valida e Stellio si fida della chiave (Stellio 1.2.0 o successivo).

Installazione: Plugins › Catalogo › Split by color › Installa, poi attivalo.

Licenza: GNU AGPL v3.

</details>

<details>
<summary><b>中文</b></summary>

Stellio 的 3D 打印工具。从左侧栏的 **Plugins** 菜单打开。

将多色 3MF（Bambu Studio / OrcaSlicer）拆分为新的 3MF，**每种颜色一个盘**。

- 从 Stellio 库中选择 3MF，并选择保存位置和结果名称
- 导航立方体：点击面、边或角切换视角，拖动旋转，⌂ 重置
- 按颜色分组，容差可调；考虑热床尺寸
- 写入前先分析（预览）；绝不修改原文件
- 需要 `ui`、`api:read` 和 `api:write` 权限（仅写入新的 3MF），无网络访问

带内置代码的签名插件：仅当签名有效且 Stellio 信任该密钥时才会安装（Stellio 1.2.0 或更高版本）。

安装：Plugins › 目录 › Split by color › 安装，然后启用。

许可证：GNU AGPL v3。

</details>

<details>
<summary><b>日本語</b></summary>

Stellio 用の 3D プリントツールです。左バーの **Plugins** メニューから開きます。

マルチカラー 3MF（Bambu Studio / OrcaSlicer）を、**色ごとに 1 プレート**の新しい 3MF に分割します。

- Stellio のライブラリから 3MF を選び、保存先と結果の名前を指定
- ナビゲーションキューブ：面・辺・角をクリックして視点を切り替え、ドラッグで回転、⌂ でリセット
- 色のグループ化（許容値を調整可能）、ベッドサイズを考慮
- 書き込み前に解析（プレビュー）。元のファイルは変更されません
- `ui`、`api:read`、`api:write` の権限が必要（新しい 3MF のみ書き込み）、ネットワーク不使用

コード内蔵の署名付きプラグイン：署名が有効で Stellio がその鍵を信頼している場合のみインストールされます（Stellio 1.2.0 以降）。

インストール：Plugins › カタログ › Split by color › インストール、その後有効化。

ライセンス：GNU AGPL v3。

</details>
