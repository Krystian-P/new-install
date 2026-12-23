document.addEventListener("click", (event) => {
  if (!event.target.closest("[data-klocki-komunikat]")) return;
  const text = "Zmieniono ilość rury na 250 m. To tylko przykład.";
  document.dispatchEvent(new CustomEvent("komunikat", { detail: text }));
});
