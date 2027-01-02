# Fill & color

<p align="center"><img src="logo.png" width="96" alt=""></p>

<details open>
<summary><b>English</b></summary>

Takes a model with through-recesses (frame, stencil, badge, token…) and makes the part that fills them, in another color. The result is a single object with two parts, "Cadre" (frame) and "Remplissage" (fill), that can be copied in the slicer. Opens from the **Plugins** menu in the left bar.

**What it does:** Fills the recesses of a 3MF/STL model (frame, stencil, badge, recessed text or logo) with a second part of the same shape, to print a two-color inlay, and saves a two-color 3MF.

- Pick a 3MF or STL model by drag and drop or from the library; if the file holds several different parts, a list lets you choose the one to process
- Recesses are detected on a cut through the model (adjustable cut height); the 2D preview shows the frame and the fill, and a checkbox per recess lets you leave some empty
- Two colors: frame and fill, picked from the spools of your filament stock or with a free color picker; a button swaps them
- Frame height (the outline is stretched to the height you want), fill start from the bottom and fill thickness: the fill can stick out above the frame
- Keychain ring: outside (added ring, attached to the frame, through hole) or a hole drilled inside the object (goes through the frame and the fill); placed by clicking the preview, with the buttons or by coordinates
- Advanced settings: cut height, gap around the fill, minimum recess area
- "View in 3D": free view with the mouse, with both colors
- Saves a 3MF in a folder of your library (pick it in the list or with Browse; a folder can be created from the plugin). The original file is never modified
- The 3MF holds a single object with two parts: the frame uses filament 1 and the fill filament 2; copying the object in the slicer therefore copies both

**Limits**

- Only one unique part is processed per run: copies in the file are not arranged, duplicate the part in the slicer
- Only through-recesses at the chosen cut height are detected
- Colors are mapped to extruders 1 and 2 (Bambu-style 3MF): check them in your slicer
- The hole drilled in the object needs the manifold3d library, shipped with Stellio; if drilling fails, an error is shown

- `ui`, `api:read` and `api:write` permissions, no network.

Install: Plugins › Catalogue › Fill & color › Install, then enable it.

License: GNU AGPL v3.

📖 [Full documentation](https://stellio-app.com/docs/en/Plugin-fill-inlay/)

</details>

<details>
<summary><b>Français</b></summary>

Prend un modèle qui a des creux traversants (cadre, pochoir, badge, jeton…) et fabrique la pièce qui les remplit, dans une autre couleur. Le résultat est un seul objet à deux parties, « Cadre » et « Remplissage », que l'on peut copier dans le trancheur. S'ouvre depuis le menu **Plugins** de la barre de gauche.

**Ce que fait le plugin :** Remplit les creux d'un modèle 3MF/STL (cadre, pochoir, badge, texte ou logo en creux) avec une seconde pièce de la même forme, pour imprimer une incrustation de deux couleurs, et enregistre un 3MF à deux couleurs.

- Choisissez un modèle 3MF ou STL par glisser-déposer ou dans la bibliothèque ; si le fichier contient plusieurs pièces différentes, une liste permet de choisir celle à traiter
- Les creux sont détectés sur une coupe du modèle (hauteur de coupe réglable) ; l'aperçu 2D montre le cadre et le remplissage, et une case à cocher par creux permet d'en laisser certains vides
- Deux couleurs : cadre et remplissage, choisies parmi les bobines de votre stock de filament ou avec un sélecteur libre ; un bouton les inverse
- Hauteur du cadre (le contour est étiré à la hauteur voulue), début du remplissage depuis le bas et épaisseur du remplissage : le remplissage peut dépasser au-dessus du cadre
- Anneau de porte-clés : à l'extérieur (anneau ajouté, collé au cadre, trou débouchant) ou trou percé dans l'objet (traverse le cadre et le remplissage) ; placé au clic sur l'aperçu, avec les boutons ou par coordonnées
- Réglages avancés : hauteur de la coupe, jeu autour du remplissage, surface minimale des creux
- « Voir en 3D » : vue libre au clic, avec les deux couleurs
- Enregistre un 3MF dans un dossier de votre bibliothèque (à choisir dans la liste ou avec Parcourir ; un dossier peut être créé depuis le plugin). Le fichier d'origine n'est jamais modifié
- Le 3MF contient un seul objet à deux parties : le cadre prend le filament 1 et le remplissage le filament 2 ; copier l'objet dans le trancheur copie donc les deux

**Limites**

- Une seule pièce unique est traitée à chaque passage : les copies présentes dans le fichier ne sont pas disposées, dupliquez la pièce dans le trancheur
- Seuls les creux traversants à la hauteur de coupe choisie sont détectés
- Les couleurs sont affectées aux extrudeurs 1 et 2 (3MF de type Bambu) : vérifiez-les dans votre trancheur
- Le trou percé dans l'objet demande la bibliothèque manifold3d, fournie avec Stellio ; si le perçage échoue, une erreur est affichée

- Permissions `ui`, `api:read` et `api:write`, aucun réseau.

Installation : Plugins › Catalogue › Fill & color › Installer, puis l'activer.

Licence : GNU AGPL v3.

📖 [Documentation complète](https://stellio-app.com/docs/fr/Plugin-fill-inlay/)

</details>

<details>
<summary><b>Deutsch</b></summary>

Nimmt ein Modell mit durchgehenden Aussparungen (Rahmen, Schablone, Abzeichen, Token…) und erzeugt das Teil, das sie in einer anderen Farbe füllt. Das Ergebnis ist ein einzelnes Objekt mit zwei Teilen, „Cadre“ (Rahmen) und „Remplissage“ (Füllung), das im Slicer kopiert werden kann. Wird über das Menü **Plugins** in der linken Leiste geöffnet.

**Was das Plugin macht:** Füllt die Vertiefungen eines 3MF/STL-Modells (Rahmen, Schablone, Abzeichen, vertiefter Text oder Logo) mit einem zweiten Teil gleicher Form für einen zweifarbigen Einsatz und speichert ein zweifarbiges 3MF.

- 3MF- oder STL-Modell per Drag & Drop oder aus der Bibliothek wählen; enthält die Datei mehrere verschiedene Teile, wählt eine Liste das zu bearbeitende
- Die Aussparungen werden an einem Schnitt durch das Modell erkannt (Schnitthöhe einstellbar); die 2D-Vorschau zeigt Rahmen und Füllung, ein Kontrollkästchen pro Aussparung lässt einzelne leer
- Zwei Farben: Rahmen und Füllung, aus den Spulen Ihres Filamentbestands oder mit freier Farbwahl; eine Schaltfläche vertauscht sie
- Rahmenhöhe (die Kontur wird auf die gewünschte Höhe gestreckt), Beginn der Füllung von unten und Füllungsdicke: die Füllung darf über den Rahmen hinausragen
- Schlüsselanhänger-Öse: außen (angefügter Ring, am Rahmen befestigt, durchgehendes Loch) oder ins Objekt gebohrtes Loch (durch Rahmen und Füllung); Platzierung per Klick in die Vorschau, mit den Schaltflächen oder per Koordinaten
- Erweiterte Einstellungen: Schnitthöhe, Spiel um die Füllung, Mindestfläche der Aussparungen
- „In 3D ansehen“: freie Ansicht mit der Maus, mit beiden Farben
- Speichert eine 3MF in einem Ordner Ihrer Bibliothek (in der Liste oder mit Durchsuchen wählen; ein Ordner kann im Plugin angelegt werden). Die Originaldatei wird nie verändert
- Die 3MF enthält ein einzelnes Objekt mit zwei Teilen: Der Rahmen nutzt Filament 1, die Füllung Filament 2; Kopieren des Objekts im Slicer kopiert also beide

**Grenzen**

- Pro Durchgang wird nur ein einzelnes Teil bearbeitet: Kopien in der Datei werden nicht angeordnet, duplizieren Sie das Teil im Slicer
- Nur durchgehende Aussparungen auf der gewählten Schnitthöhe werden erkannt
- Die Farben werden den Extrudern 1 und 2 zugeordnet (3MF im Bambu-Stil): im Slicer prüfen
- Das ins Objekt gebohrte Loch benötigt die mit Stellio gelieferte Bibliothek manifold3d; schlägt das Bohren fehl, wird ein Fehler angezeigt

- Berechtigungen `ui`, `api:read` und `api:write`, kein Netzwerk.

Installation: Plugins › Katalog › Fill & color › Installieren, dann aktivieren.

Lizenz: GNU AGPL v3.

📖 [Vollständige Dokumentation](https://stellio-app.com/docs/de/Plugin-fill-inlay/)

</details>

<details>
<summary><b>Español</b></summary>

Toma un modelo con huecos pasantes (marco, plantilla, insignia, ficha…) y fabrica la pieza que los rellena, en otro color. El resultado es un único objeto con dos partes, «Cadre» (marco) y «Remplissage» (relleno), que se puede copiar en el laminador. Se abre desde el menú **Plugins** de la barra izquierda.

**Qué hace:** Rellena los huecos de un modelo 3MF/STL (marco, plantilla, placa, texto o logotipo hundido) con una segunda pieza de la misma forma para imprimir una incrustación de dos colores, y guarda un 3MF de dos colores.

- Elija un modelo 3MF o STL arrastrándolo o desde la biblioteca; si el archivo contiene varias piezas distintas, una lista permite elegir la que se procesa
- Los huecos se detectan en un corte del modelo (altura de corte ajustable); la vista previa 2D muestra el marco y el relleno, y una casilla por hueco permite dejar algunos vacíos
- Dos colores: marco y relleno, elegidos entre las bobinas de su stock de filamento o con un selector libre; un botón los intercambia
- Altura del marco (el contorno se estira a la altura deseada), inicio del relleno desde abajo y grosor del relleno: el relleno puede sobresalir por encima del marco
- Anilla de llavero: por fuera (anilla añadida, pegada al marco, agujero pasante) o agujero taladrado en el objeto (atraviesa el marco y el relleno); se coloca con un clic en la vista previa, con los botones o por coordenadas
- Ajustes avanzados: altura de corte, holgura alrededor del relleno, superficie mínima de los huecos
- «Ver en 3D»: vista libre con el ratón, con los dos colores
- Guarda un 3MF en una carpeta de su biblioteca (a elegir en la lista o con Examinar; se puede crear una carpeta desde el plugin). El archivo original nunca se modifica
- El 3MF contiene un único objeto con dos partes: el marco usa el filamento 1 y el relleno el filamento 2; copiar el objeto en el laminador copia, pues, ambas

**Límites**

- Solo se procesa una pieza única por ejecución: las copias del archivo no se disponen, duplique la pieza en el laminador
- Solo se detectan los huecos pasantes a la altura de corte elegida
- Los colores se asignan a los extrusores 1 y 2 (3MF tipo Bambu): compruébelos en su laminador
- El agujero taladrado en el objeto necesita la biblioteca manifold3d, incluida con Stellio; si el taladrado falla, se muestra un error

- Permisos `ui`, `api:read` y `api:write`, sin red.

Instalación: Plugins › Catálogo › Fill & color › Instalar, y luego activarlo.

Licencia: GNU AGPL v3.

📖 [Documentación completa](https://stellio-app.com/docs/es/Plugin-fill-inlay/)

</details>

<details>
<summary><b>Português</b></summary>

Pega num modelo com vazios passantes (moldura, estêncil, crachá, ficha…) e fabrica a peça que os preenche, noutra cor. O resultado é um único objeto com duas partes, «Cadre» (moldura) e «Remplissage» (preenchimento), que pode ser copiado no fatiador. Abre-se a partir do menu **Plugins** da barra esquerda.

**O que faz:** Preenche os rebaixos de um modelo 3MF/STL (moldura, estêncil, emblema, texto ou logótipo rebaixado) com uma segunda peça da mesma forma para imprimir uma incrustação de duas cores, e guarda um 3MF de duas cores.

- Escolha um modelo 3MF ou STL por arrastar e largar ou na biblioteca; se o ficheiro tiver várias peças diferentes, uma lista permite escolher a que é tratada
- Os vazios são detetados num corte do modelo (altura de corte ajustável); a pré-visualização 2D mostra a moldura e o preenchimento, e uma caixa por vazio permite deixar alguns vazios
- Duas cores: moldura e preenchimento, escolhidas entre as bobinas do seu stock de filamento ou com um seletor livre; um botão troca-as
- Altura da moldura (o contorno é esticado até à altura desejada), início do preenchimento a partir de baixo e espessura do preenchimento: o preenchimento pode sobressair acima da moldura
- Argola de porta-chaves: no exterior (argola adicionada, colada à moldura, furo passante) ou furo feito no objeto (atravessa a moldura e o preenchimento); colocada com um clique na pré-visualização, com os botões ou por coordenadas
- Definições avançadas: altura de corte, folga à volta do preenchimento, área mínima dos vazios
- «Ver em 3D»: vista livre com o rato, com as duas cores
- Guarda um 3MF numa pasta da sua biblioteca (a escolher na lista ou com Procurar; pode criar-se uma pasta no plugin). O ficheiro original nunca é modificado
- O 3MF contém um único objeto com duas partes: a moldura usa o filamento 1 e o preenchimento o filamento 2; copiar o objeto no fatiador copia, portanto, ambas

**Limites**

- Só é tratada uma peça única por execução: as cópias do ficheiro não são dispostas, duplique a peça no fatiador
- Só são detetados os vazios passantes na altura de corte escolhida
- As cores são atribuídas aos extrusores 1 e 2 (3MF tipo Bambu): verifique-as no seu fatiador
- O furo feito no objeto precisa da biblioteca manifold3d, fornecida com o Stellio; se a perfuração falhar, é mostrado um erro

- Permissões `ui`, `api:read` e `api:write`, sem rede.

Instalação: Plugins › Catálogo › Fill & color › Instalar, e depois ativá-lo.

Licença: GNU AGPL v3.

📖 [Documentação completa](https://stellio-app.com/docs/pt/Plugin-fill-inlay/)

</details>

<details>
<summary><b>Italiano</b></summary>

Prende un modello con cavità passanti (cornice, stencil, badge, gettone…) e crea il pezzo che le riempie, in un altro colore. Il risultato è un unico oggetto con due parti, «Cadre» (cornice) e «Remplissage» (riempimento), che si può copiare nello slicer. Si apre dal menu **Plugin** della barra sinistra.

**Cosa fa:** Riempie le cavità di un modello 3MF/STL (cornice, stencil, targhetta, testo o logo incavato) con un secondo pezzo della stessa forma per stampare un intarsio a due colori, e salva un 3MF a due colori.

- Scegli un modello 3MF o STL trascinandolo o dalla libreria; se il file contiene più pezzi diversi, un elenco permette di scegliere quello da elaborare
- Le cavità sono rilevate su una sezione del modello (altezza di taglio regolabile); l'anteprima 2D mostra la cornice e il riempimento, e una casella per cavità permette di lasciarne alcune vuote
- Due colori: cornice e riempimento, scelti tra le bobine del tuo stock di filamento o con un selettore libero; un pulsante li inverte
- Altezza della cornice (il contorno viene allungato all'altezza voluta), inizio del riempimento dal basso e spessore del riempimento: il riempimento può sporgere sopra la cornice
- Anello portachiavi: all'esterno (anello aggiunto, attaccato alla cornice, foro passante) o foro praticato nell'oggetto (attraversa cornice e riempimento); si posiziona con un clic sull'anteprima, con i pulsanti o per coordinate
- Impostazioni avanzate: altezza di taglio, gioco attorno al riempimento, area minima delle cavità
- «Vedi in 3D»: vista libera con il mouse, con entrambi i colori
- Salva un 3MF in una cartella della tua libreria (da scegliere nell'elenco o con Sfoglia; si può creare una cartella dal plugin). Il file originale non viene mai modificato
- Il 3MF contiene un unico oggetto con due parti: la cornice usa il filamento 1 e il riempimento il filamento 2; copiare l'oggetto nello slicer copia quindi entrambe

**Limiti**

- Viene elaborato un solo pezzo unico per volta: le copie presenti nel file non vengono disposte, duplica il pezzo nello slicer
- Vengono rilevate solo le cavità passanti all'altezza di taglio scelta
- I colori sono assegnati agli estrusori 1 e 2 (3MF in stile Bambu): controllali nello slicer
- Il foro praticato nell'oggetto richiede la libreria manifold3d, fornita con Stellio; se la foratura fallisce, viene mostrato un errore

- Permessi `ui`, `api:read` e `api:write`, nessuna rete.

Installazione: Plugin › Catalogo › Fill & color › Installa, poi attivalo.

Licenza: GNU AGPL v3.

📖 [Documentazione completa](https://stellio-app.com/docs/it/Plugin-fill-inlay/)

</details>

<details>
<summary><b>中文</b></summary>

读取带有贯穿凹槽的模型（边框、镂空模板、徽章、代币等），生成用另一种颜色填充这些凹槽的零件。结果是一个包含“Cadre”（边框）和“Remplissage”（填充）两个部分的单一对象，可在切片软件中复制。从左侧栏的 **插件** 菜单打开。

**功能：** 用形状相同的第二个零件填充 3MF/STL 模型的凹槽（边框、镂空模板、徽章、凹陷的文字或标志），打印双色嵌入件，并保存为双色 3MF。

- 通过拖放或从库中选择 3MF 或 STL 模型；文件包含多个不同零件时，可在列表中选择要处理的零件
- 在模型的截面上检测凹槽（切割高度可调）；2D 预览显示边框和填充，每个凹槽有一个复选框，可让部分凹槽保持为空
- 两种颜色：边框和填充，可从耗材库存的线轴中选择，或使用自由取色器；一个按钮可互换两者
- 边框高度（轮廓被拉伸到所需高度）、填充起始高度（从底部算起）和填充厚度：填充可以高出边框
- 钥匙扣环：位于外侧（附加的环，与边框相连，孔贯通）或在对象内部钻孔（贯穿边框和填充）；可点击预览、使用按钮或输入坐标来放置
- 高级设置：切割高度、填充周围的间隙、凹槽的最小面积
- “3D 查看”：用鼠标自由查看，显示两种颜色
- 将 3MF 保存到库中的文件夹（在列表中选择或使用“浏览”；可在插件中新建文件夹）。原始文件不会被修改
- 3MF 只包含一个由两部分组成的对象：边框使用耗材 1，填充使用耗材 2；因此在切片软件中复制该对象会同时复制两部分

**限制**

- 每次只处理一个唯一零件：文件中的副本不会被排列，请在切片软件中复制该零件
- 仅检测所选切割高度处的贯穿凹槽
- 颜色对应挤出机 1 和 2（Bambu 风格 3MF）：请在切片软件中确认
- 在对象内部钻孔需要 Stellio 自带的 manifold3d 库；钻孔失败时会显示错误

- 权限 `ui`、`api:read` 和 `api:write`，无网络。

安装：插件 › 目录 › Fill & color › 安装，然后启用。

许可证：GNU AGPL v3。

📖 [完整文档](https://stellio-app.com/docs/zh/Plugin-fill-inlay/)

</details>

<details>
<summary><b>日本語</b></summary>

貫通したくぼみのあるモデル（フレーム、ステンシル、バッジ、トークンなど）を読み込み、そのくぼみを別の色で埋めるパーツを作ります。結果は「Cadre」（フレーム）と「Remplissage」（充填）の2つのパーツを持つ1つのオブジェクトで、スライサーでコピーできます。左バーの **プラグイン** メニューから開きます。

**できること：** 3MF/STL モデルの凹み（フレーム、ステンシル、バッジ、凹んだ文字やロゴ）を同じ形の 2 つ目のパーツで埋め、2 色のインレイとして印刷できる 2 色 3MF を保存します。

- 3MF または STL モデルをドラッグ＆ドロップまたはライブラリから選択。ファイルに複数の異なるパーツがある場合は、リストで処理するものを選べます
- くぼみはモデルの断面で検出されます（カット高さは調整可能）。2D プレビューにフレームと充填が表示され、くぼみごとのチェックボックスで一部を空のままにできます
- 2色：フレームと充填を、フィラメント在庫のスプールまたは自由なカラーピッカーから選択。ボタンで入れ替え可能
- フレームの高さ（輪郭を希望の高さに引き伸ばす）、底からの充填開始位置、充填の厚み：充填をフレームより上にはみ出させることもできます
- キーホルダーのリング：外側（追加リング、フレームに接続、貫通穴）またはオブジェクト内に開ける穴（フレームと充填を貫通）。プレビューのクリック、ボタン、座標で配置します
- 詳細設定：カット高さ、充填まわりのすき間、くぼみの最小面積
- 「3D で見る」：マウスで自由に回せるビュー、2色表示
- ライブラリのフォルダに 3MF を保存（リストまたは「参照」で選択。プラグインからフォルダ作成も可能）。元のファイルは変更されません
- 3MF は2つのパーツを持つ1つのオブジェクトです。フレームはフィラメント 1、充填はフィラメント 2 を使用するため、スライサーでオブジェクトをコピーすると両方がコピーされます

**制限**

- 1回の処理で扱うのは1つの固有パーツのみです。ファイル内のコピーは配置されないので、スライサーでパーツを複製してください
- 選択したカット高さで貫通しているくぼみのみ検出されます
- 色はエクストルーダー 1 と 2 に対応します（Bambu 形式の 3MF）。スライサーで確認してください
- オブジェクト内に開ける穴には Stellio 同梱の manifold3d ライブラリが必要です。穴あけに失敗するとエラーが表示されます

- 権限 `ui`、`api:read`、`api:write`。ネットワークなし。

インストール：プラグイン › カタログ › Fill & color › インストールして有効化します。

ライセンス：GNU AGPL v3。

📖 [完全なドキュメント](https://stellio-app.com/docs/ja/Plugin-fill-inlay/)

</details>

