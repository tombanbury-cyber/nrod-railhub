// Loaded in <head> without defer so the saved theme applies before first paint.
(() => {
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)");
  let saved = null;
  try { saved = localStorage.getItem("theme"); } catch { /* storage blocked: follow the system */ }

  function apply() {
    root.classList.toggle("dark", saved ? saved === "dark" : system.matches);
    document.dispatchEvent(new Event("themechange"));
  }
  apply();
  system.addEventListener("change", apply);

  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-theme-toggle]")) {
      saved = root.classList.contains("dark") ? "light" : "dark";
      try { localStorage.setItem("theme", saved); } catch { /* not remembered */ }
      apply();
      return;
    }
    const menu = document.querySelector("[data-menu-toggle]");
    if (!menu) return;
    const open = event.target.closest("[data-menu-toggle]")
      ? !root.classList.contains("menu-open")
      : root.classList.contains("menu-open") && Boolean(event.target.closest(".sidebar"));
    root.classList.toggle("menu-open", open);
    menu.setAttribute("aria-expanded", String(open));
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !root.classList.contains("menu-open")) return;
    root.classList.remove("menu-open");
    const menu = document.querySelector("[data-menu-toggle]");
    menu?.setAttribute("aria-expanded", "false");
    menu?.focus();
  });
})();
