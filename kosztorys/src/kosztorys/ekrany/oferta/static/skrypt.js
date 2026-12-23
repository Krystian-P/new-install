// Ostrzega, zanim niezapisane ceny przepadną po wyjściu albo zapisie innej części strony.
const form = document.querySelector("[data-oferta-ceny]");
if (form) {
  let unsaved = false;
  form.addEventListener("input", () => (unsaved = true));
  form.addEventListener("submit", () => (unsaved = false));
  addEventListener("beforeunload", (event) => {
    if (unsaved) event.preventDefault();
  });
}
