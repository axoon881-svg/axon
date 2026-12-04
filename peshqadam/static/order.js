(() => {
  const box = document.getElementById("order");
  if (box && box.dataset.status === "pending") {
    const tick = async () => {
      try {
        const r = await fetch(`/api/orders/${box.dataset.token}`, {cache: "no-store"});
        if (r.ok && (await r.json()).status !== "pending") location.reload();
      } catch (_) {}
    };
    setInterval(tick, 4000);
  }
  document.addEventListener("click", async e => {
    const b = e.target.closest("[data-copy]");
    if (!b) return;
    await navigator.clipboard.writeText(b.dataset.copy);
    b.textContent = "Nusxalandi";
  });
})();
