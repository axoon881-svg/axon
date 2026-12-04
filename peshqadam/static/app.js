(() => {
  const PQ = window.PQ;
  let board = PQ.board;
  const $ = (s, el = document) => el.querySelector(s);
  const som = n => Number(n).toLocaleString("ru-RU").replace(/,/g, " ").replace(/ /g, " ");
  const roundUp = n => Math.ceil(n / PQ.step) * PQ.step;
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const PAY_LABEL = {click: "Click orqali to'lash", payme: "Payme orqali to'lash", dev: "Test to'lov"};

  // ------------------------------------------------ prices
  function priceNew(rank) {
    const rows = board.listings;
    if (rank > rows.length) return PQ.min_first;
    return Math.max(PQ.min_first, roundUp(rows[rank - 1].total + PQ.step));
  }
  function priceTopup(listing, rank) {
    const others = board.listings.filter(l => l.id !== listing.id);
    if (rank > others.length) return PQ.min_topup;
    return Math.max(PQ.min_topup, roundUp(others[rank - 1].total + PQ.step - listing.total));
  }

  // ------------------------------------------------ rendering
  function renderFirst() {
    const f = board.listings[0];
    const slot = $("#first-slot");
    slot.innerHTML = f
      ? `<span class="crown" aria-hidden="true">♛</span><p class="first-label">Hozirgi peshqadam</p>
         <a class="first-title" href="/go/${f.id}" target="_blank" rel="nofollow sponsored noopener">${esc(f.title)}</a>
         ${f.tagline ? `<p class="first-tagline">${esc(f.tagline)}</p>` : ""}
         <p class="first-total">${som(f.total)} <small>so'm</small></p><p class="first-host">${esc(f.host)}</p>`
      : `<span class="crown" aria-hidden="true">♛</span><p class="first-label">Bu joy bo'sh</p>
         <p class="first-title">Siz bo'lishingiz mumkin</p><p class="first-tagline">${som(PQ.min_first)} so'mdan</p>`;
    $("#lead").innerHTML = f
      ? `Birinchi o'rinda hozir <b>${esc(f.title)}</b>. Uni joyidan siljitish uchun <b class="gold">${som(board.to_first)} so'm</b> yetarli.`
      : "Ro'yxat hali bo'sh. Kim birinchi to'lasa, uning nomi shu peshtoqda turadi.";
  }
  function render(prevFirstId) {
    renderFirst();
    const s = board.stats;
    $("#stats").innerHTML = `<div><dt>Jami to'landi</dt><dd>${som(s.paid)} so'm</dd></div>
      <div><dt>Ro'yxatda</dt><dd>${s.listings} ta</dd></div><div><dt>Tashriflar</dt><dd>${som(s.visits)}</dd></div>`;
    $("#feed").innerHTML = board.feed.length
      ? board.feed.map(e => `<li><b>${esc(e.title)}</b> ${som(e.amount)} so'm to'ladi${e.rank_after ? ` va ${e.rank_after}-o'ringa chiqdi` : ""}</li>`).join("")
      : "<li>Hali to'lov yo'q. Birinchisi siz bo'ling.</li>";
    $("#rows").innerHTML = board.listings.slice(1).map(l => `<li class="row">
        <span class="rank">${l.rank}</span>
        <div class="who"><a href="/go/${l.id}" target="_blank" rel="nofollow sponsored noopener">${esc(l.title)}</a>
          <span class="tag">${esc(l.tagline)}</span></div>
        <span class="cat">${esc(l.category_name)}</span>
        <span class="sum">${som(l.total)} so'm</span>
        <button class="btn btn-line" data-open="new" data-rank="${l.rank}">Shu o'rinni olish</button></li>`).join("");
    $("#rows-empty").hidden = board.listings.length > 1;
    const first = board.listings[0];
    if (prevFirstId !== undefined && first && first.id !== prevFirstId) {
      const p = $("#peshtoq"); p.classList.remove("flash"); void p.offsetWidth; p.classList.add("flash");
    }
  }

  async function refresh() {
    if (document.hidden) return;
    try {
      const r = await fetch("/api/board", {cache: "no-store"});
      if (!r.ok) return;
      const prev = board.listings[0]?.id;
      board = await r.json();
      render(prev);
    } catch (_) { /* offline for a moment: the next poll catches up */ }
  }
  setInterval(refresh, 10000);
  document.addEventListener("visibilitychange", refresh);

  // ------------------------------------------------ order modal
  const modal = $("#modal"), form = $("#order-form"), err = $("#form-error");
  let mode = "new";

  function setMode(m) {
    mode = m;
    modal.querySelectorAll("[data-tab]").forEach(b => b.setAttribute("aria-selected", String(b.dataset.tab === m)));
    form.querySelector(".only-new").hidden = m !== "new";
    form.querySelector(".only-topup").hidden = m !== "topup";
    if (m === "topup") {
      form.listing_id.innerHTML = board.listings.map(l => `<option value="${l.id}">${l.rank}. ${esc(l.title)} (${som(l.total)} so'm)</option>`).join("")
        || "<option value=''>Hali ro'yxat yo'q</option>";
    }
    fillRanks();
  }

  function currentListing() {
    return board.listings.find(l => String(l.id) === form.listing_id.value);
  }

  function fillRanks(wanted) {
    const opts = [];
    if (mode === "new") {
      for (let k = 1; k <= board.listings.length + 1; k++) opts.push([k, priceNew(k)]);
    } else {
      const l = currentListing();
      if (l) for (let k = 1; k < l.rank; k++) opts.push([k, priceTopup(l, k)]);
      opts.push(["", PQ.min_topup]);
    }
    form.rank.innerHTML = opts.map(([k, p]) => k === ""
      ? `<option value="">O'rinni o'zgartirmasdan, ${som(p)} so'mdan</option>`
      : `<option value="${k}">${k}-o'rin: ${som(p)} so'm</option>`).join("");
    if (wanted && form.rank.querySelector(`option[value="${wanted}"]`)) form.rank.value = String(wanted);
    syncAmount();
  }

  function needed() {
    const k = Number(form.rank.value);
    if (mode === "new") return priceNew(k || board.listings.length + 1);
    const l = currentListing();
    return l && k ? priceTopup(l, k) : PQ.min_topup;
  }
  function syncAmount() {
    form.amount.value = som(needed());
    hint();
  }
  function hint() {
    const amount = Number(form.amount.value.replace(/\D/g, ""));
    const need = needed();
    $("#amount-hint").textContent = amount < need
      ? `Bu summa tanlangan o'rinni egallashga yetmaydi: kamida ${som(need)} so'm kerak.`
      : "";
  }

  document.addEventListener("click", e => {
    const b = e.target.closest("[data-open]");
    if (!b) return;
    err.hidden = true; form.hidden = false; $("#pay-step").hidden = true;
    setMode(b.dataset.open);
    fillRanks(b.dataset.rank);
    modal.showModal();
    (mode === "new" ? form.elements.namedItem("title") : form.listing_id).focus();
  });
  modal.querySelectorAll("[data-tab]").forEach(b => b.addEventListener("click", () => setMode(b.dataset.tab)));
  form.rank.addEventListener("change", syncAmount);
  form.listing_id.addEventListener("change", () => fillRanks());
  form.amount.addEventListener("input", hint);

  form.addEventListener("submit", async e => {
    e.preventDefault();
    err.hidden = true;
    const data = Object.fromEntries(new FormData(form));
    data.amount = String(data.amount).replace(/\D/g, "");
    if (mode === "new") delete data.listing_id; else ["title", "url", "tagline", "category", "handle"].forEach(k => delete data[k]);
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true;
    try {
      const r = await fetch("/api/orders", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)});
      const out = await r.json();
      if (!r.ok) throw new Error(out.error || "Xatolik yuz berdi. Qayta urinib ko'ring.");
      $("#pay-sum").textContent = `${out.title}, ${som(out.amount)} so'm`;
      $("#pay-buttons").innerHTML = out.pay.length
        ? out.pay.map(p => `<a class="btn pay-${p.provider}" href="${p.url}">${PAY_LABEL[p.provider]}</a>`).join("")
        : `<p class="error">To'lov tizimlari hali ulanmagan.</p>`;
      form.hidden = true; $("#pay-step").hidden = false;
    } catch (x) {
      err.textContent = x.message; err.hidden = false;
    } finally {
      btn.disabled = false;
    }
  });
})();
