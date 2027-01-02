# SVG to 3D

<p align="center"><img src="logo.png" width="96" alt=""></p>

<details open>
<summary><b>English</b></summary>

Turns an SVG drawing into a printable 3D part. Opens from the **Plugins** menu in the left bar.

**What it does:** Turns an SVG drawing (or a traced image) into a printable part: extrusion (logos, letters), plate + relief, stencil, inlay (outline extruded with the drawing set flush), silhouette lamp, keychain with ring, SVG colors kept. Exports STL / 3MF, or SVG / DXF for laser cutters.

- Lamp mode: silhouette lamp (black one-piece front face + hollow wall with foot and cable slot + white rear box or flat diffuser), multi-object 3MF; depth, wall, frame, foot, clearance and box adjustable; bridges adapt to each part's size (1 or 2 per part)
- Three part types: extrusion (logos, letters, shapes), plate + relief (plate shape: rectangle, square, round, oval, capsule, hexagon, octagon, diamond or outline; optional fixed plate size and hanging hole for keychains) stencil (drawing cut through the plate) and inlay (outline of the part extruded as a backing with the drawing inlaid at the same height: flat 2-color surface, optional inlay depth)
- The part keeps the size of the SVG: you only choose the thickness
- Mirror (stamp), strokes converted to shapes, white background ignored, simplification and minimum detail
- Live 2D preview with the final size
- Saves an STL or 3MF file (or a 2D SVG / DXF for laser cutters: red line = cut, black = engrave) in a folder of your library: you must pick the folder (list or Browse button), and a new folder can be created from the plugin
- Text and embedded images in the SVG are not converted (convert text to paths first); a gradient is replaced by its middle color
- "Keep the SVG colors" option (Extrusion, Plate + relief and Inlay): one part per color of the drawing in a multicolor 3MF (plus the plate, whose color you choose), using the exact SVG colors with no link to your filament stock; very close colors are merged (16 colors maximum). With an image (PNG, JPG…), it is first reduced to the number of colors you choose (background ignored)
- With Stellio 1.3.7 or later, SVG files can be picked from the SVG library (button « Choose from the SVG library » or « Open in SVG to 3D » on a library card)
- Image to SVG: drop a PNG, JPG, WebP, BMP or GIF image and Stellio traces it locally (automatic or manual threshold, invert, smoothing, speck removal, final width) with a live preview; no network
- Keychains and backing: a ring (adjustable outer diameter and hole) can be placed wherever you want, by clicking the preview or with the Top / Bottom / Left / Right buttons; it merges with the part and its hole goes all the way through. In extrusion mode a backing of the chosen thickness can be added under the drawing
- Backing per piece: with "Outline per piece", each piece of the drawing gets its own backing, matching its shape
- Ring on every piece: when the drawing has several pieces, a ring is added to each one at the same position; a ring placed too far away snaps against the nearest piece
- Engraving: in extrusion mode with a backing, the drawing can be engraved into the backing (adjustable depth) instead of raised
- "View in 3D": free view like Stellio's viewer (left click to rotate, right click to pan, wheel to zoom, double-click to reset) with view buttons (top, front, back, sides, bottom)
- Needs the `ui`, `api:read` and `api:write` permissions, no network

Install: Plugins › Catalogue › SVG to 3D › Install, then enable it.

License: GNU AGPL v3.

📖 [Full documentation](https://stellio-app.com/docs/en/Plugin-svg-print/)

</details>

<details>
<summary><b>Français</b></summary>

Transforme un dessin SVG en pièce 3D imprimable. S'ouvre depuis le menu **Plugins** de la barre de gauche.

**Ce que fait le plugin :** Transforme un dessin SVG (ou une image vectorisée) en pièce imprimable : extrusion (logos, lettres), plaque + relief, pochoir, incrusté (contour extrudé avec le dessin affleurant), lampe-silhouette, porte-clés avec anneau, couleurs du SVG conservées. Export STL / 3MF, ou SVG / DXF pour découpeuse laser.

- Mode Lampe : lampe à silhouette (face avant noire d'un seul tenant + paroi creuse avec pied et passage de câble + boîte arrière ou diffuseur plat blanc), 3MF multi-objets ; profondeur, paroi, cadre, pied, jeu et boîte réglables ; ponts adaptés à la taille de chaque pièce (1 ou 2 par pièce)
- Trois types de pièce : extrusion (logos, lettres, formes), plaque + relief (forme de plaque : rectangle, carré, rond, ovale, capsule, hexagone, octogone, losange ou contour ; dimensions de plaque imposées facultatives ; trou de suspension facultatif pour porte-clés) pochoir (dessin découpé dans la plaque) et incrusté (contour de la pièce extrudé en fond, dessin incrusté à la même hauteur : surface plane 2 couleurs, profondeur d'incrustation facultative)
- La pièce garde la taille du SVG : vous ne choisissez que l'épaisseur
- Miroir (tampon), traits convertis en formes, fond blanc ignoré, simplification et détail minimal
- Aperçu 2D en direct avec la taille finale
- Enregistre un fichier STL ou 3MF (ou un SVG / DXF 2D pour découpeuse laser : trait rouge = découpe, noir = gravure) dans un dossier de votre bibliothèque : le dossier est à choisir (liste ou bouton Parcourir), et un nouveau dossier peut être créé depuis le plugin
- Le texte et les images intégrées du SVG ne sont pas convertis (convertissez d'abord le texte en chemins) ; un dégradé est remplacé par sa couleur médiane
- Option « Garder les couleurs du SVG » (Extrusion, Plaque + relief et Incrusté) : une pièce par couleur du dessin dans un 3MF multicolore (plus la plaque, dont tu choisis la couleur), avec les couleurs exactes du SVG sans lien avec ton stock de filaments ; les couleurs très proches sont fusionnées (16 couleurs maximum). Avec une image (PNG, JPG…), elle est d'abord réduite au nombre de couleurs choisi (fond ignoré)
- Avec Stellio 1.3.7 ou plus, les SVG se choisissent dans la bibliothèque SVG (bouton « Choisir dans la bibliothèque SVG » ou « Ouvrir dans SVG to 3D » sur une carte de la bibliothèque)
- Image vers SVG : déposez une image PNG, JPG, WebP, BMP ou GIF, Stellio la vectorise localement (seuil automatique ou manuel, inversion, lissage, suppression des taches, largeur finale) avec aperçu en direct ; aucun réseau
- Porte-clés et fond : un anneau (diamètre extérieur et trou réglables) se place où l'on veut, au clic sur l'aperçu ou avec les boutons Haut / Bas / Gauche / Droite ; il se fond dans la pièce et son trou traverse tout. En extrusion, un fond d'épaisseur choisie peut être ajouté sous le dessin
- Fond par pièce : avec « Contour par pièce », chaque pièce du dessin reçoit son propre fond, à sa forme
- Anneau sur chaque pièce : quand le dessin compte plusieurs pièces, un anneau est ajouté à chacune, au même emplacement ; un anneau placé trop loin se recale contre la pièce la plus proche
- Gravure : en extrusion avec fond, le dessin peut être creusé dans le fond (profondeur réglable) au lieu d'être surélevé
- « Voir en 3D » : vue libre comme dans le visualiseur de Stellio (clic gauche pour tourner, clic droit pour déplacer, molette pour zoomer, double-clic pour recentrer) avec des boutons de vues (dessus, face, dos, côtés, dessous)
- Permissions `ui`, `api:read` et `api:write`, aucun accès réseau

Installation : Plugins › Catalogue › SVG to 3D › Installer, puis activez-le.

Licence : GNU AGPL v3.

📖 [Documentation complète](https://stellio-app.com/docs/fr/Plugin-svg-print/)

</details>

<details>
<summary><b>Deutsch</b></summary>

Verwandelt eine SVG-Zeichnung in ein druckbares 3D-Teil. Wird über das Menü **Plugins** in der linken Leiste geöffnet.

**Was das Plugin macht:** Verwandelt eine SVG-Zeichnung (oder ein vektorisiertes Bild) in ein druckbares Teil: Extrusion (Logos, Buchstaben), Platte + Relief, Schablone, Inlay (extrudierte Kontur mit bündig eingelegter Zeichnung), Silhouettenlampe, Schlüsselanhänger mit Ring, SVG-Farben bleiben erhalten. Export als STL / 3MF oder SVG / DXF für Laserschneider.

- Drei Teiletypen: Extrusion (Logos, Buchstaben, Formen), Platte + Relief (rechteckige, runde oder konturierte Platte, optionales Aufhängeloch für Schlüsselanhänger) und Schablone (Zeichnung durch die Platte geschnitten)
- Das Teil behält die Größe der SVG: Sie wählen nur die Dicke
- Spiegeln (Stempel), Linien in Flächen umwandeln, weißer Hintergrund ignoriert, Vereinfachung und Mindestdetail
- 2D-Live-Vorschau mit der endgültigen Größe
- Speichert eine STL- oder 3MF-Datei (oder ein 2D-SVG / DXF für Laserschneider: rote Linie = Schnitt, schwarz = Gravur) in einem Ordner Ihrer Bibliothek: Der Ordner muss gewählt werden (Liste oder Schaltfläche Durchsuchen), ein neuer Ordner kann im Plugin angelegt werden
- Text, Farbverläufe, Farben und eingebettete Bilder der SVG werden nicht umgewandelt (Text zuerst in Pfade umwandeln)
- Ab Stellio 1.3.7 können SVG-Dateien aus der SVG-Bibliothek gewählt werden (Schaltfläche „Aus der SVG-Bibliothek wählen“ oder „In SVG to 3D öffnen“ auf einer Karte der Bibliothek)
- Bild zu SVG: Ziehen Sie ein PNG-, JPG-, WebP-, BMP- oder GIF-Bild hinein, Stellio vektorisiert es lokal (automatische oder manuelle Schwelle, Invertieren, Glättung, Fleckenentfernung, Endbreite) mit Live-Vorschau; kein Netzwerk
- Schlüsselanhänger und Unterlage: Ein Ring (Außendurchmesser und Loch einstellbar) lässt sich beliebig platzieren, per Klick auf die Vorschau oder mit den Schaltflächen Oben / Unten / Links / Rechts; er verschmilzt mit dem Teil und sein Loch geht durch alles. Im Extrusionsmodus kann unter der Zeichnung eine Unterlage in gewählter Dicke ergänzt werden
- Unterlage pro Teil: Mit „Kontur pro Teil“ erhält jedes Teil der Zeichnung seine eigene, formgleiche Unterlage
- Öse an jedem Teil: Besteht die Zeichnung aus mehreren Teilen, bekommt jedes an derselben Stelle eine Öse; eine zu weit entfernt gesetzte Öse rastet am nächsten Teil ein
- Gravur: In der Extrusion mit Unterlage kann die Zeichnung in die Unterlage eingraviert (Tiefe einstellbar) statt erhöht werden
- „In 3D ansehen“: freie Ansicht wie im Stellio-Viewer (Linksklick drehen, Rechtsklick verschieben, Mausrad zoomen, Doppelklick zurücksetzen) mit Ansichtsschaltflächen (oben, vorn, hinten, seitlich, unten)
- Berechtigungen `ui`, `api:read` und `api:write`, kein Netzwerk

Installation: Plugins › Katalog › SVG to 3D › Installieren, dann aktivieren.

Lizenz: GNU AGPL v3.

📖 [Vollständige Dokumentation](https://stellio-app.com/docs/de/Plugin-svg-print/)

</details>

<details>
<summary><b>Español</b></summary>

Convierte un dibujo SVG en una pieza 3D imprimible. Se abre desde el menú **Plugins** de la barra izquierda.

**Qué hace:** Convierte un dibujo SVG (o una imagen vectorizada) en una pieza imprimible: extrusión (logotipos, letras), placa + relieve, plantilla, incrustado (contorno extruido con el dibujo a ras), lámpara silueta, llavero con anilla, colores del SVG conservados. Exporta STL / 3MF, o SVG / DXF para cortadoras láser.

- Tres tipos de pieza: extrusión (logotipos, letras, formas), placa + relieve (placa rectangular, redonda o de contorno, agujero de colgar opcional para llaveros) y plantilla (dibujo recortado en la placa)
- La pieza conserva el tamaño del SVG: solo elige el grosor
- Espejo (sello), trazos convertidos en formas, fondo blanco ignorado, simplificación y detalle mínimo
- Vista previa 2D en vivo con el tamaño final
- Guarda un archivo STL o 3MF (o un SVG / DXF 2D para cortadoras láser: línea roja = corte, negro = grabado) en una carpeta de su biblioteca: hay que elegir la carpeta (lista o botón Examinar) y se puede crear una carpeta nueva desde el plugin
- El texto, los degradados, los colores y las imágenes incrustadas del SVG no se convierten (convierta antes el texto en trazados)
- Con Stellio 1.3.7 o posterior, los SVG se eligen en la biblioteca SVG (botón « Elegir en la biblioteca SVG » o « Abrir en SVG to 3D » en una tarjeta de la biblioteca)
- Imagen a SVG: suelte una imagen PNG, JPG, WebP, BMP o GIF y Stellio la vectoriza localmente (umbral automático o manual, invertir, suavizado, eliminación de manchas, ancho final) con vista previa en directo; sin red
- Llaveros y base: una anilla (diámetro exterior y agujero ajustables) se coloca donde se quiera, con un clic en la vista previa o con los botones Arriba / Abajo / Izquierda / Derecha; se fusiona con la pieza y su agujero atraviesa todo. En extrusión se puede añadir bajo el dibujo una base del grosor elegido
- Fondo por pieza: con «Contorno por pieza», cada pieza del dibujo recibe su propio fondo, con su forma
- Anilla en cada pieza: cuando el dibujo tiene varias piezas, se añade una anilla a cada una en la misma posición; una anilla colocada demasiado lejos se ajusta a la pieza más cercana
- Grabado: en extrusión con fondo, el dibujo puede grabarse en el fondo (profundidad ajustable) en lugar de sobresalir
- «Ver en 3D»: vista libre como en el visor de Stellio (clic izquierdo para girar, clic derecho para desplazar, rueda para hacer zoom, doble clic para recentrar) con botones de vistas (arriba, frente, atrás, lados, abajo)
- Permisos `ui`, `api:read` y `api:write`, sin red

Instalación: Plugins › Catálogo › SVG to 3D › Instalar y actívelo.

Licencia: GNU AGPL v3.

📖 [Documentación completa](https://stellio-app.com/docs/es/Plugin-svg-print/)

</details>

<details>
<summary><b>Português</b></summary>

Transforma um desenho SVG numa peça 3D imprimível. Abre-se a partir do menu **Plugins** da barra esquerda.

**O que faz:** Transforma um desenho SVG (ou uma imagem vetorizada) numa peça imprimível: extrusão (logótipos, letras), placa + relevo, estêncil, incrustado (contorno extrudido com o desenho rente), candeeiro silhueta, porta-chaves com argola, cores do SVG mantidas. Exporta STL / 3MF, ou SVG / DXF para cortadoras a laser.

- Três tipos de peça: extrusão (logótipos, letras, formas), placa + relevo (placa retangular, redonda ou de contorno, furo de suspensão opcional para porta-chaves) e estêncil (desenho recortado na placa)
- A peça mantém o tamanho do SVG: só escolhe a espessura
- Espelho (carimbo), traços convertidos em formas, fundo branco ignorado, simplificação e detalhe mínimo
- Pré-visualização 2D em direto com o tamanho final
- Guarda um ficheiro STL ou 3MF (ou um SVG / DXF 2D para cortadoras a laser: linha vermelha = corte, preto = gravação) numa pasta da sua biblioteca: a pasta tem de ser escolhida (lista ou botão Procurar) e é possível criar uma pasta nova a partir do plugin
- O texto, os gradientes, as cores e as imagens incorporadas do SVG não são convertidos (converta primeiro o texto em caminhos)
- Com o Stellio 1.3.7 ou posterior, os SVG escolhem-se na biblioteca SVG (botão « Escolher na biblioteca SVG » ou « Abrir no SVG to 3D » num cartão da biblioteca)
- Imagem para SVG: largue uma imagem PNG, JPG, WebP, BMP ou GIF e o Stellio vetoriza-a localmente (limiar automático ou manual, inverter, suavização, remoção de manchas, largura final) com pré-visualização em direto; sem rede
- Porta-chaves e base: uma argola (diâmetro exterior e furo ajustáveis) coloca-se onde se quiser, com um clique na pré-visualização ou com os botões Cima / Baixo / Esquerda / Direita; funde-se com a peça e o seu furo atravessa tudo. Em extrusão, pode juntar-se sob o desenho uma base da espessura escolhida
- Base por peça: com «Contorno por peça», cada peça do desenho recebe a sua própria base, com a sua forma
- Argola em cada peça: quando o desenho tem várias peças, é adicionada uma argola a cada uma, na mesma posição; uma argola colocada demasiado longe ajusta-se à peça mais próxima
- Gravação: em extrusão com base, o desenho pode ser gravado na base (profundidade ajustável) em vez de ficar em relevo
- «Ver em 3D»: vista livre como no visualizador do Stellio (clique esquerdo para rodar, clique direito para deslocar, roda para zoom, duplo clique para recentrar) com botões de vistas (cima, frente, trás, lados, baixo)
- Permissões `ui`, `api:read` e `api:write`, sem rede

Instalação: Plugins › Catálogo › SVG to 3D › Instalar e ative-o.

Licença: GNU AGPL v3.

📖 [Documentação completa](https://stellio-app.com/docs/pt/Plugin-svg-print/)

</details>

<details>
<summary><b>Italiano</b></summary>

Trasforma un disegno SVG in un pezzo 3D stampabile. Si apre dal menu **Plugins** della barra a sinistra.

**Cosa fa:** Trasforma un disegno SVG (o un'immagine vettorializzata) in un pezzo stampabile: estrusione (loghi, lettere), piastra + rilievo, stencil, intarsio (contorno estruso con il disegno a filo), lampada sagoma, portachiavi con anello, colori dell'SVG mantenuti. Esporta STL / 3MF, o SVG / DXF per tagliatrici laser.

- Tre tipi di pezzo: estrusione (loghi, lettere, forme), piastra + rilievo (piastra rettangolare, rotonda o sagomata, foro di sospensione facoltativo per portachiavi) e stencil (disegno ritagliato nella piastra)
- Il pezzo mantiene la dimensione dell'SVG: si sceglie solo lo spessore
- Specchio (timbro), tratti convertiti in forme, sfondo bianco ignorato, semplificazione e dettaglio minimo
- Anteprima 2D in tempo reale con la dimensione finale
- Salva un file STL o 3MF (o un SVG / DXF 2D per taglierine laser: linea rossa = taglio, nero = incisione) in una cartella della libreria: la cartella va scelta (elenco o pulsante Sfoglia) e dal plugin si può creare una nuova cartella
- Testo, sfumature, colori e immagini incorporate dell'SVG non vengono convertiti (convertite prima il testo in tracciati)
- Con Stellio 1.3.7 o successivo, gli SVG si scelgono nella libreria SVG (pulsante « Scegli dalla libreria SVG » o « Apri in SVG to 3D » su una scheda della libreria)
- Immagine in SVG: trascina un'immagine PNG, JPG, WebP, BMP o GIF e Stellio la vettorizza localmente (soglia automatica o manuale, inversione, smussatura, rimozione delle macchie, larghezza finale) con anteprima dal vivo; nessuna rete
- Portachiavi e fondo: un anello (diametro esterno e foro regolabili) si posiziona dove si vuole, con un clic sull'anteprima o con i pulsanti Alto / Basso / Sinistra / Destra; si fonde con il pezzo e il suo foro attraversa tutto. In estrusione si può aggiungere sotto il disegno un fondo dello spessore scelto
- Base per pezzo: con «Contorno per pezzo», ogni pezzo del disegno riceve la propria base, della sua forma
- Anello su ogni pezzo: quando il disegno ha più pezzi, viene aggiunto un anello a ciascuno nella stessa posizione; un anello posto troppo lontano si aggancia al pezzo più vicino
- Incisione: in estrusione con base, il disegno può essere inciso nella base (profondità regolabile) invece di essere in rilievo
- «Vedi in 3D»: vista libera come nel visualizzatore di Stellio (clic sinistro per ruotare, clic destro per spostare, rotella per lo zoom, doppio clic per ricentrare) con pulsanti di vista (alto, fronte, retro, lati, basso)
- Permessi `ui`, `api:read` e `api:write`, nessuna rete

Installazione: Plugins › Catalogo › SVG to 3D › Installa, poi attivatelo.

Licenza: GNU AGPL v3.

📖 [Documentazione completa](https://stellio-app.com/docs/it/Plugin-svg-print/)

</details>

<details>
<summary><b>中文</b></summary>

将 SVG 图形转换为可打印的 3D 零件。从左侧栏的 **Plugins** 菜单打开。

**功能：** 把 SVG 图形（或矢量化图片）变成可打印零件：拉伸（标志、字母）、底板+浮雕、镂空模板、嵌入（拉伸轮廓，图案与其齐平嵌入）、剪影灯、带挂环的钥匙扣，并保留 SVG 颜色。可导出 STL / 3MF，或用于激光切割机的 SVG / DXF。

- 三种零件类型：拉伸（标志、字母、形状）、底板 + 浮雕（矩形、圆形或轮廓底板，可选挂孔，适合钥匙扣）和镂空模板（图形从底板中切穿）
- 零件保持 SVG 的尺寸：只需选择厚度
- 镜像（印章）、描边转为形状、忽略白色背景、简化和最小细节
- 带最终尺寸的 2D 实时预览
- 将 STL 或 3MF 文件（或用于激光切割机的 2D SVG / DXF：红线 = 切割，黑色 = 雕刻）保存到资料库中的文件夹：必须选择文件夹（列表或“浏览”按钮），也可在插件内新建文件夹
- SVG 中的文字、渐变、颜色和嵌入图片不会被转换（请先将文字转为路径）
- Stellio 1.3.7 及更高版本可从 SVG 库中选择 SVG 文件（“从 SVG 库选择”按钮，或库中卡片上的“在 SVG to 3D 中打开”）
- 图片转 SVG：拖入 PNG、JPG、WebP、BMP 或 GIF 图片，Stellio 会在本地将其矢量化（自动或手动阈值、反相、平滑、去除杂点、最终宽度），并提供实时预览；无需网络
- 钥匙扣与底板：可将挂环（外径和孔径可调）放在任意位置，点击预览或使用 上 / 下 / 左 / 右 按钮；挂环与零件融合，孔贯穿全部。在拉伸模式下，可在图案下方添加所选厚度的底板
- 按零件底座：选择“按零件轮廓”后，图形的每个零件都会得到与其形状相同的独立底座
- 每个零件一个挂环：图形有多个零件时，会在每个零件的相同位置添加挂环；放得太远的挂环会自动吸附到最近的零件
- 雕刻：在带底座的拉伸模式下，图形可以刻入底座（深度可调），而不是凸起
- “3D 查看”：与 Stellio 查看器相同的自由视角（左键旋转、右键平移、滚轮缩放、双击复位），并带有视图按钮（顶、前、后、侧、底）
- 需要 `ui`、`api:read` 和 `api:write` 权限，无网络访问

安装：Plugins › 目录 › SVG to 3D › 安装，然后启用。

许可证：GNU AGPL v3。

📖 [完整文档](https://stellio-app.com/docs/zh/Plugin-svg-print/)

</details>

<details>
<summary><b>日本語</b></summary>

SVG の図を印刷可能な 3D パーツに変換します。左バーの **Plugins** メニューから開きます。

**できること：** SVG 図形（またはトレースした画像）を印刷可能なパーツに変換：押し出し（ロゴ・文字）、プレート＋レリーフ、ステンシル、インレイ（輪郭を押し出し、図柄を面一に埋め込み）、シルエットランプ、リング付きキーホルダー、SVG の色を保持。STL / 3MF、またはレーザーカッター用の SVG / DXF を出力します。

- パーツは 3 種類：押し出し（ロゴ・文字・図形）、プレート + レリーフ（長方形・円形・輪郭のプレート、キーホルダー用の吊り下げ穴は任意）、ステンシル（図をプレートに切り抜き）
- パーツは SVG のサイズを保ちます。選ぶのは厚みだけです
- ミラー（スタンプ）、線を図形に変換、白い背景を無視、簡略化、最小ディテール
- 最終サイズ付きの 2D リアルタイムプレビュー
- ライブラリ内のフォルダに STL または 3MF ファイル（またはレーザーカッター用の 2D SVG / DXF：赤線 = 切断、黒 = 彫刻）を保存：フォルダの選択が必須（一覧または「参照」ボタン）。プラグイン内で新しいフォルダも作成できます
- SVG 内のテキスト・グラデーション・色・埋め込み画像は変換されません（先にテキストをパスに変換してください）
- Stellio 1.3.7 以降では、SVG ライブラリから SVG ファイルを選択できます（「SVG ライブラリから選択」ボタン、またはライブラリのカードの「SVG to 3D で開く」）
- 画像から SVG へ：PNG、JPG、WebP、BMP、GIF の画像をドロップすると、Stellio がローカルでベクター化します（自動／手動のしきい値、反転、スムージング、ノイズ除去、最終幅）。ライブプレビュー付き、ネットワーク不要
- キーホルダーと土台：リング（外径と穴径を調整可能）を好きな位置に配置できます（プレビューをクリック、または 上／下／左／右 ボタン）。パーツと一体化し、穴は全体を貫通します。押し出しモードでは、図柄の下に選んだ厚さの土台を追加できます
- パーツごとの土台：「パーツごとの輪郭」を選ぶと、図の各パーツがそれぞれの形に合った専用の土台を持ちます
- 各パーツにリング：図に複数のパーツがある場合、各パーツの同じ位置にリングが追加されます。遠すぎる位置に置いたリングは最も近いパーツに吸着します
- 彫刻：土台付きの押し出しでは、図を盛り上げる代わりに土台へ彫り込めます（深さ調整可能）
- 「3D で見る」：Stellio のビューアと同じ自由な視点（左クリックで回転、右クリックで移動、ホイールでズーム、ダブルクリックでリセット）と視点ボタン（上、前、後、側面、下）
- 必要な権限は `ui`・`api:read`・`api:write`、ネットワークなし

インストール：Plugins › カタログ › SVG to 3D › インストール後、有効化します。

ライセンス：GNU AGPL v3。

📖 [完全なドキュメント](https://stellio-app.com/docs/ja/Plugin-svg-print/)

</details>
