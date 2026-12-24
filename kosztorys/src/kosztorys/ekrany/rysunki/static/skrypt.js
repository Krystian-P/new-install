// Przeglądarka rzutu. Współrzędne strony są w punktach PDF, od lewego dolnego rogu.

const box = document.querySelector("[data-rysunki]");
if (box) start(box);

function start(root) {
  const settings = JSON.parse(root.dataset.rysunki);
  const layerNames = JSON.parse(root.querySelector("[data-nazwy-warstw]").textContent);
  const canvas = root.querySelector("canvas");
  const ctx = canvas.getContext("2d");
  const details = root.querySelector("#rysunki-szczegoly");
  const status = root.querySelector(".rysunki-stan");
  const METERS_PER_POINT = 0.0254 / 72;
  const MAX_SCALE = 24; // pikseli na punkt
  const TILE = settings.kwadrat;
  const narrow = matchMedia("(max-width: 60rem)");
  const calm = matchMedia("(prefers-reduced-motion: reduce)");

  const styles = getComputedStyle(root);
  const color = (name) => styles.getPropertyValue(`--rysunki-${name}`).trim() || "#1a2430";
  const colors = Object.fromEntries(Object.keys(layerNames).map((name) => [name, color(name)]));
  const accent = color("zaznaczenie");

  let elements = [];
  let issues = [];
  let paperScale = null; // 50 oznacza 1:50
  let page = null; // {width, height} strony PDF, gdy jest podgląd
  let bounds = settings.obszar ?? [0, 0, 842, 595];
  let view = { x: 0, y: 0, scale: 1 }; // środek widoku i powiększenie
  let size = { width: 0, height: 0, ratio: 1 };
  let ready = false; // widok ustawiony
  let moved = false; // użytkownik sam zmienił widok
  let selected = settings.element;
  let issue = null;
  let focusArea = null; // podświetlone miejsce, reszta jest przyciemniona
  let tool = "wskaz";
  let points = [];
  let cursor = null;
  let labels = []; // podpisy pomieszczeń na ekranie

  // Pamięć przeglądarki

  function remember(store, key, value) {
    try {
      store.setItem(key, JSON.stringify(value));
    } catch {
      // Bez pamięci przeglądarki wszystko działa do odświeżenia strony.
    }
  }
  function recall(store, key) {
    try {
      return JSON.parse(store.getItem(key));
    } catch {
      return null;
    }
  }
  const layersKey = `rysunki-ukryte:${settings.adres}`;
  const viewKey = `rysunki-widok:${settings.adres}:${settings.dokument}:${settings.strona}`;
  const hidden = new Set(recall(localStorage, layersKey) ?? ["usuniete"]);

  // Przeliczanie punktów

  const toScreen = ([x, y]) => [
    (x - view.x) * view.scale + size.width / 2,
    size.height / 2 - (y - view.y) * view.scale,
  ];
  const toPage = (sx, sy) => [
    view.x + (sx - size.width / 2) / view.scale,
    view.y - (sy - size.height / 2) / view.scale,
  ];
  const boxOf = (points) => {
    const area = [Infinity, Infinity, -Infinity, -Infinity];
    for (const [x, y] of points) {
      area[0] = Math.min(area[0], x);
      area[1] = Math.min(area[1], y);
      area[2] = Math.max(area[2], x);
      area[3] = Math.max(area[3], y);
    }
    return area;
  };
  const corners = ([x0, y0, x1, y1]) => [[x0, y0], [x1, y1]];
  const grow = ([x0, y0, x1, y1], by) => [x0 - by, y0 - by, x1 + by, y1 + by];

  function fitScale([x0, y0, x1, y1], margin) {
    return Math.min(
      Math.max(1, size.width - 2 * margin) / Math.max(x1 - x0, 1),
      Math.max(1, size.height - 2 * margin) / Math.max(y1 - y0, 1),
    );
  }
  const wholeScale = () => fitScale(bounds, 12);

  function setView(x, y, scale) {
    const least = Math.min(wholeScale(), 1) * 0.7;
    view.scale = Math.min(MAX_SCALE, Math.max(least, scale));
    view.x = Math.min(bounds[2], Math.max(bounds[0], x));
    view.y = Math.min(bounds[3], Math.max(bounds[1], y));
    ready = true;
    draw();
  }
  function showArea(area, scale) {
    setView((area[0] + area[2]) / 2, (area[1] + area[3]) / 2, scale);
  }
  const showWhole = () => showArea(bounds, wholeScale());

  // Miejsce z otoczeniem, żeby było wiadomo, gdzie na rzucie leży.
  function showPlace(area) {
    const around = Math.max(area[2] - area[0], area[3] - area[1], 60) * 0.4;
    focusArea = area;
    showArea(area, Math.min(8, fitScale(grow(area, around), 0)));
  }

  function zoom(factor, sx = size.width / 2, sy = size.height / 2) {
    const [x, y] = toPage(sx, sy);
    moved = true;
    setView(view.x, view.y, view.scale * factor);
    const [nx, ny] = toPage(sx, sy);
    setView(view.x + x - nx, view.y + y - ny, view.scale);
  }
  function pan(dx, dy) {
    moved = true;
    setView(view.x - dx / view.scale, view.y + dy / view.scale, view.scale);
  }

  // Kwadraty z obrazem strony

  const tiles = new Map(); // klucz -> obraz, null w trakcie, false po błędzie
  const KEPT_TILES = 48;
  let wanted = [];
  let loading = 0;

  function tilesAt(level) {
    const step = TILE / 2 ** level;
    const [left, top] = toPage(0, 0);
    const [right, bottom] = toPage(size.width, size.height);
    const last = [Math.ceil(page.width / step) - 1, Math.ceil(page.height / step) - 1];
    const found = [];
    const [firstY, lastY] = [Math.floor((page.height - top) / step), Math.floor((page.height - bottom) / step)];
    const [firstX, lastX] = [Math.floor(left / step), Math.floor(right / step)];
    for (let j = Math.max(0, firstY); j <= Math.min(last[1], lastY); j++) {
      for (let i = Math.max(0, firstX); i <= Math.min(last[0], lastX); i++) {
        found.push({ key: `${level}/${i}/${j}`, x: i * step, top: page.height - j * step, step });
      }
    }
    return found;
  }

  function drawPage() {
    const sharp = Math.min(settings.najwyzszyPoziom, Math.max(0, Math.ceil(Math.log2(view.scale * size.ratio) - 0.2)));
    wanted = [];
    // Od najmniej ostrych, żeby pod brakującym kwadratem coś było widać.
    const complete = tilesAt(sharp).every((tile) => tiles.get(tile.key));
    for (let level = complete ? sharp : 0; level <= sharp; level++) {
      for (const tile of tilesAt(level)) {
        const image = tiles.get(tile.key);
        if (image) {
          tiles.delete(tile.key); // Na koniec kolejki, bo jest w użyciu.
          tiles.set(tile.key, image);
          const [sx, sy] = toScreen([tile.x, tile.top]);
          const k = (tile.step * view.scale) / TILE;
          ctx.drawImage(image, sx, sy, image.width * k, image.height * k);
        } else if (image === undefined && (level === 0 || level === sharp)) {
          wanted.push(tile.key);
        }
      }
    }
    loadTiles();
  }

  async function loadTiles() {
    while (loading < 4 && wanted.length) {
      const key = wanted.shift();
      if (tiles.has(key)) continue;
      tiles.set(key, null);
      loading++;
      fetch(`${settings.adres}/podglad/${settings.dokument}/${settings.strona}/${key}.png`)
        .then((answer) => (answer.ok ? answer.blob() : Promise.reject(new Error(answer.status))))
        .then((blob) => createImageBitmap(blob))
        .then(
          (image) => tiles.set(key, image),
          () => {
            tiles.set(key, false);
            say("Części rysunku nie udało się wczytać. Odśwież stronę.");
          },
        )
        .finally(() => {
          loading--;
          forgetTiles();
          draw();
        });
    }
  }
  function forgetTiles() {
    let extra = [...tiles.values()].filter(Boolean).length - KEPT_TILES;
    for (const [key, image] of tiles) {
      if (extra <= 0) break;
      if (!image || key.startsWith("0/")) continue;
      image.close();
      tiles.delete(key);
      extra--;
    }
  }

  function say(text) {
    status.textContent = text;
    status.hidden = !text;
  }

  async function loadPage() {
    if (!settings.podglad) {
      say("Nie ma podglądu strony. Widać tylko zaznaczone elementy.");
      return;
    }
    say("Wczytuję rysunek…");
    try {
      const answer = await fetch(`${settings.adres}/podglad/${settings.dokument}/${settings.strona}`);
      if (answer.status === 404) return say("W tym dokumencie nie ma takiej strony.");
      if (!answer.ok) throw new Error(answer.status);
      const info = await answer.json();
      page = { width: info.szerokosc, height: info.wysokosc };
      root.querySelector("[data-stron]")?.replaceChildren(` z ${info.stron}`);
      if (settings.strona >= info.stron) root.querySelector("[data-nastepna]")?.remove();
      say("");
    } catch {
      say("Nie udało się pokazać strony. Widać tylko zaznaczone elementy.");
    }
    updateBounds();
  }

  function updateBounds() {
    if (page) bounds = [0, 0, page.width, page.height];
    else {
      const all = [
        ...elements.filter((e) => e.points.length).flatMap((e) => corners(e.box)),
        ...issues.flatMap((i) => i.obszary.flatMap(corners)),
        ...(settings.obszar ? corners(settings.obszar) : []),
      ];
      bounds = all.length ? grow(boxOf(all), 30) : [0, 0, 842, 595];
    }
    if (ready && !moved && !focusArea) showWhole();
    draw();
  }

  // Dane elementów

  const visible = (element) => !hidden.has(element.warstwa) || element.id === selected;
  const isClosed = (line) =>
    line.length > 3 && line[0][0] === line.at(-1)[0] && line[0][1] === line.at(-1)[1];

  function loadData(data) {
    const first = !loadData.done;
    loadData.done = true;
    paperScale = data.skala;
    issues = data.sprawy;
    elements = data.elementy.map((element) => {
      const all = element.linie.flat();
      return { ...element, points: all, box: boxOf(all) };
    });
    elements.sort((a, b) => isRoom(b) - isRoom(a) || a.warstwa.localeCompare(b.warstwa));
    sceneVersion++;
    showLayers();
    showList();
    updateBounds();
    refreshTool();
    if (!first) return;
    const saved = recall(sessionStorage, viewKey);
    // „Cofnij” i odświeżenie strony zostawiają widok, a link z innego ekranu pokazuje miejsce.
    const kind = performance.getEntriesByType("navigation")[0]?.type;
    const returned = document.querySelector("[data-zmiana]") || kind === "reload" || kind === "back_forward";
    const element = elements.find((e) => e.id === selected);
    if (saved && returned) {
      moved = true;
      setView(...saved);
    } else if (settings.obszar) showPlace(settings.obszar);
    else if (element?.points.length) showPlace(element.box);
    else showWhole();
  }

  function tracePath(path, lines) {
    for (const line of lines) {
      if (line.length < 2) continue;
      line.forEach(([x, y], n) => (n ? path.lineTo(x, y) : path.moveTo(x, y)));
      if (isClosed(line)) path.closePath();
    }
  }

  // Linie elementów powstają na osobnym obrazie, większym od widoku. Przesuwanie
  // przesuwa gotowy obraz, a nowy rysuje się partiami, żeby nie zatrzymać palca.

  const MARGIN = 0.3; // zapas obrazu z każdej strony widoku
  let scene = null; // gotowy obraz
  let job = null; // obraz w trakcie rysowania
  let spare = null; // wolne płótno
  let sceneVersion = 0; // rośnie, gdy zmieniają się elementy albo warstwy
  let portion = 4000; // tyle odcinków na klatkę, dobierane do szybkości urządzenia
  let lastFrame = 0;

  const isRoom = (element) => element.rodzaj === "pomieszczenie";
  const isFresh = (image) =>
    image && image.version === sceneVersion && image.view.scale === view.scale && image.size === size;
  function covers(image) {
    const [dx, dy] = [Math.abs(view.x - image.view.x), Math.abs(view.y - image.view.y)];
    return dx * view.scale <= size.width * MARGIN && dy * view.scale <= size.height * MARGIN;
  }

  function newJob() {
    const image = job?.canvas ?? spare ?? document.createElement("canvas");
    const [width, height] = [size.width * (1 + 2 * MARGIN), size.height * (1 + 2 * MARGIN)];
    image.width = Math.ceil(width * size.ratio);
    image.height = Math.ceil(height * size.ratio);
    const area = [
      view.x - width / 2 / view.scale, view.y - height / 2 / view.scale,
      view.x + width / 2 / view.scale, view.y + height / 2 / view.scale,
    ];
    const brush = image.getContext("2d");
    const k = view.scale * size.ratio;
    brush.setTransform(k, 0, 0, -k, image.width / 2 - view.x * k, image.height / 2 + view.y * k);
    brush.lineJoin = brush.lineCap = "round";
    const items = elements.filter(
      ({ box: b, points: all, warstwa }) =>
        all.length > 1 && !hidden.has(warstwa) && b[0] < area[2] && b[2] > area[0] && b[1] < area[3] && b[3] > area[1],
    );
    return { canvas: image, brush, items, next: 0, view: { ...view }, size, version: sceneVersion };
  }

  function drawPortion(work) {
    const { brush, items } = work;
    const lineWidth = Math.min(4, Math.max(1.5, work.view.scale * 0.9));
    let left = portion;
    while (left > 0 && work.next < items.length) {
      const first = items[work.next];
      let inPath = 0;
      brush.beginPath();
      // Jedna ścieżka na kilkaset odcinków w tym samym stylu.
      while (work.next < items.length && inPath < 400) {
        const item = items[work.next];
        if (item.warstwa !== first.warstwa || item.bezPozycji !== first.bezPozycji || isRoom(item) !== isRoom(first)) break;
        tracePath(brush, item.linie);
        inPath += item.points.length;
        work.next++;
      }
      left -= inPath;
      if (isRoom(first)) {
        brush.fillStyle = "#55616e14";
        brush.fill();
      }
      strokeOn(brush, work.view.scale, colors[first.warstwa], isRoom(first) ? 1.2 : lineWidth, first.bezPozycji ? [7, 6] : []);
    }
    return work.next >= items.length;
  }

  function drawScene(now) {
    const pause = now - lastFrame;
    lastFrame = now;
    if (job && pause < 100) portion = Math.min(20000, Math.max(400, portion * (pause > 24 ? 0.6 : 1.2)));
    if (job && (job.version !== sceneVersion || job.size !== size)) job = newJob();
    if (!job && !(isFresh(scene) && covers(scene))) job = newJob();
    if (job && drawPortion(job)) {
      spare = scene?.canvas; // Dwa płótna na zmianę, żeby nie zajmować wciąż nowej pamięci.
      scene = job;
      job = null;
    }
    if (job || !(isFresh(scene) && covers(scene))) draw();
    if (!scene) return;
    const k = view.scale / scene.view.scale;
    const [x, y] = toScreen([scene.view.x, scene.view.y]);
    const [w, h] = [(scene.canvas.width / scene.size.ratio) * k, (scene.canvas.height / scene.size.ratio) * k];
    ctx.drawImage(scene.canvas, x - w / 2, y - h / 2, w, h);
  }

  // Rysowanie

  let frame = 0;
  function draw() {
    frame ||= requestAnimationFrame((now) => {
      frame = 0;
      paint(now);
    });
  }
  const screenSpace = () => ctx.setTransform(size.ratio, 0, 0, size.ratio, 0, 0);
  function pageSpace() {
    const k = view.scale * size.ratio;
    ctx.setTransform(
      k, 0, 0, -k,
      (size.width / 2) * size.ratio - view.x * k,
      (size.height / 2) * size.ratio + view.y * k,
    );
  }
  function strokeOn(target, scale, style, width, dash = []) {
    target.strokeStyle = style;
    target.lineWidth = width / scale;
    target.setLineDash(dash.map((v) => v / scale));
    target.stroke();
    target.setLineDash([]);
  }
  function dot([x, y], radius, fill, edge = "#fff") {
    ctx.beginPath();
    ctx.arc(x, y, radius, 0, 7);
    ctx.fillStyle = fill;
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = edge;
    ctx.stroke();
  }
  function label(text, x, y, { fill = "#1a2430", back = "#ffffffd9" } = {}) {
    const width = ctx.measureText(text).width + 12;
    ctx.fillStyle = back;
    ctx.fillRect(x - width / 2, y - 12, width, 24);
    ctx.fillStyle = fill;
    ctx.fillText(text, x, y + 1);
  }
  const issueMark = (area) => toScreen([area[2], area[3]]);

  function paint(now) {
    if (!ready || !size.width) return;
    screenSpace();
    ctx.clearRect(0, 0, size.width, size.height);
    const [left, top] = toScreen([bounds[0], bounds[3]]);
    ctx.fillStyle = "#fff";
    ctx.fillRect(left, top, (bounds[2] - bounds[0]) * view.scale, (bounds[3] - bounds[1]) * view.scale);
    if (page) drawPage();

    drawScene(now);
    ctx.lineJoin = ctx.lineCap = "round";
    ctx.font = "600 15px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    for (const element of elements) {
      if (hidden.has(element.warstwa)) continue;
      for (const line of element.linie) {
        if (line.length === 1) dot(toScreen(line[0]), element.rodzaj === "notatka" ? 9 : 7, colors[element.warstwa]);
      }
    }
    labels = [];
    for (const element of elements) {
      if (!isRoom(element) || !visible(element) || !element.points.length) continue;
      const [x0, y0, x1, y1] = element.box;
      const [w, h] = [ctx.measureText(element.nazwa).width + 12, (y1 - y0) * view.scale];
      if ((x1 - x0) * view.scale < w || h < 40) continue;
      const [sx, sy] = toScreen([(x0 + x1) / 2, y1]);
      if (sx < -w || sx > size.width + w || sy < -40 || sy > size.height) continue;
      label(element.nazwa, sx, sy + 16);
      labels.push({ id: element.id, box: [sx - w / 2, sy + 4, sx + w / 2, sy + 28] });
    }
    if (focusArea) drawFocus();
    if (!hidden.has("sprawy")) drawIssues();
    drawSelected();
    if (tool !== "wskaz") drawPoints();
    if (canvas.matches(":focus-visible")) drawCross();
  }

  function drawFocus() {
    const [x0, y0, x1, y1] = grow(focusArea, 6);
    const [sx, sy] = toScreen([x0, y1]);
    const [w, h] = [(x1 - x0) * view.scale, (y1 - y0) * view.scale];
    ctx.beginPath();
    ctx.rect(0, 0, size.width, size.height);
    ctx.rect(sx, sy, w, h);
    ctx.fillStyle = "#10202f55";
    ctx.fill("evenodd");
    ctx.lineWidth = 3;
    ctx.strokeStyle = accent;
    ctx.strokeRect(sx, sy, w, h);
  }

  function drawIssues() {
    for (const item of issues) {
      for (const area of item.obszary) {
        const [sx, sy] = toScreen([area[0], area[3]]);
        ctx.setLineDash([4, 4]);
        ctx.lineWidth = item.id === issue ? 4 : 2;
        ctx.strokeStyle = colors.sprawy;
        ctx.strokeRect(sx, sy, (area[2] - area[0]) * view.scale, (area[3] - area[1]) * view.scale);
        ctx.setLineDash([]);
        const mark = issueMark(area);
        dot(mark, 12, "#f7c948", colors.sprawy);
        ctx.fillStyle = "#3d2800";
        ctx.fillText("!", mark[0], mark[1] + 1);
      }
    }
  }

  function drawSelected() {
    const element = elements.find((e) => e.id === selected);
    if (!element) return;
    pageSpace();
    ctx.beginPath();
    tracePath(ctx, element.linie);
    const width = Math.min(6, Math.max(3, view.scale * 1.6));
    strokeOn(ctx, view.scale, "#fff", width + 3);
    strokeOn(ctx, view.scale, accent, width);
    screenSpace();
    for (const line of element.linie) if (line.length === 1) dot(toScreen(line[0]), 12, accent);
  }

  const isRoomTool = () => tool === "rysuj" && kindField()?.value === "pomieszczenie";
  const isSingle = () => tool === "notatka" || (tool === "rysuj" && kindField()?.value === "urządzenie");

  function drawPoints() {
    const all = cursor && points.length && !isSingle() ? [...points, cursor] : points;
    const place = all.map(toScreen);
    if (place.length > 1) {
      ctx.beginPath();
      place.forEach(([x, y], n) => (n ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
      if (isRoomTool()) ctx.closePath();
      ctx.lineWidth = 7;
      ctx.strokeStyle = "#fff";
      ctx.stroke();
      ctx.lineWidth = 3;
      ctx.strokeStyle = accent;
      ctx.stroke();
    }
    points.map(toScreen).forEach((at) => dot(at, 6, accent));
    const text = measured(all);
    if (text && place.length > 1) {
      const [x, y] = place.at(-1);
      label(text, Math.min(size.width - 60, Math.max(60, x)), Math.max(16, y - 24), { fill: "#fff", back: accent });
    }
  }

  function drawCross() {
    const [x, y] = [size.width / 2, size.height / 2];
    for (const [style, width] of [["#fff", 5], ["#1a2430", 2]]) {
      ctx.beginPath();
      ctx.moveTo(x - 14, y);
      ctx.lineTo(x + 14, y);
      ctx.moveTo(x, y - 14);
      ctx.lineTo(x, y + 14);
      ctx.lineWidth = width;
      ctx.strokeStyle = style;
      ctx.stroke();
    }
  }

  // Trafianie w elementy

  function toSegment([x, y], [x0, y0], [x1, y1]) {
    const [dx, dy] = [x1 - x0, y1 - y0];
    const t = dx || dy ? Math.min(1, Math.max(0, ((x - x0) * dx + (y - y0) * dy) / (dx * dx + dy * dy))) : 0;
    return Math.hypot(x - x0 - t * dx, y - y0 - t * dy);
  }
  function inside([x, y], line) {
    let result = false;
    for (let i = 0, j = line.length - 1; i < line.length; j = i++) {
      const [[x0, y0], [x1, y1]] = [line[i], line[j]];
      if (y0 > y !== y1 > y && x < ((x1 - x0) * (y - y0)) / (y1 - y0) + x0) result = !result;
    }
    return result;
  }

  function hit(sx, sy, reach) {
    if (!hidden.has("sprawy")) {
      for (const item of issues) {
        for (const area of item.obszary) {
          const [x, y] = issueMark(area);
          if (Math.hypot(x - sx, y - sy) <= reach + 8) return { issue: item.id };
        }
      }
    }
    // Pomieszczenie bywa całe wypełnione rurą, więc łapie się je też za podpis.
    const named = labels.find(({ box: [x0, y0, x1, y1] }) => sx >= x0 && sx <= x1 && sy >= y0 && sy <= y1);
    if (named) return { element: named.id };
    const at = toPage(sx, sy);
    const near = reach / view.scale;
    let best = null;
    let bestDistance = near;
    let around = null; // najmniejszy obrys, w którego środku jest punkt
    let aroundSize = Infinity;
    for (const element of elements) {
      if (hidden.has(element.warstwa) || !element.points.length) continue;
      const [x0, y0, x1, y1] = grow(element.box, near);
      if (at[0] < x0 || at[0] > x1 || at[1] < y0 || at[1] > y1) continue;
      const room = isRoom(element);
      for (const line of element.linie) {
        if (!room) {
          for (let i = 0; i < Math.max(1, line.length - 1); i++) {
            const distance = toSegment(at, line[i], line[i + 1] ?? line[i]) - (line.length === 1 ? 8 / view.scale : 0);
            if (distance <= bestDistance) [best, bestDistance] = [element, distance];
          }
        }
        const area = (x1 - x0) * (y1 - y0) * (room ? 1e6 : 1);
        if (isClosed(line) && area < aroundSize && inside(at, line)) [around, aroundSize] = [element, area];
      }
    }
    return { element: (best ?? around)?.id };
  }

  // Zaznaczenie i opis obok

  const query = (extra) =>
    new URLSearchParams({ dokument: settings.dokument, strona: settings.strona, ...extra }).toString();

  function setAddress() {
    history.replaceState(history.state, "", `${settings.adres}?${query(selected ? { element: selected } : {})}`);
  }
  function setChosen(element, issueId) {
    selected = element || null;
    issue = issueId || null;
    setAddress();
    draw();
  }
  function choose({ element, issue: issueId }, { show = false } = {}) {
    if (tool !== "wskaz") setTool("wskaz", { restore: false });
    focusArea = null;
    setChosen(element, issueId);
    const found = elements.find((e) => e.id === selected);
    const area = found?.points.length ? found.box : issues.find((i) => i.id === issue)?.obszary[0];
    if (show && area) {
      showPlace(area);
      canvas.scrollIntoView({ block: "nearest", behavior: calm.matches ? "auto" : "smooth" });
    }
    return window.htmx.ajax("GET", `${settings.adres}/szczegoly?${query({ element: selected ?? "", sprawa: issue ?? "" })}`, {
      target: details,
      swap: "innerHTML",
    });
  }

  details.addEventListener("htmx:afterSwap", () => {
    const shown = details.querySelector("[data-element]");
    if (!shown || shown.closest("template")) return;
    // Po zapisie nowego elementu serwer odsyła od razu jego opis.
    if (tool !== "wskaz") setTool("wskaz", { restore: false });
    if ((shown.dataset.element || null) !== selected || (shown.dataset.sprawa || null) !== issue) {
      setChosen(shown.dataset.element, shown.dataset.sprawa);
    }
  });

  root.addEventListener("click", (event) => {
    if (event.target.closest("[data-odznacz]")) {
      choose({}).then(() => canvas.focus({ preventScroll: true }));
      return;
    }
    const link = event.target.closest("a[href]");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if (link.dataset.sprawaId && issues.some((i) => i.id === link.dataset.sprawaId)) {
      event.preventDefault();
      choose({ issue: link.dataset.sprawaId }, { show: true });
      return;
    }
    const url = new URL(link.href);
    const id = url.searchParams.get("element");
    if (url.pathname !== settings.adres || !elements.some((e) => e.id === id)) return;
    event.preventDefault();
    choose({ element: id }, { show: true }).then(() => details.querySelector("h3")?.focus({ preventScroll: true }));
  });

  // Warstwy i lista

  function showLayers() {
    const counts = new Map();
    for (const element of elements) counts.set(element.warstwa, (counts.get(element.warstwa) ?? 0) + 1);
    if (issues.length) counts.set("sprawy", issues.length);
    const rows = Object.keys(layerNames).filter((name) => counts.has(name)).map((name) => {
      const row = document.createElement("label");
      row.className = "check";
      const input = Object.assign(document.createElement("input"), { type: "checkbox", checked: !hidden.has(name) });
      input.addEventListener("change", () => {
        if (input.checked) hidden.delete(name);
        else hidden.add(name);
        remember(localStorage, layersKey, [...hidden]);
        sceneVersion++;
        draw();
      });
      const sample = document.createElement("span");
      sample.className = "rysunki-kolor";
      sample.style.background = colors[name];
      const count = document.createElement("span");
      count.className = "rysunki-ile";
      count.textContent = counts.get(name);
      row.append(input, sample, layerNames[name], count);
      return row;
    });
    const list = root.querySelector("[data-lista-warstw]");
    if (rows.length) list.replaceChildren(...rows);
    else list.textContent = "Na tej stronie nie ma jeszcze żadnych elementów.";
  }

  const search = root.querySelector("#rysunki-szukaj");
  const plain = (text) => text.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "").replace(/ł/g, "l");
  function showList() {
    const text = plain(search.value.trim());
    const found = elements.filter((e) => e.warstwa !== "usuniete" && plain(`${e.nazwa} ${e.pomieszczenie} ${e.rodzaj}`).includes(text));
    const rows = found.slice(0, 100).map((element) => {
      const row = document.createElement("li");
      const link = document.createElement("a");
      link.href = `${settings.adres}?${query({ element: element.id })}`;
      link.textContent = element.nazwa.length > 80 ? `${element.nazwa.slice(0, 80)}…` : element.nazwa;
      row.append(link);
      return row;
    });
    if (found.length > 100 || !found.length) {
      const row = document.createElement("li");
      row.className = "muted";
      row.textContent = found.length ? `i ${found.length - 100} więcej, zawęź szukanie` : "Nic nie znaleziono.";
      rows.push(row);
    }
    root.querySelector("[data-lista-elementow]").replaceChildren(...rows);
  }
  search.addEventListener("input", showList);
  if (narrow.matches) root.querySelector("[data-warstwy]").open = false;

  // Pomiar, dorysowanie i notatka

  const kindField = () => details.querySelector("[name=rodzaj]");
  const formatNumber = (value) => value.toLocaleString("pl-PL", { maximumFractionDigits: 2 });

  function measured(line) {
    if (!paperScale || line.length < 2 || isSingle()) return "";
    const k = METERS_PER_POINT * paperScale;
    if (isRoomTool()) {
      if (line.length < 3) return "";
      const twice = line.reduce((sum, [x, y], n) => {
        const [nx, ny] = line[(n + 1) % line.length];
        return sum + x * ny - nx * y;
      }, 0);
      return `${formatNumber((Math.abs(twice) / 2) * k * k)} m²`;
    }
    let length = 0;
    for (let n = 1; n < line.length; n++) length += Math.hypot(line[n][0] - line[n - 1][0], line[n][1] - line[n - 1][1]);
    return `${formatNumber(length * k)} m`;
  }

  function setTool(name, { restore = true } = {}) {
    const before = tool;
    tool = name;
    points = [];
    cursor = null;
    for (const button of root.querySelectorAll("[data-narzedzie]")) {
      button.setAttribute("aria-pressed", String(button.dataset.narzedzie === name));
    }
    if (name === "wskaz") {
      delete canvas.dataset.tryb;
      if (restore && before !== "wskaz") choose({ element: selected, issue });
    } else {
      canvas.dataset.tryb = "punkty";
      focusArea = null;
      setChosen(null, null);
      const template = root.querySelector(`[data-panel-narzedzia="${name}"]`);
      details.replaceChildren(template.content.cloneNode(true));
      window.htmx.process(details);
    }
    refreshTool();
    draw();
  }

  function refreshTool() {
    if (tool === "wskaz") return;
    const input = details.querySelector("[name=punkty]");
    if (input) input.value = JSON.stringify(points.map((p) => p.map((v) => Math.round(v * 100) / 100)));
    const warning = details.querySelector("[data-bez-skali]");
    if (warning) warning.hidden = Boolean(paperScale);
    const category = details.querySelector("[data-kategoria]");
    if (category) category.hidden = isRoomTool();
    const hint = details.querySelector("[data-podpowiedz]");
    if (hint) {
      hint.textContent = isSingle()
        ? "Kliknij miejsce na rysunku."
        : isRoomTool()
          ? "Klikaj kolejne narożniki pomieszczenia."
          : "Klikaj kolejne punkty wzdłuż linii.";
    }
    const result = details.querySelector("[data-wynik]");
    if (!result) return;
    if (tool === "notatka") result.textContent = points.length ? "Miejsce wskazane." : "Kliknij miejsce na rysunku.";
    else if (tool === "mierz") {
      result.textContent = measured(points) || (points.length ? "Wskaż kolejny punkt." : "Wskaż pierwszy punkt.");
    } else result.textContent = measured(points) || (points.length ? `Punkty: ${points.length}` : "");
  }

  function addPoint(at) {
    const inPage = [
      Math.min(bounds[2], Math.max(bounds[0], at[0])),
      Math.min(bounds[3], Math.max(bounds[1], at[1])),
    ];
    if (isSingle()) points = [inPage];
    else points.push(inPage);
    cursor = null;
    refreshTool();
    draw();
  }
  function removePoint() {
    points.pop();
    cursor = null;
    refreshTool();
    draw();
  }

  root.querySelector(".rysunki-narzedzia").addEventListener("click", (event) => {
    const button = event.target.closest("[data-narzedzie]");
    if (button) setTool(button.dataset.narzedzie);
  });
  details.addEventListener("click", (event) => {
    if (event.target.closest("[data-cofnij-punkt]")) removePoint();
    if (event.target.closest("[data-zakoncz]")) {
      setTool("wskaz");
      canvas.focus({ preventScroll: true });
    }
  });
  details.addEventListener("change", (event) => {
    if (event.target !== kindField()) return;
    if (isSingle()) points = points.slice(0, 1);
    refreshTool();
    draw();
  });

  // Mysz, palce i klawiatura

  const pointers = new Map();
  let press = null;
  const position = (event) => {
    const area = canvas.getBoundingClientRect();
    return [event.clientX - area.left, event.clientY - area.top];
  };
  function tap(sx, sy, reach) {
    if (tool !== "wskaz") addPoint(toPage(sx, sy));
    else {
      const found = hit(sx, sy, reach);
      if (found.element || found.issue || selected || issue || focusArea) {
        choose(found).then(() => {
          // Na telefonie opis jest pod rysunkiem, więc trzeba go wysunąć zza krawędzi.
          if (!narrow.matches || !(selected || issue)) return;
          details.querySelector("h3")?.scrollIntoView({ block: "nearest", behavior: calm.matches ? "auto" : "smooth" });
        });
      }
    }
  }

  canvas.addEventListener("pointerdown", (event) => {
    if (event.pointerType === "mouse" && event.button > 1) return;
    canvas.setPointerCapture(event.pointerId);
    pointers.set(event.pointerId, position(event));
    press = pointers.size === 1 ? { at: position(event), tap: event.button === 0 } : null;
  });
  canvas.addEventListener("pointermove", (event) => {
    const now = position(event);
    const before = pointers.get(event.pointerId);
    if (!before) {
      if (tool !== "wskaz" && points.length && event.pointerType === "mouse") {
        cursor = toPage(...now);
        draw();
      }
      return;
    }
    if (pointers.size === 1) {
      if (press?.tap && Math.hypot(now[0] - press.at[0], now[1] - press.at[1]) < (event.pointerType === "mouse" ? 5 : 10)) return;
      if (press) press.tap = false;
      canvas.dataset.przesuwa = "";
      pan(now[0] - before[0], now[1] - before[1]);
    } else if (pointers.size === 2) {
      const other = [...pointers].find(([id]) => id !== event.pointerId)[1];
      const spread = (p) => Math.max(10, Math.hypot(p[0] - other[0], p[1] - other[1]));
      const middle = [(now[0] + other[0]) / 2, (now[1] + other[1]) / 2];
      pan((now[0] - before[0]) / 2, (now[1] - before[1]) / 2);
      zoom(spread(now) / spread(before), ...middle);
    }
    pointers.set(event.pointerId, now);
  });
  function release(event) {
    if (!pointers.delete(event.pointerId)) return;
    delete canvas.dataset.przesuwa;
    if (event.type === "pointerup" && press?.tap && !pointers.size) {
      tap(...press.at, event.pointerType === "mouse" ? 8 : 18);
    }
    if (!pointers.size) press = null;
  }
  canvas.addEventListener("pointerup", release);
  canvas.addEventListener("pointercancel", release);
  canvas.addEventListener("wheel", (event) => {
    event.preventDefault();
    const lines = event.deltaMode === 1 ? 30 : 1;
    const speed = event.ctrlKey ? 0.01 : 0.0015; // Szczypanie gładzika ma małe kroki.
    zoom(Math.exp(-Math.max(-300, Math.min(300, event.deltaY * lines)) * speed), ...position(event));
  }, { passive: false });

  const STEP = 60;
  const keys = {
    ArrowLeft: () => pan(STEP, 0),
    ArrowRight: () => pan(-STEP, 0),
    ArrowUp: () => pan(0, STEP),
    ArrowDown: () => pan(0, -STEP),
    "+": () => zoom(1.4),
    "=": () => zoom(1.4),
    "-": () => zoom(1 / 1.4),
    0: showWhole,
    Enter: () => tap(size.width / 2, size.height / 2, 14),
    " ": () => tap(size.width / 2, size.height / 2, 14),
    Backspace: () => tool !== "wskaz" && removePoint(),
  };
  canvas.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey || !Object.hasOwn(keys, event.key)) return;
    event.preventDefault();
    keys[event.key]();
  });
  root.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (tool !== "wskaz") setTool("wskaz");
    else if (selected || issue || focusArea) choose({});
    else return;
    canvas.focus({ preventScroll: true });
  });
  canvas.addEventListener("focus", draw);
  canvas.addEventListener("blur", draw);
  root.querySelector(".rysunki-powiekszenie").addEventListener("click", (event) => {
    const button = event.target.closest("[data-powieksz]");
    if (button) zoom(Number(button.dataset.powieksz));
    if (event.target.closest("[data-calosc]")) {
      focusArea = null;
      moved = false;
      showWhole();
    }
  });

  // Start

  new ResizeObserver(([entry]) => {
    const { width, height } = entry.contentRect;
    size = { width, height, ratio: Math.min(2, window.devicePixelRatio || 1) };
    canvas.width = Math.round(width * size.ratio);
    canvas.height = Math.round(height * size.ratio);
    if (ready && !moved && !focusArea) showWhole();
    paint(performance.now());
  }).observe(canvas);

  addEventListener("pagehide", () => {
    if (ready) remember(sessionStorage, viewKey, [view.x, view.y, view.scale]);
  });

  root.querySelector("[data-dane]").addEventListener("htmx:afterRequest", ({ detail }) => {
    if (detail.successful) loadData(JSON.parse(detail.xhr.responseText));
  });
  loadPage();
}
