// Theme "Infra": server-grid canvas background with travelling signal pulses, card spotlight, homepage prompt presets.
(() => {
  const canvas = document.getElementById("bg-canvas");
  if (canvas) {
    const ctx = canvas.getContext("2d");
    const CELL = 56, pulses = [], pointer = { x: -999, y: -999, tx: -999, ty: -999 };
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const still = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
    let w = 0, h = 0;
    const resize = () => {
      w = innerWidth; h = innerHeight;
      canvas.width = Math.floor(w * dpr); canvas.height = Math.floor(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (still) draw();
    };
    const spawn = () => {
      const horiz = Math.random() > 0.45;
      pulses.push({
        horiz, x: horiz ? -60 : Math.floor(Math.random() * Math.ceil(w / CELL)) * CELL,
        y: horiz ? Math.floor(Math.random() * Math.ceil(h / CELL)) * CELL : -60,
        speed: 1.4 + Math.random() * 1.6, len: 55 + Math.random() * 70,
        hue: Math.random() > 0.5 ? "129, 140, 248" : "45, 212, 191", alpha: 0.22 + Math.random() * 0.22,
      });
    };
    function draw() {
      ctx.clearRect(0, 0, w, h);
      pointer.x += (pointer.tx - pointer.x) * 0.08; pointer.y += (pointer.ty - pointer.y) * 0.08;
      ctx.strokeStyle = "rgba(255, 255, 255, 0.032)"; ctx.lineWidth = 1; ctx.beginPath();
      for (let x = 0; x <= w; x += CELL) { ctx.moveTo(x + 0.5, 0); ctx.lineTo(x + 0.5, h); }
      for (let y = 0; y <= h; y += CELL) { ctx.moveTo(0, y + 0.5); ctx.lineTo(w, y + 0.5); }
      ctx.stroke();
      for (let x = 0; x <= w; x += CELL) for (let y = 0; y <= h; y += CELL) {
        const d = Math.hypot(x - pointer.x, y - pointer.y);
        if (d < 220) {
          const s = 1 - d / 220;
          ctx.fillStyle = `rgba(129, 140, 248, ${0.08 + s * 0.42})`;
          ctx.beginPath(); ctx.arc(x + 0.5, y + 0.5, 1.3 + s * 1.2, 0, Math.PI * 2); ctx.fill();
        }
      }
      if (still) return;
      for (let i = pulses.length - 1; i >= 0; i--) {
        const p = pulses[i];
        if (p.horiz) p.x += p.speed; else p.y += p.speed;
        const g = p.horiz ? ctx.createLinearGradient(p.x - p.len, p.y, p.x, p.y) : ctx.createLinearGradient(p.x, p.y - p.len, p.x, p.y);
        g.addColorStop(0, `rgba(${p.hue}, 0)`); g.addColorStop(1, `rgba(${p.hue}, ${p.alpha})`);
        ctx.strokeStyle = g; ctx.lineWidth = 1.2; ctx.beginPath();
        if (p.horiz) { ctx.moveTo(p.x - p.len, p.y + 0.5); ctx.lineTo(p.x, p.y + 0.5); }
        else { ctx.moveTo(p.x + 0.5, p.y - p.len); ctx.lineTo(p.x + 0.5, p.y); }
        ctx.stroke();
        if ((p.horiz ? p.x : p.y) - p.len > (p.horiz ? w : h)) pulses.splice(i, 1);
      }
      if (pulses.length < 11 && Math.random() < 0.06) spawn();
      requestAnimationFrame(draw);
    }
    resize(); addEventListener("resize", resize);
    for (let i = 0; i < 9; i++) spawn();
    addEventListener("mousemove", (e) => { pointer.tx = e.clientX; pointer.ty = e.clientY; }, { passive: true });
    draw();
  }

  // cursor spotlight on cards
  addEventListener("mousemove", (e) => {
    const card = e.target.closest && e.target.closest(".card");
    if (!card) return;
    const r = card.getBoundingClientRect();
    card.style.setProperty("--mx", e.clientX - r.left + "px");
    card.style.setProperty("--my", e.clientY - r.top + "px");
  }, { passive: true });

  // homepage: preset chips fill the prompt
  const input = document.getElementById("ix-input");
  document.querySelectorAll("[data-prompt]").forEach((b) => b.addEventListener("click", () => {
    if (!input) return;
    input.value = b.dataset.prompt; input.focus();
  }));
})();
