// Zaznacza jednego wykonawcę we wszystkich częściach kategorii.
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-zakres]");
  if (!button) return;
  for (const input of button.closest("fieldset").querySelectorAll("input[type=radio]")) {
    if (input.value === button.dataset.zakres) input.checked = true;
  }
});

// Po zapisie panel się zamyka, żeby nie pokazywał skutków, które już zaszły.
document.body.addEventListener("zmiana", () => {
  const panel = document.getElementById("panel");
  if (panel?.querySelector(".zakres")) panel.close();
});
