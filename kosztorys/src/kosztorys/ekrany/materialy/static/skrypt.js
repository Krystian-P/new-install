// Tabela materiałów: edycja z klawiatury, zaznaczanie, filtry, cofanie i ponawianie.

const root = document.getElementById("materialy");
const list = document.getElementById("materialy-lista");
const $ = (name) => document.getElementById(`materialy-${name}`);
if (root) start();

function start() {
  const base = root.dataset.adres;
  const announce = (name, detail) => document.body.dispatchEvent(new CustomEvent(name, { detail }));
  const fail = (text) => announce("blad", { value: text });
  const say = (text) => document.dispatchEvent(new CustomEvent("komunikat", { detail: text }));

  // Zapisy idą po kolei, żeby starsza odpowiedź nie przykryła nowszej.
  let last = Promise.resolve();
  const queue = (job) => (last = last.then(job).catch((error) => {
    console.error(error);
    fail("Nie udało się połączyć z programem. Spróbuj ponownie za chwilę.");
  }));

  // Zwraca odpowiedź albo null, gdy program odmówił i pokazano dlaczego.
  async function send(url, fields) {
    const response = await fetch(url, {
      method: fields ? "POST" : "GET",
      headers: { "HX-Request": "true" },
      body: fields && new URLSearchParams(fields),
    });
    const redirect = response.headers.get("HX-Redirect");
    if (redirect) location.assign(redirect);
    if (response.ok) return response;
    const { blad } = JSON.parse(response.headers.get("HX-Trigger") ?? "{}");
    if (!redirect) fail(blad ?? "Nie udało się tego zapisać. Odśwież stronę i spróbuj ponownie.");
    return null;
  }
  const change = (response) => JSON.parse(response.headers.get("HX-Trigger") ?? "{}").zmiana;

  // Formularz dodawania i poprawiania opisu. Jest też na pustej stronie.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form.matches("[data-materialy-formularz]")) return;
    event.preventDefault();
    const button = form.querySelector("button:not([type=button])");
    if (button.disabled) return;
    button.disabled = true;
    queue(async () => {
      const response = await send(form.action, new FormData(form));
      if (!response) return;
      const added = response.headers.get("X-Pozycja");
      const dialog = form.closest("dialog");
      if (dialog) {
        dialog.close();
        form.reset();
      }
      if (!list) {
        location.assign(`${base}?pozycja=${added}&zmiana=${change(response).id}`);
        return;
      }
      announce("zmiana", { ...change(response), wlasna: true });
      await refresh();
      if (added) reveal(added);
    }).finally(() => (button.disabled = false));
  });
  if (!list) return;

  // Wiersze
  const table = list.querySelector("table");
  const bodies = () => [...table.tBodies];
  const isGroup = (body) => body.classList.contains("materialy-grupa");
  const rows = () => bodies().filter((body) => !isGroup(body));
  const visible = () => rows().filter((body) => !body.hidden);
  const find = (id) => bodies().find((body) => body.dataset.id === id);
  const cell = (body, column) => body?.rows[0].querySelector(`[data-kol="${column}"]`);
  const box = (body) => cell(body, "wybor");
  const dirty = (input) => input.value !== input.defaultValue;

  const served = new WeakMap(); // wiersz w postaci, w jakiej przyszedł z serwera
  for (const body of bodies()) served.set(body, body.rows[0].outerHTML);

  // Podmienia wiersz, ale zostawia zaznaczenie, miejsce kursora i to, co właśnie jest pisane.
  function replaceRow(body, fresh) {
    const html = fresh.rows[0].outerHTML;
    if (served.get(body) === html) return;
    served.set(body, html);
    const old = body.rows[0];
    const row = fresh.rows[0];
    const active = old.contains(document.activeElement) ? document.activeElement : null;
    const range = active?.matches("[type=text]") ? [active.selectionStart, active.selectionEnd] : null;
    for (const input of old.querySelectorAll("input[type=text]")) {
      const next = row.querySelector(`[data-kol="${input.dataset.kol}"]`);
      if (dirty(input) && input.value !== input.dataset.wyslane) next.value = input.value;
    }
    if (!isGroup(body)) {
      row.querySelector("[data-kol=wybor]").checked = box(body).checked;
      row.querySelector("[data-kol=nazwa]").setAttribute("aria-expanded", String(body.rows.length > 1));
    }
    old.replaceWith(row);
    if (active) {
      const target = cell(body, active.dataset.kol ?? "ilosc");
      target?.focus({ preventScroll: true });
      if (range && target) target.setSelectionRange(...range);
    }
    if (body.rows.length > 1) loadDetails(body);
  }

  const parse = async (response) =>
    new DOMParser().parseFromString(await response.text(), "text/html").querySelector("table");

  // Wczytuje całą listę i zmienia tylko to, co się różni.
  async function refresh() {
    const response = await send(`${base}/lista?grupa=${root.dataset.grupa}`);
    if (!response) return;
    const fresh = await parse(response);
    if (!fresh.tBodies.length) {
      location.assign(base);
      return;
    }
    const known = new Map(bodies().map((body) => [body.dataset.id, body]));
    let previous = table.tHead;
    for (const body of [...fresh.tBodies]) {
      let current = known.get(body.dataset.id);
      if (current) {
        known.delete(body.dataset.id);
        replaceRow(current, body);
      } else {
        current = body;
        served.set(body, body.rows[0].outerHTML);
      }
      if (previous.nextElementSibling !== current) {
        const active = current.contains(document.activeElement) ? document.activeElement : null;
        previous.after(current);
        active?.focus({ preventScroll: true });
      }
      previous = current;
    }
    for (const gone of known.values()) gone.remove();
    summarize();
  }

  // Szczegóły pod wierszem
  async function loadDetails(body) {
    const url = `${base}/szczegoly?pozycja=${encodeURIComponent(body.dataset.id)}`;
    const response = await send(url).catch(() => null);
    const target = body.rows[1]?.cells[0];
    if (!target) return;
    if (response) target.innerHTML = await response.text();
    else target.textContent = "Nie udało się wczytać szczegółów. Zwiń wiersz i spróbuj ponownie.";
  }

  function toggle(body, open = body.rows.length === 1) {
    if (open === body.rows.length > 1) return;
    cell(body, "nazwa").setAttribute("aria-expanded", String(open));
    if (!open) {
      body.rows[1].remove();
      return;
    }
    const row = body.insertRow();
    row.className = "materialy-szczegoly";
    row.setAttribute("role", "row");
    const inside = row.insertCell();
    inside.setAttribute("role", "cell");
    inside.colSpan = 7;
    inside.textContent = "Wczytuję…";
    loadDetails(body);
  }

  function reveal(id) {
    const body = find(id);
    if (!body) return;
    body.hidden = false;
    summarize();
    toggle(body, true);
    body.classList.add("materialy-wskazana");
    cell(body, "nazwa").focus({ preventScroll: true });
    body.scrollIntoView({ block: "center" });
  }

  // Zapis ilości i zapasu
  function apply(ids, field, value, failed = () => {}) {
    return queue(async () => {
      const response = await send(`${base}/zmien`, { ids: ids.join(" "), pole: field, wartosc: value });
      if (!response) return failed();
      for (const fresh of [...(await parse(response)).tBodies]) {
        const body = find(fresh.dataset.id);
        if (body) replaceRow(body, fresh);
      }
      const made = change(response);
      if (made) announce("zmiana", { ...made, wlasna: true });
      else if (ids.length > 1) say("Nic się nie zmieniło.");
    });
  }

  function save(input) {
    const value = input.value;
    if (!dirty(input)) {
      input.removeAttribute("aria-invalid");
      delete input.dataset.wyslane;
      return;
    }
    if (input.dataset.wyslane === value) return;
    input.dataset.wyslane = value;
    input.removeAttribute("aria-invalid");
    apply([input.closest("tbody").dataset.id], input.dataset.kol, value, () => {
      delete input.dataset.wyslane;
      input.setAttribute("aria-invalid", "true");
    }).then(() => {
      // Serwer uznał wartość za taką samą, na przykład „5,0” zamiast „5”.
      if (input.isConnected && input.dataset.wyslane === input.value) {
        input.value = input.defaultValue;
        delete input.dataset.wyslane;
      }
    });
  }

  table.addEventListener("change", (event) => {
    const input = event.target;
    if (input.dataset.kol === "wybor") summarize();
    else if (input.dataset.kol) save(input);
  });

  // Klawiatura
  function neighbour(body, step) {
    const way = step > 0 ? "nextElementSibling" : "previousElementSibling";
    let next = body[way];
    while (next && (next.hidden || next.tagName !== "TBODY" || isGroup(next))) next = next[way];
    return next;
  }

  table.addEventListener("keydown", (event) => {
    const { key, target } = event;
    const column = target.dataset.kol;
    if (!column || event.ctrlKey || event.metaKey || event.altKey) return;
    const body = target.closest("tbody");
    const typing = target.type === "text";
    if (key === "Escape" && typing) {
      target.value = target.defaultValue;
      target.removeAttribute("aria-invalid");
      target.select();
      return;
    }
    if (key === "Enter" && column === "wybor") {
      event.preventDefault();
      if (!target.checked) {
        target.checked = true;
        summarize();
      }
      returnTo = body;
      $("dzialanie").focus();
      return;
    }
    const step = { ArrowDown: 1, ArrowUp: -1 }[key] ?? (key === "Enter" && typing ? (event.shiftKey ? -1 : 1) : 0);
    if (!step) return;
    event.preventDefault();
    if (typing) save(target);
    const next = neighbour(body, step);
    if (!next) return;
    if (column === "wybor" && event.shiftKey) {
      box(body).checked = box(next).checked = true;
      summarize();
    }
    const input = cell(next, column);
    input.focus();
    if (typing) input.select();
  });
  table.addEventListener("focusin", ({ target }) => {
    if (target.type === "text" && !dirty(target)) target.select();
  });

  // Zaznaczanie
  let anchor = null;
  let returnTo = null;
  const chosen = () => rows().filter((body) => box(body).checked);

  table.addEventListener("click", (event) => {
    const body = event.target.closest("tbody");
    if (!body) return;
    const id = body.dataset.id;
    if (event.target.dataset.kol === "nazwa") toggle(body);
    if (event.target.closest("[data-przywroc]")) apply([id], "przywroc", "");
    if (event.target.closest("[data-usun]")) remove([id]);
    if (event.target.dataset.kol === "wybor") {
      if (event.shiftKey && anchor?.isConnected) {
        const all = visible();
        const [from, to] = [all.indexOf(anchor), all.indexOf(body)].sort((a, b) => a - b);
        if (from >= 0) for (const one of all.slice(from, to + 1)) box(one).checked = event.target.checked;
        summarize();
      }
      anchor = body;
    }
  });

  function remove(ids) {
    const following = neighbour(find(ids.at(-1)), 1) ?? neighbour(find(ids[0]), -1);
    return queue(async () => {
      const response = await send(`${base}/usun`, { ids: ids.join(" ") });
      if (!response) return;
      announce("zmiana", { ...change(response), wlasna: true });
      await refresh();
      if (following?.isConnected) cell(following, "nazwa").focus();
    });
  }

  $("wszystkie").addEventListener("change", ({ target }) => {
    for (const body of visible()) box(body).checked = target.checked;
    summarize();
  });
  $("odznacz").addEventListener("click", clear);
  function clear() {
    for (const body of chosen()) box(body).checked = false;
    summarize();
    const target = returnTo?.isConnected && !returnTo.hidden ? box(returnTo) : $("wszystkie");
    target.focus();
  }
  const needsValue = () => !["przywroc", "usun"].includes($("dzialanie").value);
  $("dzialanie").addEventListener("change", () => ($("wartosc").hidden = !needsValue()));
  $("zbiorcze").addEventListener("keydown", (event) => {
    if (event.key === "Escape") clear();
  });
  $("zbiorcze").addEventListener("submit", (event) => {
    event.preventDefault();
    const ids = chosen().map((body) => body.dataset.id);
    const action = $("dzialanie").value;
    if (!ids.length) return;
    if (action === "usun") {
      remove(ids);
      return;
    }
    const value = needsValue() ? $("wartosc").value : "";
    // Puste pole w jednym wierszu przywraca, ale przy wielu łatwo o pomyłkę.
    if (action === "ilosc" && !value.trim()) {
      fail("Wpisz ilość dla zaznaczonych pozycji.");
      $("wartosc").focus();
      return;
    }
    apply(ids, action, value);
  });

  // Szukanie i filtr
  const plain = (text) => text.toLowerCase().replaceAll("ł", "l").normalize("NFD").replace(/\p{M}/gu, "");

  function filter() {
    const words = plain($("szukaj").value).split(/\s+/).filter(Boolean);
    const only = $("pokaz").value;
    for (const body of rows()) {
      const { tekst, cechy } = body.rows[0].dataset;
      const text = plain(tekst);
      body.hidden = !(words.every((word) => text.includes(word)) && (!only || cechy.split(" ").includes(only)));
      if (body.hidden) box(body).checked = false; // zmiana wielu nie może objąć tego, czego nie widać
    }
    summarize();
    const url = new URL(location.href);
    for (const [name, value] of [["szukaj", $("szukaj").value], ["pokaz", only]]) {
      if (value) url.searchParams.set(name, value);
      else url.searchParams.delete(name);
      for (const link of root.querySelectorAll(".materialy-grupy a")) {
        const target = new URL(link.href);
        target.searchParams.set(name, value);
        link.href = target;
      }
    }
    url.searchParams.delete("pozycja");
    history.replaceState(history.state, "", url);
  }

  function summarize() {
    let group = null;
    let any = false;
    for (const body of bodies()) {
      if (isGroup(body)) {
        if (group) group.hidden = !any;
        [group, any] = [body, false];
      } else any ||= !body.hidden;
    }
    if (group) group.hidden = !any;
    const [all, seen, marked] = [rows().length, visible().length, chosen().length];
    $("licznik").textContent = seen === all ? `Pozycji: ${all}` : `Pokazano ${seen} z ${all}`;
    $("nic").hidden = seen > 0;
    table.hidden = seen === 0;
    $("zbiorcze").hidden = !marked;
    $("zaznaczono").textContent = `Zaznaczono: ${marked}`;
    $("wszystkie").checked = marked > 0 && marked === seen;
    $("wszystkie").indeterminate = marked > 0 && marked < seen;
  }
  $("szukaj").addEventListener("input", filter);
  $("pokaz").addEventListener("change", filter);

  // Cofanie i ponawianie. Cofnięcie też jest zmianą, więc ponowienie to cofnięcie cofnięcia.
  const memory = `materialy-cofanie-${base}`;
  let steps = { undo: [], redo: [] };
  try {
    steps = JSON.parse(sessionStorage.getItem(memory)) ?? steps;
  } catch {
    // Bez pamięci przeglądarki cofanie działa do odświeżenia strony.
  }
  function remember() {
    steps.undo.splice(0, steps.undo.length - 100);
    try {
      sessionStorage.setItem(memory, JSON.stringify(steps));
    } catch {
      // Jak wyżej.
    }
    $("cofnij").disabled = !steps.undo.length;
    $("ponow").disabled = !steps.redo.length;
  }

  function travel(from, to) {
    queue(async () => {
      const id = steps[from].pop();
      if (id === undefined) return;
      const response = await send(`/cofnij/${id}`, {});
      remember();
      if (!response) return;
      const made = change(response);
      steps[to].push(made.id);
      remember();
      const [, prefix, what] = made.opis.match(/^((?:Cofnięto: )*)(.*)$/s);
      const undone = (prefix.length / "Cofnięto: ".length) % 2;
      announce("zmiana", { id: made.id, opis: `${undone ? "Cofnięto" : "Ponowiono"}: ${what}`, wlasna: true, krok: true });
      await refresh();
    });
  }
  const undo = () => travel("undo", "redo");
  const redo = () => travel("redo", "undo");
  $("cofnij").addEventListener("click", undo);
  $("ponow").addEventListener("click", redo);

  document.body.addEventListener("zmiana", ({ detail }) => {
    if (!detail.krok) {
      steps.undo.push(detail.id);
      steps.redo = [];
      remember();
    }
    if (!detail.wlasna) queue(refresh); // zapis z panelu innego ekranu
  });

  // „Cofnij” w komunikacie działa bez przeładowania, gdy dotyczy ostatniego kroku.
  document.addEventListener("submit", (event) => {
    const id = Number(new URL(event.target.action || location.href).pathname.match(/^\/cofnij\/(\d+)$/)?.[1]);
    const step = id === steps.undo.at(-1) ? undo : id === steps.redo.at(-1) ? redo : null;
    if (!id || !step) return;
    event.preventDefault();
    event.target.closest(".toast")?.remove();
    step();
  });

  document.addEventListener("keydown", (event) => {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || document.querySelector("dialog[open]")) return;
    const key = event.key.toLowerCase();
    if (key !== "z" && key !== "y") return;
    const field = event.target.closest?.("input:not([type=checkbox]), textarea");
    // W polu, w którym coś się pisze, przeglądarka cofa litery.
    if (field && (dirty(field) || !field.dataset.kol)) return;
    event.preventDefault();
    if (key === "y" || event.shiftKey) redo();
    else undo();
  });

  $("drukuj").addEventListener("click", () => print());
  addEventListener("beforeunload", (event) => {
    if (table.querySelector("[data-wyslane]")) event.preventDefault();
  });

  remember();
  if ($("szukaj").value || $("pokaz").value) filter();
  else summarize();
  if (root.dataset.pozycja) reveal(root.dataset.pozycja);
}
