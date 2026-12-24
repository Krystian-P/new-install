// Sprawy: oznaczenia pozycji i elementów na wszystkich ekranach, licznik i pismo.

// Przyciski „Sprawy” wypisują inne ekrany. Tu dostają liczbę spraw, które czekają na decyzję.
const BUTTON = /^\/inwestycje\/(\d+)\/sprawy\/(pozycja|element)\/([^/]+)$/;
const waiting = new Map();

function load(investment) {
  if (!waiting.has(investment)) {
    const answer = fetch(`/inwestycje/${investment}/sprawy/oznaczenia`, { redirect: "error" })
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null);
    waiting.set(investment, answer);
  }
  return waiting.get(investment);
}

function mark() {
  for (const link of document.querySelectorAll('a[data-panel][href*="/sprawy/"]:not([data-sprawy-stan])')) {
    const match = BUTTON.exec(link.pathname);
    link.dataset.sprawyStan = "";
    if (!match) continue;
    load(match[1]).then((marks) => {
      const count = marks?.[match[2]][decodeURIComponent(match[3])];
      if (!count) return;
      const badge = document.createElement("span");
      badge.className = "badge warning sprawy-znacznik";
      badge.textContent = `${count} do ustalenia`;
      link.append(" ", badge);
    });
  }
}

let planned = false;
new MutationObserver(() => {
  if (planned) return;
  planned = true;
  requestAnimationFrame(() => {
    planned = false;
    mark();
  });
}).observe(document.body, { childList: true, subtree: true });
mark();

document.body.addEventListener("zmiana", () => {
  // Ekran, który odświeża się bez wczytania strony, dostaje nowe liczby.
  waiting.clear();
  for (const link of document.querySelectorAll("a[data-sprawy-stan]")) {
    link.querySelector(".sprawy-znacznik")?.remove();
    delete link.dataset.sprawyStan;
  }
  mark();
  // Po zapisie panel pokazywałby stan sprzed zmiany.
  document.querySelector("#panel[open] [data-sprawy]")?.closest("dialog").close();
});

// Lista: ile spraw trafi do pisma
const counter = document.querySelector("[data-sprawy-licznik]");
if (counter) {
  const empty = counter.textContent;
  const count = () => {
    const chosen = counter.closest("form").querySelectorAll('[name="sprawa"]:checked').length;
    counter.textContent = chosen ? `Zaznaczone sprawy: ${chosen}` : empty;
  };
  counter.closest("form").addEventListener("change", count);
  count();
}

// Pismo
const say = (text) => document.dispatchEvent(new CustomEvent("komunikat", { detail: text }));
document.addEventListener("click", async (event) => {
  if (event.target.closest("[data-sprawy-drukuj]")) window.print();
  if (!event.target.closest("[data-sprawy-kopiuj]")) return;
  try {
    await navigator.clipboard.writeText(document.querySelector(".sprawy-pismo").innerText.trim());
    say("Skopiowano tekst pisma. Wycinków w nim nie ma.");
  } catch {
    say("Przeglądarka nie pozwoliła skopiować. Zaznacz tekst pisma i skopiuj go ręcznie.");
  }
});
