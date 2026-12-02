// Motion layer: scroll reveal, headline split, hero chat demo, count-up, card spotlight, magnetic buttons, ripple.
// Pure progressive enhancement: without JS (or with reduced motion) the page renders fully and statically.
(() => {
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const fine = matchMedia("(pointer: fine)").matches;
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];

  // nav state + scroll progress
  const nav = document.querySelector(".nav");
  const bar = document.createElement("div"); bar.className = "progress"; document.body.appendChild(bar);
  const onScroll = () => {
    const h = document.documentElement; const max = h.scrollHeight - h.clientHeight;
    bar.style.setProperty("--p", max > 0 ? h.scrollTop / max : 0);
    nav && nav.classList.toggle("scrolled", h.scrollTop > 8);
  };
  addEventListener("scroll", onScroll, { passive: true }); onScroll();

  // arrows on primary call-to-action links
  $$(".btn-primary.btn-lg, .price .btn, .cta .btn").forEach(b => {
    if (!b.querySelector(".arr") && !/[→✓]/.test(b.textContent)) b.insertAdjacentHTML("beforeend", '<span class="arr" aria-hidden="true">→</span>');
  });
  const heroBtn = document.querySelector(".hero-cta .btn-primary"); heroBtn && heroBtn.classList.add("btn-pulse");

  // ripple
  document.addEventListener("pointerdown", e => {
    const b = e.target.closest(".btn"); if (!b || reduce) return;
    const r = b.getBoundingClientRect(), s = Math.max(r.width, r.height), el = document.createElement("span");
    el.className = "ripple"; el.style.cssText = `width:${s}px;height:${s}px;left:${e.clientX - r.left - s / 2}px;top:${e.clientY - r.top - s / 2}px`;
    b.appendChild(el); setTimeout(() => el.remove(), 650);
  });

  // language menu: close when clicking elsewhere or pressing Escape
  const langMenu = document.querySelector(".lang-menu");
  if (langMenu) {
    document.addEventListener("click", e => { if (!langMenu.contains(e.target)) langMenu.open = false; });
    document.addEventListener("keydown", e => { if (e.key === "Escape") langMenu.open = false; });
  }

  // menu: highlight the section currently on screen
  const navLinks = $$(".nav-pill a[href^='/#']");
  if (navLinks.length && location.pathname === "/") {
    const byId = Object.fromEntries(navLinks.map(a => [a.getAttribute("href").slice(2), a]));
    const spy = new IntersectionObserver(entries => entries.forEach(en => {
      if (!en.isIntersecting) return;
      navLinks.forEach(a => a.classList.remove("active"));
      byId[en.target.id] && byId[en.target.id].classList.add("active");
    }), { rootMargin: "-45% 0px -50% 0px" });
    Object.keys(byId).forEach(id => { const s = document.getElementById(id); s && spy.observe(s); });
  }

  // currency switch ($ / so'm / tenge), remembered per visitor
  const setCur = cur => {
    $$(".price-v").forEach(p => { if (p.dataset[cur]) p.textContent = p.dataset[cur]; });
    $$(".cur-switch button").forEach(b => b.classList.toggle("on", b.dataset.cur === cur));
    try { localStorage.setItem("cur", cur); } catch (e) {}
  };
  if ($$(".cur-switch").length) {
    let saved = null; try { saved = localStorage.getItem("cur"); } catch (e) {}
    if (saved) setCur(saved);
    document.addEventListener("click", e => { const b = e.target.closest(".cur-switch button"); if (b) setCur(b.dataset.cur); });
  }

  if (reduce) return;

  // headline: split into words that rise in
  const h1 = document.querySelector(".stage:not(.ix) h1, .hero h1");
  if (h1) {
    let i = 0;
    const walk = node => [...node.childNodes].forEach(n => {
      if (n.nodeType === 3) {
        const frag = document.createDocumentFragment();
        n.textContent.split(/(\s+)/).forEach(part => {
          if (!part) return;
          if (/^\s+$/.test(part)) { frag.appendChild(document.createTextNode(part)); return; }
          const w = document.createElement("span"); w.className = "w"; w.style.setProperty("--i", i++); w.textContent = part; frag.appendChild(w);
        });
        n.replaceWith(frag);
      } else if (n.nodeType === 1 && n.tagName !== "BR") walk(n);
    });
    walk(h1); h1.classList.add("split");
  }

  // scroll reveal: sections' children and grid cards, staggered
  const targets = [];
  $$("main > section").forEach(sec => {
    if (sec.classList.contains("hero") || sec.classList.contains("stage")) return;
    [...sec.children].forEach((el, k) => {
      if (el.matches(".grid-2, .grid-3, .grid-4, .faq")) [...el.children].forEach((c, j) => { c.style.setProperty("--d", j); targets.push(c); });
      else { el.style.setProperty("--d", Math.min(k, 3)); targets.push(el); }
    });
  });
  $$(".stats > div").forEach((el, j) => { el.style.setProperty("--d", j); targets.push(el); });
  targets.forEach(el => el.classList.add("reveal"));
  const io = new IntersectionObserver(entries => entries.forEach(en => {
    if (!en.isIntersecting) return;
    en.target.classList.add("seen"); io.unobserve(en.target);
    $$("[data-count]", en.target).forEach(countUp);
    if (en.target.matches("[data-count]")) countUp(en.target);
  }), { threshold: .15, rootMargin: "0px 0px -40px 0px" });
  targets.forEach(el => io.observe(el));
  const cmp = document.querySelector(".compare");
  if (cmp) new IntersectionObserver((e, o) => { if (e[0].isIntersecting) { cmp.classList.add("seen"); o.disconnect(); } }, { threshold: .3 }).observe(cmp);

  // count-up numbers ("10", "24/7" stays, "$1500")
  $$(".stats b, .stat-card b, .compare-row.total .money").forEach(b => {
    const m = b.textContent.trim().match(/^(\D*)(\d+)(\D*)$/); if (!m) return;
    b.dataset.count = m[2]; b.dataset.pre = m[1]; b.dataset.post = m[3]; b.textContent = m[1] + "0" + m[3];
    if (!b.closest(".reveal")) io.observe(b);
  });
  function countUp(b) {
    if (b.dataset.done) return; b.dataset.done = 1;
    const end = +b.dataset.count, t0 = performance.now(), dur = 1200;
    const step = t => { const p = Math.min(1, (t - t0) / dur), v = Math.round(end * (1 - Math.pow(1 - p, 3)));
      b.textContent = b.dataset.pre + v + b.dataset.post; if (p < 1) requestAnimationFrame(step); };
    requestAnimationFrame(step);
  }

  // hero chat demo: user message types itself, AI "thinks", picks pop in one by one; loops gently
  const chat = document.querySelector(".chat");
  if (chat) {
    const me = chat.querySelector(".msg.me"), ai = chat.querySelector(".msg.ai");
    const text = me.querySelector("p"), full = text.textContent;
    const aiIntro = ai.querySelector("p"), picks = $$(".pick", ai), cta = ai.querySelector(".btn");
    const wait = ms => new Promise(r => setTimeout(r, ms));
    const play = async () => {
      [me, ai, ...picks, cta].forEach(el => el && el.classList.remove("in"));
      text.textContent = ""; text.classList.add("caret"); await wait(400);
      me.classList.add("in");
      for (let i = 0; i <= full.length; i += 2) { text.textContent = full.slice(0, i); await wait(18); }
      text.textContent = full; text.classList.remove("caret"); await wait(500);
      const intro = aiIntro.innerHTML; aiIntro.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>';
      ai.classList.add("in"); await wait(1100); aiIntro.innerHTML = intro;
      for (const p of picks) { await wait(380); p.classList.add("in"); }
      await wait(400); cta && cta.classList.add("in");
    };
    let started = false;
    new IntersectionObserver(async e => {
      if (!e[0].isIntersecting || started) return; started = true;
      while (true) { await play(); await wait(7000); if (!document.hasFocus()) await new Promise(r => addEventListener("focus", r, { once: true })); }
    }, { threshold: .35 }).observe(chat);
  }

  if (!fine) return;

  // cursor spotlight on cards
  document.addEventListener("pointermove", e => {
    const c = e.target.closest(".card"); if (!c) return;
    const r = c.getBoundingClientRect();
    c.style.setProperty("--mx", `${e.clientX - r.left}px`); c.style.setProperty("--my", `${e.clientY - r.top}px`);
  }, { passive: true });

  // magnetic big buttons
  $$(".btn-lg").forEach(b => {
    b.addEventListener("pointermove", e => {
      const r = b.getBoundingClientRect(), x = e.clientX - r.left - r.width / 2, y = e.clientY - r.top - r.height / 2;
      b.style.transform = `translate(${x * .18}px, ${y * .3 - 2}px)`;
    });
    b.addEventListener("pointerleave", () => { b.style.transform = ""; });
  });

  // product mock tilts toward the cursor
  const shot = document.querySelector(".hero .shot");
  if (shot) {
    shot.parentElement.addEventListener("pointermove", e => {
      const r = shot.getBoundingClientRect(), x = (e.clientX - r.left) / r.width - .5, y = (e.clientY - r.top) / r.height - .5;
      shot.style.transform = `perspective(1400px) rotateX(${-y * 4}deg) rotateY(${x * 5}deg)`;
    });
    shot.parentElement.addEventListener("pointerleave", () => { shot.style.transform = ""; });
  }
})();
