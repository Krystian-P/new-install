// Wspólne zachowanie: motyw, panel boczny, okna i komunikaty z „Cofnij”.

const root = document.documentElement;
const panel = document.getElementById("panel");
const panelContent = document.getElementById("panel-tresc");
const toasts = document.getElementById("komunikaty");

// Motyw
const systemDark = matchMedia("(prefers-color-scheme: dark)");
const isDark = () => (root.dataset.motyw ? root.dataset.motyw === "ciemny" : systemDark.matches);
for (const button of document.querySelectorAll("[data-theme]")) {
  // Słowo „motyw” znika na wąskim ekranie, ale czytnik ekranu nadal je podaje.
  const label = () => {
    const name = isDark() ? "Jasny" : "Ciemny";
    button.innerHTML = `${name}<span class="wide">&nbsp;motyw</span>`;
    button.setAttribute("aria-label", `${name} motyw`);
  };
  label();
  button.hidden = false;
  systemDark.addEventListener("change", label);
  button.addEventListener("click", () => {
    root.dataset.motyw = isDark() ? "jasny" : "ciemny";
    try {
      localStorage.setItem("motyw", root.dataset.motyw);
    } catch {
      // Bez pamięci przeglądarki motyw działa do odświeżenia strony.
    }
    label();
  });
}

// Panel boczny
function openPanel(url) {
  panelContent.innerHTML = "<p>Wczytuję…</p>";
  if (!panel.open) panel.showModal();
  return window.htmx.ajax("GET", url, { target: "#panel-tresc", swap: "innerHTML" });
}

document.addEventListener("click", (event) => {
  const plain = !(event.ctrlKey || event.metaKey || event.shiftKey || event.altKey);
  const link = event.target.closest("a[data-panel]");
  if (link && plain && window.htmx) {
    event.preventDefault();
    openPanel(link.href);
    return;
  }
  const opener = event.target.closest("[data-open]");
  if (opener) document.getElementById(opener.dataset.open)?.showModal();
  if (event.target.closest("[data-close]")) event.target.closest("dialog")?.close();
});

// Otwarte okno blokuje resztę strony, więc komunikat musi być w jego środku.
function placeToasts() {
  const open = [...document.querySelectorAll("dialog[open]")].at(-1);
  (open ?? document.body).append(toasts);
}
document.addEventListener("close", placeToasts, true);

// Komunikaty
function here() {
  const url = new URL(location.href);
  url.searchParams.delete("zmiana");
  return url.pathname + url.search;
}

function toast(text, { undo, error = false } = {}) {
  const box = document.createElement("div");
  box.className = error ? "toast error" : "toast";
  const message = document.createElement("p");
  message.textContent = text;
  box.append(message);
  if (undo) {
    const form = document.createElement("form");
    form.method = "post";
    form.action = `/cofnij/${undo}`;
    const back = Object.assign(document.createElement("input"), { type: "hidden", name: "back", value: here() });
    const button = Object.assign(document.createElement("button"), { className: "button secondary", textContent: "Cofnij" });
    form.append(back, button);
    box.append(form);
  }
  placeToasts();
  toasts.replaceChildren(box);
  dismissible(box);
}

function dismissible(box) {
  const button = Object.assign(document.createElement("button"), { type: "button", className: "button quiet", textContent: "Ukryj" });
  button.addEventListener("click", () => box.remove());
  box.append(button);
}
for (const box of toasts.children) dismissible(box);
if (new URLSearchParams(location.search).has("zmiana")) history.replaceState(history.state, "", here() + location.hash);

// Serwer zapisał zmianę. Fragmenty z hx-trigger="zmiana from:body" odświeżą się same,
// a strona bez takich fragmentów wczytuje się od nowa, żeby nie pokazywać starych danych.
document.body.addEventListener("zmiana", ({ detail }) => {
  if (document.querySelector('[hx-trigger*="zmiana"]')) {
    toast(detail.opis, { undo: detail.id });
    return;
  }
  const url = new URL(here(), location.origin);
  url.searchParams.set("zmiana", detail.id);
  location.assign(url);
});

// Ekran pokazuje własny komunikat: document.dispatchEvent(new CustomEvent("komunikat", { detail: "…" }))
document.addEventListener("komunikat", ({ detail }) => toast(detail));

// Błędy
document.body.addEventListener("blad", ({ detail }) => toast(detail.value, { error: true }));
function failed(event) {
  if (event.detail.xhr?.getResponseHeader("HX-Trigger") || event.detail.xhr?.getResponseHeader("HX-Redirect")) return;
  const text = "Nie udało się połączyć z programem. Spróbuj ponownie za chwilę.";
  if (event.detail.target === panelContent) panelContent.textContent = text;
  else toast(text, { error: true });
}
document.body.addEventListener("htmx:responseError", failed);
document.body.addEventListener("htmx:sendError", failed);

document.querySelector(".tabs [aria-current]")?.scrollIntoView({ block: "nearest", inline: "center" });
