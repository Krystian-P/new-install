// Po zapisie rdzeń zwykle wczytuje stronę od nowa i panel znika. Na ekranie, który
// odświeża tylko swoje fragmenty, panel zostałby otwarty ze starymi danymi.
document.body.addEventListener("zmiana", () => {
  const panel = document.getElementById("panel");
  if (panel.querySelector("[data-klienci]") && document.querySelector('[hx-trigger*="zmiana"]')) panel.close();
});
