// Po podmianie treści wciśnięty przycisk może zniknąć. Bez tego klawiatura
// i czytnik ekranu zaczynałyby od początku strony.
document.body.addEventListener("htmx:afterSettle", ({ target }) => {
  if (target.id !== "dobor") return;
  const active = document.activeElement;
  if (active && active !== document.body && active.tagName !== "DIALOG") return;
  target.querySelector("#dobor-wybrany, #dobor-wynik")?.focus();
});
