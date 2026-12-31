(() => {
  "use strict";

  // Supabase public connection config (güvenlik Postgres RLS + Supabase Auth ile sağlanır)
  const SUPABASE_URL = "https://tyhdtcndhuhrfmnrkmiz.supabase.co";
  const SUPABASE_PUBLISHABLE_KEY = "sb_publishable_B6QmnZVj5SextijJtEUwvQ_Lu3dqNow";
  const EDGE_FUNCTION_NAME = "trigger-workflow";

  const sb = window.supabase.createClient(SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY, {
    auth: {
      persistSession: true,
      autoRefreshToken: true,
      detectSessionInUrl: false,
    },
  });

  const STATUS_INFO = {
    success: { icon: "✅", label: "Başarılı", pill: "pill-success" },
    used: { icon: "ℹ️", label: "Zaten Kullanılmış", pill: "pill-info" },
    same_type: { icon: "ℹ️", label: "Aynı Tür Kullanılmış", pill: "pill-info" },
    rate_limit: { icon: "⏳", label: "Hız Limiti / Sunucu Yoğun", pill: "pill-warn" },
    unknown: { icon: "⚠️", label: "Sonuç Belirsiz", pill: "pill-warn" },
    account_ineligible: { icon: "🚫", label: "Hesap Şartı Uygun Değil", pill: "pill-purple" },
    captcha_required: { icon: "🧩", label: "Captcha İstendi", pill: "pill-purple" },
    player_error: { icon: "❌", label: "ID / State Hatalı", pill: "pill-danger" },
    code_error: { icon: "❌", label: "Kod Geçersiz / Süresi Dolmuş", pill: "pill-danger" },
    error: { icon: "❌", label: "Form / Bağlantı Hatası", pill: "pill-danger" },
  };

  const TRIGGER_LABELS = {
    cron: "Saatlik Cron",
    github_schedule: "GitHub Zamanlayıcı",
    scheduled: "Saatlik / Otomatik",
    manual_auto: "Panelden Tarama",
    manual_redeem: "Manuel Kod Denemesi",
    manual_retry: "Manuel Tekrar Deneme",
    catchup_player: "Yeni Oyuncu Aktif Kodları",
  };

  const state = {
    user: null,
    players: [],
    codes: [],
    redemptions: [],
    runs: [],
    workflowRuns: [],
    patConfigured: true,
    loading: false,
    pollTimer: null,
    activeDetail: null,
    codesViewMode: "cards",
    expandedCodes: new Set(),
    runsFilter: "all",
    selectedPlayerIds: new Set(),
  };

  function renderStatChips({ success = 0, used = 0, pending = 0, failed = 0, emptyText = "Kayıt yok" } = {}) {
    const chips = [];
    if (success > 0) chips.push(`<span class="stat-chip sc-success"><span class="dot"></span>${success} Başarılı</span>`);
    if (used > 0) chips.push(`<span class="stat-chip sc-used"><span class="dot"></span>${used} Kullanılmış</span>`);
    if (pending > 0) chips.push(`<span class="stat-chip sc-pending"><span class="dot"></span>${pending} Bekleyen</span>`);
    if (failed > 0) chips.push(`<span class="stat-chip sc-failed"><span class="dot"></span>${failed} Hata</span>`);
    if (!chips.length) {
      chips.push(`<span class="stat-chip sc-muted"><span class="dot"></span>${esc(emptyText)}</span>`);
    }
    return `<div class="stat-chips">${chips.join("")}</div>`;
  }

  // ---------- Helpers ----------
  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatDate(iso) {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      if (isNaN(d.getTime())) return iso;
      return d.toLocaleString("tr-TR", {
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return iso;
    }
  }

  function relativeTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    const diffSec = Math.floor((Date.now() - d.getTime()) / 1000);
    if (diffSec < 60) return "az önce";
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)} dk önce`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} sa önce`;
    return `${Math.floor(diffSec / 86400)} gün önce`;
  }

  function toast(msg, type = "info") {
    const container = document.getElementById("toastContainer");
    const el = document.createElement("div");
    el.className = `toast toast-${type}`;
    el.textContent = msg;
    container.appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  function showBanner(htmlContent, type = "info") {
    const b = document.getElementById("liveBanner");
    b.className = `banner banner-${type}`;
    b.innerHTML = htmlContent;
    b.classList.remove("hidden");
  }

  function hideBanner() {
    document.getElementById("liveBanner").classList.add("hidden");
  }

  function setView(viewName) {
    document.getElementById("bootLoader").classList.toggle("hidden", viewName !== "boot");
    document.getElementById("loginView").classList.toggle("hidden", viewName !== "login");
    document.getElementById("unauthorizedView").classList.toggle("hidden", viewName !== "unauthorized");
    document.getElementById("appShell").classList.toggle("hidden", viewName !== "app");
  }

  // ---------- Auth ----------
  async function checkSessionAndBoot() {
    setView("boot");
    const { data, error } = await sb.auth.getSession();
    if (error || !data?.session?.user) {
      state.user = null;
      setView("login");
      return;
    }

    const user = data.session.user;
    state.user = user;

    // Admin yetkisini doğrula (public.app_admins tablosunda kendi satırını okuyabiliyor mu)
    const { data: adminRow, error: adminErr } = await sb
      .from("app_admins")
      .select("user_id")
      .eq("user_id", user.id)
      .maybeSingle();

    if (adminErr || !adminRow) {
      document.getElementById("unauthEmail").textContent = user.email || user.id;
      document.getElementById("unauthSqlBox").textContent =
        `insert into public.app_admins (user_id) values ('${user.id}') on conflict do nothing;`;
      setView("unauthorized");
      return;
    }

    document.getElementById("userEmailLabel").textContent = user.email || "Yönetici";
    setView("app");
    await loadAllData({ silent: true });
  }

  // ---------- Supabase Data ----------
  async function loadAllData({ silent = false } = {}) {
    state.loading = true;
    const btn = document.getElementById("btnRefresh");
    btn.disabled = true;
    btn.textContent = "↻ Yükleniyor…";

    try {
      const [playersRes, codesRes, redemptionsRes, runsRes] = await Promise.all([
        sb.from("players").select("*").order("created_at", { ascending: true }).order("player_id", { ascending: true }),
        sb.from("codes").select("*").order("last_seen_at", { ascending: false, nullsFirst: false }).order("created_at", { ascending: false }),
        sb.from("redemptions").select("*"),
        sb.from("runs").select("*").order("started_at", { ascending: false }).limit(100),
      ]);

      if (playersRes.error) throw playersRes.error;
      if (codesRes.error) throw codesRes.error;
      if (redemptionsRes.error) throw redemptionsRes.error;
      if (runsRes.error) throw runsRes.error;

      state.players = playersRes.data || [];
      state.codes = codesRes.data || [];
      state.redemptions = redemptionsRes.data || [];
      state.runs = runsRes.data || [];

      const validPids = new Set(state.players.map((p) => p.player_id));
      for (const pid of [...state.selectedPlayerIds]) {
        if (!validPids.has(pid)) state.selectedPlayerIds.delete(pid);
      }

      renderAll();
      await fetchWorkflowRuns();
      if (!silent) toast("Veriler Supabase'den güncellendi.", "info");
    } catch (err) {
      console.error(err);
      toast(`Veri yükleme hatası: ${err.message}`, "error");
    } finally {
      state.loading = false;
      btn.disabled = false;
      btn.textContent = "↻ Yenile";
    }
  }

  // ---------- Edge Function (GitHub Actions Trigger & Live Runs) ----------
  async function callWorkflowFunction(body) {
    const { data, error } = await sb.functions.invoke(EDGE_FUNCTION_NAME, { body });
    if (error) {
      // Hata gövdesindeki Türkçe mesajı ayıkla
      let msg = error.message || "Edge Function hatası";
      try {
        if (error.context && typeof error.context.json === "function") {
          const parsed = await error.context.json();
          if (parsed?.error) msg = parsed.error;
        }
      } catch {
        // fallback msg
      }
      throw new Error(msg);
    }
    if (data?.error) throw new Error(data.error);
    return data;
  }

  async function triggerWorkflow(action, { code = "", player_id = "" } = {}) {
    await callWorkflowFunction({
      mode: "dispatch",
      action: action || "auto",
      code: String(code || ""),
      player_id: String(player_id || ""),
    });
    toast("İşlem GitHub Actions kuyruğuna gönderildi! Canlı takip başlatıldı.", "success");
    startRunPolling();
  }

  async function fetchWorkflowRuns() {
    try {
      const data = await callWorkflowFunction({ mode: "runs" });
      state.workflowRuns = Array.isArray(data?.runs) ? data.runs : [];
      state.patConfigured = data?.pat_configured !== false;
      renderWorkflowRuns();
      updateLiveBanner();
    } catch (err) {
      const el = document.getElementById("workflowRunsList");
      el.innerHTML = `<div class="empty-state small">${esc(err.message)}</div>`;
    }
  }

  function startRunPolling() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    let ticks = 0;
    const poll = async () => {
      ticks += 1;
      await fetchWorkflowRuns();
      const activeRun = state.workflowRuns.find((r) => r.status === "queued" || r.status === "in_progress");
      if (!activeRun && ticks >= 2) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        await loadAllData({ silent: true });
        toast("GitHub Actions çalışması tamamlandı, veriler güncellendi!", "success");
      }
      if (ticks >= 40) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
      }
    };
    setTimeout(poll, 2000);
    state.pollTimer = setInterval(poll, 5000);
  }

  function updateLiveBanner() {
    const activeRun = state.workflowRuns.find((r) => r.status === "queued" || r.status === "in_progress");
    if (activeRun) {
      const stLabel = activeRun.status === "queued" ? "Kuyrukta bekliyor" : "Şu an çalışıyor";
      showBanner(
        `<span>⏳ <strong>Bot ${stLabel}</strong> — <a class="link" href="${esc(activeRun.html_url)}" target="_blank" rel="noopener">Canlı logu aç ↗</a></span>
         <span class="muted small">Tamamlanınca panel otomatik yenilenir</span>`,
        "info"
      );
      return;
    }

    if (!state.patConfigured) {
      showBanner(
        `<span>⚙️ <strong>Tek adım kaldı:</strong> Panelden manuel kod / tekrar deneme tetikleyebilmek için Supabase Edge Function secret olarak <code>GITHUB_PAT</code> ekleyin (Oyuncu ekleme/düzenleme/silme şu an zaten aktif!).</span>`,
        "warn"
      );
      return;
    }

    hideBanner();
  }

  // ---------- Computed Stats ----------
  function computeStats() {
    const activePlayers = state.players.filter((p) => p.active !== false);
    const statesSet = new Set(state.players.map((p) => p.state).filter(Boolean));
    const codesMap = new Map(state.codes.map((c) => [c.code, c]));
    const redemptionMap = new Map();

    let successCount = 0;
    let usedCount = 0;
    let pendingCount = 0;
    const issues = [];
    const perPlayer = {};

    for (const p of state.players) {
      perPlayer[p.player_id] = { success: 0, used: 0, pending: 0, failed: 0 };
    }

    for (const r of state.redemptions) {
      if (!redemptionMap.has(r.code)) redemptionMap.set(r.code, new Map());
      redemptionMap.get(r.code).set(r.player_id, r);

      const st = r.status || "unknown";
      if (!perPlayer[r.player_id]) perPlayer[r.player_id] = { success: 0, used: 0, pending: 0, failed: 0 };

      const codeObj = codesMap.get(r.code);
      if (st === "success") {
        successCount += 1;
        perPlayer[r.player_id].success += 1;
      } else if (st === "used" || st === "same_type") {
        usedCount += 1;
        perPlayer[r.player_id].used += 1;
      } else if (r.retry_pending || st === "rate_limit" || st === "unknown" || st === "error") {
        if (r.retry_pending) pendingCount += 1;
        perPlayer[r.player_id].pending += 1;
        issues.push({ ...r, pid: r.player_id, on_site: !!codeObj?.on_site });
      } else {
        perPlayer[r.player_id].failed += 1;
        if (st === "player_error" || st === "account_ineligible" || st === "captcha_required") {
          issues.push({ ...r, pid: r.player_id, on_site: !!codeObj?.on_site });
        }
      }
    }

    issues.sort((a, b) => {
      if (!!a.retry_pending !== !!b.retry_pending) return a.retry_pending ? -1 : 1;
      return String(b.updated_at || "").localeCompare(String(a.updated_at || ""));
    });

    return {
      activePlayers,
      statesCount: statesSet.size,
      totalCodes: state.codes.length,
      activeSiteCodes: state.codes.filter((c) => c.on_site).map((c) => c.code),
      successCount,
      usedCount,
      pendingCount,
      totalTrackedAttempts: state.redemptions.length,
      issues,
      perPlayer,
      redemptionMap,
    };
  }

  // ---------- Renderers ----------
  function renderOverview(stats) {
    document.getElementById("tabPlayersCount").textContent = String(state.players.length);
    document.getElementById("tabCodesCount").textContent = String(stats.totalCodes);

    document.getElementById("kpiPlayers").textContent = `${stats.activePlayers.length} / ${state.players.length}`;
    document.getElementById("kpiStates").textContent = `${stats.statesCount} farklı eyalet`;

    document.getElementById("kpiCodes").textContent = String(stats.totalCodes);
    document.getElementById("kpiActiveSiteCodes").textContent = `Sitede aktif: ${stats.activeSiteCodes.length}`;

    document.getElementById("kpiSuccess").textContent = `${stats.successCount} / ${stats.usedCount}`;
    const rate = stats.totalTrackedAttempts
      ? Math.round(((stats.successCount + stats.usedCount) / stats.totalTrackedAttempts) * 100)
      : null;
    document.getElementById("kpiSuccessRate").textContent =
      rate !== null ? `%${rate} olumlu (${stats.totalTrackedAttempts} deneme)` : "Detaylı deneme bekleniyor";

    document.getElementById("kpiPending").textContent = `${stats.pendingCount}`;
    document.getElementById("kpiPendingSub").textContent =
      stats.issues.length ? `Toplam ${stats.issues.length} dikkat gerektiren kayıt` : "Şu an sorunlu kayıt yok";

    const lastRun = state.runs[0];
    document.getElementById("kpiUpdated").textContent = lastRun ? relativeTime(lastRun.finished_at || lastRun.started_at) : "—";
    document.getElementById("kpiLastRun").textContent = lastRun
      ? `Son aktivite: ${formatDate(lastRun.finished_at || lastRun.started_at)}`
      : "İlk bot çalışması bekleniyor";

    const select = document.getElementById("manualPlayerSelect");
    const prevVal = select.value;
    select.innerHTML = `<option value="">Tüm Aktif Oyuncular (${stats.activePlayers.length})</option>` +
      state.players
        .map((p) => `<option value="${esc(p.player_id)}">${esc(p.nickname)} (${esc(p.player_id)} · S${esc(p.state)})${p.active === false ? " [Pasif]" : ""}</option>`)
        .join("");
    select.value = prevVal;

    const chipsEl = document.getElementById("activeSiteCodesList");
    if (stats.activeSiteCodes.length) {
      chipsEl.innerHTML = stats.activeSiteCodes
        .map((c) => `<button type="button" class="code-chip" data-fill-code="${esc(c)}" title="Kodu manuel alana doldur">${esc(c)}</button>`)
        .join("");
      chipsEl.querySelectorAll("[data-fill-code]").forEach((btn) => {
        btn.onclick = () => {
          document.getElementById("manualCodeInput").value = btn.dataset.fillCode;
          toast(`"${btn.dataset.fillCode}" manuel kod alanına dolduruldu.`, "info");
        };
      });
    } else {
      chipsEl.innerHTML = `<span class="muted small">Bir sonraki bot çalışmasından sonra burada listelenir.</span>`;
    }

    const issuesEl = document.getElementById("issuesList");
    if (!stats.issues.length) {
      issuesEl.innerHTML = `<div class="empty-state">🎉 Harika! Şu an tekrar bekleyen veya hatalı kayıt görünmüyor.</div>`;
      return;
    }

    issuesEl.innerHTML = `
      <table>
        <thead>
          <tr>
            <th>Kod</th>
            <th>Oyuncu</th>
            <th>Durum</th>
            <th>Sebep &amp; Siteden Gelen Mesaj</th>
            <th>Deneme</th>
            <th>İşlem</th>
          </tr>
        </thead>
        <tbody>
          ${stats.issues.slice(0, 30).map((item) => {
            const info = STATUS_INFO[item.status] || STATUS_INFO.unknown;
            return `
              <tr>
                <td><span class="code-name">${esc(item.code)}</span></td>
                <td>
                  <strong>${esc(item.nickname || item.pid)}</strong>
                  <div class="muted small mono">${esc(item.pid)} · S${esc(item.state || "?")}</div>
                </td>
                <td>
                  <span class="pill ${info.pill}">${info.icon} ${esc(info.label)}</span>
                  ${item.retry_pending ? `<div class="small muted" style="margin-top:3px">🔁 Otomatik tekrar sırada</div>` : ""}
                </td>
                <td>
                  <div>${esc(item.reason || "—")}</div>
                  ${item.raw_message ? `<div class="small muted mono" style="margin-top:2px">${esc(item.raw_message.slice(0, 140))}</div>` : ""}
                </td>
                <td><span class="mono">${item.attempts || 1}</span><div class="small muted">${relativeTime(item.updated_at)}</div></td>
                <td>
                  <div class="btn-row">
                    <button class="btn btn-secondary btn-xs" type="button" data-open-detail="${esc(item.code)}|${esc(item.pid)}">Detay</button>
                    <button class="btn btn-primary btn-xs" type="button" data-retry-one="${esc(item.code)}|${esc(item.pid)}">🔁 Dene</button>
                  </div>
                </td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
    `;

    issuesEl.querySelectorAll("[data-open-detail]").forEach((btn) => {
      btn.onclick = () => {
        const [code, pid] = btn.dataset.openDetail.split("|");
        openDetailModal(code, pid);
      };
    });
    issuesEl.querySelectorAll("[data-retry-one]").forEach((btn) => {
      btn.onclick = async () => {
        const [code, pid] = btn.dataset.retryOne.split("|");
        try {
          await triggerWorkflow("retry_failed", { code, player_id: pid });
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });
  }

  function renderWorkflowRuns() {
    const el = document.getElementById("workflowRunsList");
    if (!state.workflowRuns.length) {
      el.innerHTML = `<div class="empty-state">Henüz Actions çalışması bulunamadı.</div>`;
      return;
    }

    el.innerHTML = state.workflowRuns.slice(0, 6).map((run) => {
      let badge = `<span class="pill pill-muted">${esc(run.status)}</span>`;
      if (run.status === "queued" || run.status === "in_progress") {
        badge = `<span class="pill pill-info">⏳ ${run.status === "queued" ? "Kuyrukta" : "Çalışıyor"}</span>`;
      } else if (run.conclusion === "success") {
        badge = `<span class="pill pill-success">✅ Başarılı</span>`;
      } else if (run.conclusion === "failure") {
        badge = `<span class="pill pill-danger">❌ Hata</span>`;
      }
      return `
        <div class="run-item">
          <div class="run-item-left">
            <strong>#${run.run_number} · ${esc(run.event)}</strong>
            <span class="muted small">${formatDate(run.created_at)} (${relativeTime(run.created_at)})</span>
          </div>
          <div style="display:flex;align-items:center;gap:8px;">
            ${badge}
            <a class="link small" href="${esc(run.html_url)}" target="_blank" rel="noopener">Log ↗</a>
          </div>
        </div>
      `;
    }).join("");
  }

  function getFilteredPlayers() {
    const q = (document.getElementById("playerSearch").value || "").trim().toLowerCase();
    const statusMode = document.getElementById("playerStatusFilter").value;
    const selectedState = document.getElementById("playerStateFilter").value;

    return state.players.filter((p) => {
      if (statusMode === "active" && p.active === false) return false;
      if (statusMode === "inactive" && p.active !== false) return false;
      if (selectedState !== "all" && p.state !== selectedState) return false;
      if (q) {
        const hay = `${p.nickname} ${p.player_id} ${p.state} ${p.note}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function updateBulkBar(filtered) {
    const bar = document.getElementById("bulkPlayersBar");
    const count = state.selectedPlayerIds.size;
    bar.classList.toggle("hidden", count === 0);
    document.getElementById("bulkSelectedCount").textContent = `${count} oyuncu seçili`;

    const allFilteredSelected =
      filtered.length > 0 && filtered.every((p) => state.selectedPlayerIds.has(p.player_id));
    const someFilteredSelected =
      filtered.some((p) => state.selectedPlayerIds.has(p.player_id));

    const selectBtn = document.getElementById("btnSelectFiltered");
    selectBtn.textContent = allFilteredSelected ? "Seçimi Kaldır" : "Tümünü Seç";
    selectBtn.disabled = filtered.length === 0;

    const headChk = document.getElementById("selectAllPlayers");
    if (headChk) {
      headChk.checked = allFilteredSelected;
      headChk.indeterminate = !allFilteredSelected && someFilteredSelected;
    }
  }

  function renderPlayers(stats) {
    const stateFilter = document.getElementById("playerStateFilter");
    const prevState = stateFilter.value;
    const uniqueStates = [...new Set(state.players.map((p) => p.state).filter(Boolean))].sort();
    stateFilter.innerHTML = `<option value="all">Tüm Eyaletler (${uniqueStates.length})</option>` +
      uniqueStates.map((s) => `<option value="${esc(s)}">State ${esc(s)}</option>`).join("");
    if (uniqueStates.includes(prevState)) stateFilter.value = prevState;

    const filtered = getFilteredPlayers();
    const wrap = document.getElementById("playersTableWrap");
    if (!filtered.length) {
      wrap.innerHTML = `<div class="empty-state">Filtreye uyan oyuncu bulunamadı.</div>`;
      updateBulkBar(filtered);
      return;
    }

    wrap.innerHTML = `
      <table class="desktop-table">
        <thead>
          <tr>
            <th style="width:38px;text-align:center;">
              <input id="selectAllPlayers" class="sel-check" type="checkbox" title="Görünen tüm oyuncuları seç" />
            </th>
            <th>Aktif</th>
            <th>Nickname &amp; Not</th>
            <th>Player ID</th>
            <th>Eyalet</th>
            <th>Kod Özeti</th>
            <th>İşlemler</th>
          </tr>
        </thead>
        <tbody>
          ${filtered.map((p) => {
            const ps = stats.perPlayer[p.player_id] || { success: 0, used: 0, pending: 0, failed: 0 };
            const isSel = state.selectedPlayerIds.has(p.player_id);
            return `
              <tr class="${isSel ? "row-selected" : ""}">
                <td style="text-align:center;">
                  <input class="sel-check" type="checkbox" data-select-player="${esc(p.player_id)}" ${isSel ? "checked" : ""} />
                </td>
                <td>
                  <label class="switch" title="${p.active !== false ? "Aktif" : "Pasif"}">
                    <input type="checkbox" ${p.active !== false ? "checked" : ""} data-toggle-active="${esc(p.player_id)}" />
                    <span class="slider"></span>
                  </label>
                </td>
                <td>
                  <strong>${esc(p.nickname)}</strong>
                  ${p.note ? `<div class="small muted">${esc(p.note)}</div>` : ""}
                </td>
                <td>
                  <button type="button" class="copy-id" data-copy="${esc(p.player_id)}" title="ID kopyala">${esc(p.player_id)}</button>
                </td>
                <td><span class="pill pill-info">S${esc(p.state || "?")}</span></td>
                <td>${renderStatChips({ ...ps, emptyText: "Henüz deneme yok" })}</td>
                <td>
                  <div class="btn-row">
                    <button type="button" class="btn btn-secondary btn-xs" data-catchup="${esc(p.player_id)}" title="Sitedeki aktif kodları bu hesap için dene">Aktif Kodlar</button>
                    <button type="button" class="btn btn-secondary btn-xs" data-edit-player="${esc(p.player_id)}">Düzenle</button>
                    <button type="button" class="btn btn-danger-outline btn-xs" data-delete-player="${esc(p.player_id)}">Sil</button>
                  </div>
                </td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
      <div class="mobile-card-list">
        ${filtered.map((p) => {
          const ps = stats.perPlayer[p.player_id] || { success: 0, used: 0, pending: 0, failed: 0 };
          const isSel = state.selectedPlayerIds.has(p.player_id);
          return `
            <div class="m-card ${isSel ? "row-selected" : ""}">
              <div class="m-card-top">
                <div class="m-card-title-group">
                  <input class="sel-check" type="checkbox" data-select-player="${esc(p.player_id)}" ${isSel ? "checked" : ""} />
                  <div>
                    <strong>${esc(p.nickname)}</strong>
                    <span class="pill pill-info" style="margin-left:6px">S${esc(p.state || "?")}</span>
                  </div>
                </div>
                <label class="switch" title="${p.active !== false ? "Aktif" : "Pasif"}">
                  <input type="checkbox" ${p.active !== false ? "checked" : ""} data-toggle-active="${esc(p.player_id)}" />
                  <span class="slider"></span>
                </label>
              </div>
              <div class="m-card-meta">
                <button type="button" class="copy-id" data-copy="${esc(p.player_id)}" title="ID kopyala">ID: ${esc(p.player_id)}</button>
                ${p.note ? `<span>${esc(p.note)}</span>` : ""}
              </div>
              <div>${renderStatChips({ ...ps, emptyText: "Henüz deneme yok" })}</div>
              <div class="m-card-actions">
                <button type="button" class="btn btn-secondary btn-xs" data-catchup="${esc(p.player_id)}">Aktif Kodlar</button>
                <button type="button" class="btn btn-secondary btn-xs" data-edit-player="${esc(p.player_id)}">Düzenle</button>
                <button type="button" class="btn btn-danger-outline btn-xs" data-delete-player="${esc(p.player_id)}">Sil</button>
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `;

    updateBulkBar(filtered);

    const headChk = document.getElementById("selectAllPlayers");
    if (headChk) {
      headChk.onchange = () => {
        if (headChk.checked) {
          filtered.forEach((p) => state.selectedPlayerIds.add(p.player_id));
        } else {
          filtered.forEach((p) => state.selectedPlayerIds.delete(p.player_id));
        }
        renderPlayers(computeStats());
      };
    }

    wrap.querySelectorAll("[data-select-player]").forEach((chk) => {
      chk.onchange = () => {
        const pid = chk.dataset.selectPlayer;
        if (chk.checked) state.selectedPlayerIds.add(pid);
        else state.selectedPlayerIds.delete(pid);
        renderPlayers(computeStats());
      };
    });

    wrap.querySelectorAll("[data-copy]").forEach((btn) => {
      btn.onclick = () => {
        navigator.clipboard?.writeText(btn.dataset.copy).then(() => toast(`ID kopyalandı: ${btn.dataset.copy}`, "info"));
      };
    });

    wrap.querySelectorAll("[data-toggle-active]").forEach((chk) => {
      chk.onchange = async () => {
        const pid = chk.dataset.toggleActive;
        const nextActive = chk.checked;
        const target = state.players.find((p) => p.player_id === pid);
        try {
          chk.disabled = true;
          const { error } = await sb.from("players").update({ active: nextActive }).eq("player_id", pid);
          if (error) throw error;
          if (target) target.active = nextActive;
          toast(`${target?.nickname || pid} ${nextActive ? "aktif edildi" : "pasife alındı"}.`, "success");
          renderAll();
        } catch (err) {
          chk.checked = !nextActive;
          toast(err.message, "error");
        } finally {
          chk.disabled = false;
        }
      };
    });

    wrap.querySelectorAll("[data-catchup]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await triggerWorkflow("catchup_player", { player_id: btn.dataset.catchup });
        } catch (err) {
          toast(err.message, "error");
        }
      };
    });

    wrap.querySelectorAll("[data-edit-player]").forEach((btn) => {
      btn.onclick = () => openPlayerModal(btn.dataset.editPlayer);
    });

    wrap.querySelectorAll("[data-delete-player]").forEach((btn) => {
      btn.onclick = async () => {
        const pid = btn.dataset.deletePlayer;
        const target = state.players.find((p) => p.player_id === pid);
        if (!target) return;
        if (!confirm(`"${target.nickname}" (${pid}) hesabını silmek istediğinize emin misiniz?`)) return;
        try {
          const { error } = await sb.from("players").delete().eq("player_id", pid);
          if (error) throw error;
          state.players = state.players.filter((p) => p.player_id !== pid);
          state.redemptions = state.redemptions.filter((r) => r.player_id !== pid);
          state.selectedPlayerIds.delete(pid);
          toast(`${target.nickname} silindi.`, "success");
          renderAll();
        } catch (err) {
          toast(err.message, "error");
        }
      };
    });
  }

  function renderMatrix(stats) {
    // Oyuncu filtresi seçenekleri
    const playerFilterEl = document.getElementById("matrixPlayerFilter");
    const prevPlayer = playerFilterEl.value;
    playerFilterEl.innerHTML = `<option value="all">Tüm Oyuncular (${state.players.length})</option>` +
      state.players.map((p) => `<option value="${esc(p.player_id)}">${esc(p.nickname)} (S${esc(p.state)})</option>`).join("");
    if (prevPlayer === "all" || state.players.some((p) => p.player_id === prevPlayer)) {
      playerFilterEl.value = prevPlayer;
    }

    const q = (document.getElementById("matrixSearch").value || "").trim().toLowerCase();
    const filter = document.getElementById("matrixFilter").value;
    const selectedPid = playerFilterEl.value;

    // Detaylı kayıtlı ve sitede aktif kodları en üstte sırala
    const sortedCodes = [...state.codes].sort((a, b) => {
      const aHas = (stats.redemptionMap.get(a.code)?.size || 0) > 0;
      const bHas = (stats.redemptionMap.get(b.code)?.size || 0) > 0;
      if (aHas !== bHas) return aHas ? -1 : 1;
      if (!!a.on_site !== !!b.on_site) return a.on_site ? -1 : 1;
      return String(b.last_seen_at || b.first_seen_at || "").localeCompare(String(a.last_seen_at || a.first_seen_at || ""));
    });

    const filtered = sortedCodes.filter((item) => {
      if (q && !item.code.toLowerCase().includes(q)) return false;
      const cellMap = stats.redemptionMap.get(item.code);
      const resValues = cellMap
        ? (selectedPid === "all" ? [...cellMap.values()] : (cellMap.has(selectedPid) ? [cellMap.get(selectedPid)] : []))
        : [];
      if (filter === "tracked" && resValues.length === 0) return false;
      if (filter === "on_site" && !item.on_site) return false;
      if (filter === "legacy" && item.source !== "legacy") return false;
      if (filter === "has_issues") {
        const hasIssue = resValues.some(
          (r) => r.retry_pending || !["success", "used", "same_type"].includes(r.status)
        );
        if (!hasIssue) return false;
      }
      return true;
    });

    const cardsWrap = document.getElementById("codesCardsWrap");
    const matrixContainer = document.getElementById("matrixCardContainer");
    const isCards = state.codesViewMode === "cards";

    cardsWrap.classList.toggle("hidden", !isCards);
    matrixContainer.classList.toggle("hidden", isCards);
    document.getElementById("btnViewCards").classList.toggle("active", isCards);
    document.getElementById("btnViewMatrix").classList.toggle("active", !isCards);

    const visiblePlayers = selectedPid === "all"
      ? state.players
      : state.players.filter((p) => p.player_id === selectedPid);

    if (isCards) {
      if (!filtered.length) {
        cardsWrap.innerHTML = `<div class="card"><div class="empty-state">Bu filtreye uyan hediye kodu bulunamadı.</div></div>`;
        return;
      }

      // İlk yüklemede en yeni detaylı kodu otomatik açık bırak ki hemen faydalı görünsün
      if (state.expandedCodes.size === 0) {
        const firstTracked = filtered.find((c) => (stats.redemptionMap.get(c.code)?.size || 0) > 0);
        if (firstTracked) state.expandedCodes.add(firstTracked.code);
      }

      cardsWrap.innerHTML = filtered.map((item) => {
        const cellMap = stats.redemptionMap.get(item.code) || new Map();
        const expanded = state.expandedCodes.has(item.code);

        const successPlayers = [];
        const usedPlayers = [];
        const problemItems = [];
        const untestedPlayers = [];

        for (const p of visiblePlayers) {
          const r = cellMap.get(p.player_id);
          if (!r) {
            untestedPlayers.push(p);
          } else if (r.status === "success") {
            successPlayers.push({ p, r });
          } else if (r.status === "used" || r.status === "same_type") {
            usedPlayers.push({ p, r });
          } else {
            problemItems.push({ p, r });
          }
        }

        const pendingCnt = problemItems.filter(({ r }) => r.retry_pending || ["rate_limit", "unknown", "error"].includes(r.status)).length;
        const failedCnt = problemItems.length - pendingCnt;
        const total = visiblePlayers.length || 1;
        const pctS = (successPlayers.length / total) * 100;
        const pctU = (usedPlayers.length / total) * 100;
        const pctP = (pendingCnt / total) * 100;
        const pctF = (failedCnt / total) * 100;
        const hasTracked = successPlayers.length + usedPlayers.length + problemItems.length > 0;

        let bodyHtml = "";
        if (expanded) {
          const sections = [];

          if (problemItems.length) {
            sections.push(`
              <div>
                <div class="code-group-label">Kullanılamayan / Sorunlu Hesaplar (${problemItems.length})</div>
                <div class="code-issue-rows">
                  ${problemItems.map(({ p, r }) => {
                    const info = STATUS_INFO[r.status] || STATUS_INFO.unknown;
                    return `
                      <div class="code-issue-row">
                        <div style="min-width:0;flex:1;">
                          <div>
                            <strong>${esc(p.nickname)}</strong>
                            <span class="pill ${info.pill}" style="margin-left:6px">${esc(info.label)}</span>
                            ${r.retry_pending ? `<span class="pill pill-warn" style="margin-left:4px">Tekrar Sırada</span>` : ""}
                          </div>
                          <div class="small muted" style="margin-top:3px">${esc(r.reason || "—")}</div>
                          ${r.raw_message ? `<div class="small mono" style="color:#fde68a;margin-top:2px;word-break:break-word">${esc(r.raw_message.slice(0, 140))}</div>` : ""}
                        </div>
                        <div class="btn-row">
                          <button type="button" class="btn btn-secondary btn-xs" data-cell="${esc(item.code)}|${esc(p.player_id)}">Detay</button>
                          <button type="button" class="btn btn-primary btn-xs" data-retry-cell="${esc(item.code)}|${esc(p.player_id)}">Tekrar Dene</button>
                        </div>
                      </div>
                    `;
                  }).join("")}
                </div>
              </div>
            `);
          }

          if (successPlayers.length) {
            sections.push(`
              <div>
                <div class="code-group-label">Başarılı (${successPlayers.length})</div>
                <div class="player-chip-grid">
                  ${successPlayers.map(({ p }) => `
                    <button type="button" class="player-status-chip st-success" data-cell="${esc(item.code)}|${esc(p.player_id)}">
                      <span class="dot"></span>${esc(p.nickname)}
                    </button>
                  `).join("")}
                </div>
              </div>
            `);
          }

          if (usedPlayers.length) {
            sections.push(`
              <div>
                <div class="code-group-label">Zaten Kullanılmış (${usedPlayers.length})</div>
                <div class="player-chip-grid">
                  ${usedPlayers.map(({ p }) => `
                    <button type="button" class="player-status-chip st-used" data-cell="${esc(item.code)}|${esc(p.player_id)}">
                      <span class="dot"></span>${esc(p.nickname)}
                    </button>
                  `).join("")}
                </div>
              </div>
            `);
          }

          if (untestedPlayers.length) {
            sections.push(`
              <div>
                <div class="code-group-label">Kayıt Yok / Denenmedi (${untestedPlayers.length})</div>
                <div class="player-chip-grid">
                  ${untestedPlayers.map((p) => `
                    <button type="button" class="player-status-chip st-untested" data-cell="${esc(item.code)}|${esc(p.player_id)}" title="Tıklayıp bu hesap için deneyebilirsiniz">
                      <span class="dot"></span>${esc(p.nickname)}
                    </button>
                  `).join("")}
                </div>
              </div>
            `);
          }

          bodyHtml = `<div class="code-card-body">${sections.join("")}</div>`;
        }

        return `
          <div class="code-card ${expanded ? "is-expanded" : ""}">
            <div class="code-card-head" data-toggle-code="${esc(item.code)}">
              <div class="code-card-left">
                <div class="code-card-title">
                  <span class="code-name">${esc(item.code)}</span>
                  ${item.on_site ? `<span class="pill pill-success">Sitede Aktif</span>` : ""}
                  ${item.source === "legacy" && !hasTracked ? `<span class="pill pill-muted">Eski Kayıt</span>` : ""}
                </div>
                <div class="small muted">
                  ${item.last_seen_at || item.first_seen_at ? formatDate(item.last_seen_at || item.first_seen_at) : "Geçmiş kod"}
                </div>
              </div>
              <div class="code-card-right">
                ${renderStatChips({
                  success: successPlayers.length,
                  used: usedPlayers.length,
                  pending: pendingCnt,
                  failed: failedCnt,
                  emptyText: "Henüz denenmedi",
                })}
                <button type="button" class="btn btn-secondary btn-xs" data-rerun-code="${esc(item.code)}" title="Tüm aktif hesaplarda tekrar dene">Tümüne Dene</button>
                <span class="chevron">▼</span>
              </div>
            </div>
            ${hasTracked ? `
              <div class="code-progress">
                ${pctS ? `<span class="seg-s" style="width:${pctS}%"></span>` : ""}
                ${pctU ? `<span class="seg-u" style="width:${pctU}%"></span>` : ""}
                ${pctP ? `<span class="seg-p" style="width:${pctP}%"></span>` : ""}
                ${pctF ? `<span class="seg-f" style="width:${pctF}%"></span>` : ""}
              </div>
            ` : ""}
            ${bodyHtml}
          </div>
        `;
      }).join("");

      cardsWrap.querySelectorAll("[data-toggle-code]").forEach((head) => {
        head.onclick = (e) => {
          if (e.target.closest("button")) return;
          const code = head.dataset.toggleCode;
          if (state.expandedCodes.has(code)) state.expandedCodes.delete(code);
          else state.expandedCodes.add(code);
          renderMatrix(computeStats());
        };
      });

      cardsWrap.querySelectorAll("[data-cell]").forEach((btn) => {
        btn.onclick = () => {
          const [code, pid] = btn.dataset.cell.split("|");
          openDetailModal(code, pid);
        };
      });

      cardsWrap.querySelectorAll("[data-retry-cell]").forEach((btn) => {
        btn.onclick = async () => {
          const [code, pid] = btn.dataset.retryCell.split("|");
          try {
            await triggerWorkflow("retry_failed", { code, player_id: pid });
          } catch (err) {
            toast(err.message, "error");
          }
        };
      });

      cardsWrap.querySelectorAll("[data-rerun-code]").forEach((btn) => {
        btn.onclick = async (e) => {
          e.stopPropagation();
          const code = btn.dataset.rerunCode;
          if (!confirm(`"${code}" kodunu tüm aktif oyuncular için şimdi tekrar denemek istiyor musunuz?`)) return;
          try {
            await triggerWorkflow("redeem_code", { code });
          } catch (err) {
            toast(err.message, "error");
          }
        };
      });
      return;
    }

    // Klasik Matris Tablosu (isteğe bağlı görünüm)
    const wrap = document.getElementById("matrixTableWrap");
    if (!filtered.length) {
      wrap.innerHTML = `<div class="empty-state">Bu filtreye uyan kod bulunamadı.</div>`;
      return;
    }

    wrap.innerHTML = `
      <table class="matrix-table">
        <thead>
          <tr>
            <th class="sticky-col">Kod</th>
            ${visiblePlayers.map((p) => `
              <th title="${esc(p.nickname)} (${esc(p.player_id)} · State ${esc(p.state)})">
                <div>${esc(p.nickname)}</div>
                <div class="small muted" style="font-weight:400;text-transform:none">S${esc(p.state)}${p.active === false ? " · Pasif" : ""}</div>
              </th>
            `).join("")}
          </tr>
        </thead>
        <tbody>
          ${filtered.map((item) => {
            const cellMap = stats.redemptionMap.get(item.code) || new Map();
            const resValues = [...cellMap.values()];
            const okCount = resValues.filter((r) => ["success", "used", "same_type"].includes(r.status)).length;
            return `
              <tr>
                <td class="sticky-col">
                  <div class="code-cell-head">
                    <div>
                      <span class="code-name">${esc(item.code)}</span>
                      ${item.on_site ? `<span class="pill pill-success" style="margin-left:4px;padding:1px 6px;font-size:10px">Aktif</span>` : ""}
                      <div class="small muted">
                        ${item.first_seen_at ? formatDate(item.first_seen_at) : "Eski kayıt"}
                        ${resValues.length ? ` · ${okCount}/${resValues.length}` : ""}
                      </div>
                    </div>
                    <button type="button" class="icon-btn" data-rerun-code="${esc(item.code)}" title="Bu kodu tüm aktif oyuncular için tekrar dene">↻</button>
                  </div>
                </td>
                ${visiblePlayers.map((p) => {
                  const r = cellMap.get(p.player_id);
                  if (!r) {
                    return `<td><button type="button" class="matrix-cell-btn" data-cell="${esc(item.code)}|${esc(p.player_id)}" title="Detay / Dene">—</button></td>`;
                  }
                  const info = STATUS_INFO[r.status] || STATUS_INFO.unknown;
                  const shortText = r.status === "success" ? "OK" : (r.status === "used" || r.status === "same_type") ? "Var" : r.retry_pending ? "Tekrar" : "Hata";
                  const tip = `${info.label}: ${r.reason || ""}${r.raw_message ? " [" + r.raw_message + "]" : ""}`;
                  return `
                    <td>
                      <button type="button" class="matrix-cell-btn st-${esc(r.status)}" data-cell="${esc(item.code)}|${esc(p.player_id)}" title="${esc(tip)}" style="font-size:11.5px;font-weight:700;">
                        ${shortText}
                      </button>
                    </td>
                  `;
                }).join("")}
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
    `;

    wrap.querySelectorAll("[data-cell]").forEach((btn) => {
      btn.onclick = () => {
        const [code, pid] = btn.dataset.cell.split("|");
        openDetailModal(code, pid);
      };
    });

    wrap.querySelectorAll("[data-rerun-code]").forEach((btn) => {
      btn.onclick = async () => {
        const code = btn.dataset.rerunCode;
        if (!confirm(`"${code}" kodunu tüm aktif oyuncular için şimdi tekrar denemek istiyor musunuz?`)) return;
        try {
          await triggerWorkflow("redeem_code", { code });
        } catch (err) {
          toast(err.message, "error");
        }
      };
    });
  }

  function renderRunsHistory() {
    const wrap = document.getElementById("runsHistoryWrap");
    const countLabel = document.getElementById("runsCountLabel");
    document.querySelectorAll("[data-runs-filter]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.runsFilter === state.runsFilter);
    });

    const filteredRuns = state.runs.filter((run) => {
      const hasCodes = (run.processed_codes || []).length > 0 || (run.retried_count || 0) > 0;
      const trig = run.trigger || "scheduled";
      if (state.runsFilter === "active") return hasCodes;
      if (state.runsFilter === "cron") return ["cron", "github_schedule", "scheduled"].includes(trig);
      if (state.runsFilter === "manual") return ["manual_auto", "manual_redeem", "manual_retry", "catchup_player"].includes(trig);
      return true;
    });

    countLabel.textContent = `${filteredRuns.length} / ${state.runs.length} kayıt`;

    if (!filteredRuns.length) {
      wrap.innerHTML = `<div class="empty-state">Bu filtreye uyan çalışma kaydı bulunamadı.</div>`;
      return;
    }

    function triggerPillClass(trig) {
      if (["manual_auto", "manual_redeem", "manual_retry", "catchup_player"].includes(trig)) return "pill-purple";
      return "pill-info";
    }

    wrap.innerHTML = `
      <table class="desktop-table">
        <thead>
          <tr>
            <th>Tarih</th>
            <th>Tetikleyici</th>
            <th>İşlenen Kodlar</th>
            <th>Tekrar</th>
            <th>Sonuç Özeti</th>
          </tr>
        </thead>
        <tbody>
          ${filteredRuns.map((run) => {
            const s = run.summary || {};
            const processed = (run.processed_codes || []).map((c) => `<code>${esc(c)}</code>`).join(", ") || `<span class="muted">Yeni kod yok</span>`;
            const emptyLbl = (run.processed_codes || []).length ? "İşlem yok" : "Yeni kod yok";
            return `
              <tr>
                <td>
                  <div>${formatDate(run.finished_at || run.started_at)}</div>
                  <div class="small muted">${relativeTime(run.finished_at || run.started_at)}</div>
                </td>
                <td><span class="pill ${triggerPillClass(run.trigger)}">${esc(TRIGGER_LABELS[run.trigger] || run.trigger || "—")}</span></td>
                <td>${processed}</td>
                <td class="mono">${run.retried_count || 0}</td>
                <td>${renderStatChips({ success: s.success || 0, used: s.used || 0, pending: s.retryable || 0, failed: s.failed || 0, emptyText: emptyLbl })}</td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
      <div class="mobile-card-list">
        ${filteredRuns.map((run) => {
          const s = run.summary || {};
          const processed = (run.processed_codes || []).map((c) => `<span class="code-chip" style="cursor:default;padding:2px 7px;font-size:11.5px">${esc(c)}</span>`).join(" ") || `<span class="muted small">Yeni kod bulunmadı</span>`;
          const emptyLbl = (run.processed_codes || []).length ? "İşlem yok" : "Yeni kod yok";
          return `
            <div class="m-card">
              <div class="m-card-top">
                <span class="pill ${triggerPillClass(run.trigger)}">${esc(TRIGGER_LABELS[run.trigger] || run.trigger || "—")}</span>
                <span class="small muted">${relativeTime(run.finished_at || run.started_at)}</span>
              </div>
              <div class="m-card-meta">
                <span>${formatDate(run.finished_at || run.started_at)}</span>
                ${run.retried_count ? `<span>· ${run.retried_count} tekrar</span>` : ""}
              </div>
              <div style="display:flex;flex-wrap:wrap;gap:5px;">${processed}</div>
              <div>${renderStatChips({ success: s.success || 0, used: s.used || 0, pending: s.retryable || 0, failed: s.failed || 0, emptyText: emptyLbl })}</div>
            </div>
          `;
        }).join("")}
      </div>
    `;
  }

  function renderAll() {
    const stats = computeStats();
    renderOverview(stats);
    renderPlayers(stats);
    renderMatrix(stats);
    renderRunsHistory();
  }

  // ---------- Modals ----------
  function openModal(id) {
    document.getElementById(id).classList.remove("hidden");
  }

  function closeModal(id) {
    document.getElementById(id).classList.add("hidden");
  }

  function openPlayerModal(editPid = null) {
    const existing = editPid ? state.players.find((p) => p.player_id === editPid) : null;
    document.getElementById("playerModalTitle").textContent = existing ? "Oyuncuyu Düzenle" : "Yeni Oyuncu Ekle";
    document.getElementById("editOriginalPid").value = existing ? existing.player_id : "";
    document.getElementById("fNickname").value = existing ? existing.nickname : "";
    document.getElementById("fPlayerId").value = existing ? existing.player_id : "";
    document.getElementById("fState").value = existing ? existing.state : "";
    document.getElementById("fNote").value = existing ? existing.note || "" : "";
    document.getElementById("fActive").checked = existing ? existing.active !== false : true;
    document.getElementById("catchupOptionRow").classList.toggle("hidden", !!existing);
    document.getElementById("fRunCatchup").checked = !existing;
    openModal("playerModal");
  }

  function openDetailModal(code, pid) {
    const res = state.redemptions.find((r) => r.code === code && r.player_id === pid) || null;
    const player = state.players.find((p) => p.player_id === pid);
    const nickname = player?.nickname || res?.nickname || pid;
    const playerState = player?.state || res?.state || "?";

    state.activeDetail = { code, pid };
    document.getElementById("detailModalTitle").textContent = `${code} — ${nickname}`;

    const body = document.getElementById("detailModalBody");
    if (!res) {
      body.innerHTML = `
        <div class="detail-grid">
          <div class="detail-kv"><div class="k">Kod</div><div class="v mono">${esc(code)}</div></div>
          <div class="detail-kv"><div class="k">Oyuncu</div><div class="v">${esc(nickname)} <span class="muted mono">(${esc(pid)} · S${esc(playerState)})</span></div></div>
        </div>
        <div class="empty-state">Bu oyuncu ve kod için henüz detaylı deneme kaydı yok. Aşağıdaki butonla hemen deneyebilirsiniz.</div>
      `;
    } else {
      const info = STATUS_INFO[res.status] || STATUS_INFO.unknown;
      body.innerHTML = `
        <div class="detail-grid">
          <div class="detail-kv"><div class="k">Kod</div><div class="v mono">${esc(code)}</div></div>
          <div class="detail-kv"><div class="k">Oyuncu</div><div class="v">${esc(nickname)} <span class="muted mono">(${esc(pid)} · S${esc(playerState)})</span></div></div>
          <div class="detail-kv"><div class="k">Durum</div><div class="v"><span class="pill ${info.pill}">${info.icon} ${esc(info.label)}</span></div></div>
          <div class="detail-kv"><div class="k">Deneme / Güncelleme</div><div class="v">${res.attempts || 1} deneme · ${formatDate(res.updated_at)}</div></div>
        </div>
        <div class="field">
          <label>Açıklama</label>
          <div>${esc(res.reason || "—")} ${res.retry_pending ? '<span class="pill pill-warn" style="margin-left:6px">🔁 Otomatik tekrar sırada</span>' : ""}</div>
        </div>
        <div class="field">
          <label>Siteden Gelen Gerçek Mesaj (raw_message)</label>
          <div class="raw-msg-box">${esc(res.raw_message || "(Kayıtlı ham mesaj yok)")}</div>
        </div>
        ${res.api_response ? `
          <div class="field">
            <label>Yakalanan API Cevabı (JSON)</label>
            <div class="raw-msg-box">${esc(JSON.stringify(res.api_response, null, 2))}</div>
          </div>
        ` : ""}
      `;
    }

    openModal("detailModal");
  }

  // ---------- Event Bindings ----------
  function bindEvents() {
    // Login form
    document.getElementById("loginForm").onsubmit = async (e) => {
      e.preventDefault();
      const email = document.getElementById("loginEmail").value.trim();
      const password = document.getElementById("loginPassword").value;
      const errBox = document.getElementById("loginError");
      const btn = document.getElementById("btnLogin");

      errBox.classList.add("hidden");
      btn.disabled = true;
      btn.textContent = "Giriş yapılıyor…";

      try {
        const { error } = await sb.auth.signInWithPassword({ email, password });
        if (error) throw error;
        document.getElementById("loginPassword").value = "";
        await checkSessionAndBoot();
      } catch (err) {
        errBox.textContent = `❌ ${err.message || "Giriş başarısız. E-posta veya şifreyi kontrol edin."}`;
        errBox.classList.remove("hidden");
      } finally {
        btn.disabled = false;
        btn.textContent = "🔐 Giriş Yap";
      }
    };

    const doLogout = async () => {
      if (state.pollTimer) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
      }
      await sb.auth.signOut();
      state.user = null;
      state.players = [];
      state.codes = [];
      state.redemptions = [];
      state.runs = [];
      setView("login");
      toast("Çıkış yapıldı.", "info");
    };

    document.getElementById("btnLogout").onclick = doLogout;
    document.getElementById("btnUnauthLogout").onclick = doLogout;
    document.getElementById("btnUnauthRefresh").onclick = checkSessionAndBoot;

    // Sekme geçişleri
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.onclick = () => {
        document.querySelectorAll(".tab").forEach((t) => {
          t.classList.remove("active");
          t.setAttribute("aria-selected", "false");
        });
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
        tab.classList.add("active");
        tab.setAttribute("aria-selected", "true");
        document.getElementById(`tab-${tab.dataset.tab}`).classList.add("active");
      };
    });

    // Modal kapatma
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.onclick = () => closeModal(btn.dataset.closeModal);
    });
    document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
      backdrop.onclick = (e) => {
        if (e.target === backdrop) backdrop.classList.add("hidden");
      };
    });

    // Üst çubuk & filtreler
    document.getElementById("btnRefresh").onclick = () => loadAllData();
    document.getElementById("btnAddPlayer").onclick = () => openPlayerModal(null);

    document.getElementById("btnSelectFiltered").onclick = () => {
      const filtered = getFilteredPlayers();
      const allSel = filtered.length > 0 && filtered.every((p) => state.selectedPlayerIds.has(p.player_id));
      if (allSel) filtered.forEach((p) => state.selectedPlayerIds.delete(p.player_id));
      else filtered.forEach((p) => state.selectedPlayerIds.add(p.player_id));
      renderPlayers(computeStats());
    };

    document.getElementById("btnBulkClear").onclick = () => {
      state.selectedPlayerIds.clear();
      renderPlayers(computeStats());
    };

    document.getElementById("bulkStateForm").onsubmit = async (e) => {
      e.preventDefault();
      const ids = [...state.selectedPlayerIds];
      if (!ids.length) return;
      const newState = document.getElementById("bulkStateInput").value.trim();
      if (!/^\d+$/.test(newState)) {
        toast("State sadece rakamlardan oluşmalıdır.", "error");
        return;
      }
      if (!confirm(`Seçili ${ids.length} oyuncunun State bilgisini "${newState}" olarak güncellemek istiyor musunuz?`)) return;

      const btn = document.getElementById("btnBulkApplyState");
      btn.disabled = true;
      btn.textContent = "Güncelleniyor…";
      try {
        const { error } = await sb.from("players").update({ state: newState }).in("player_id", ids);
        if (error) throw error;
        state.selectedPlayerIds.clear();
        document.getElementById("bulkStateInput").value = "";
        await loadAllData({ silent: true });
        toast(`${ids.length} oyuncunun eyaleti S${newState} olarak güncellendi.`, "success");
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "State Güncelle";
      }
    };

    const bulkSetActive = async (nextActive) => {
      const ids = [...state.selectedPlayerIds];
      if (!ids.length) return;
      const label = nextActive ? "aktif" : "pasif";
      if (!confirm(`Seçili ${ids.length} oyuncuyu ${label} yapmak istiyor musunuz?`)) return;
      try {
        const { error } = await sb.from("players").update({ active: nextActive }).in("player_id", ids);
        if (error) throw error;
        state.selectedPlayerIds.clear();
        await loadAllData({ silent: true });
        toast(`${ids.length} oyuncu ${label} yapıldı.`, "success");
      } catch (err) {
        toast(err.message, "error");
      }
    };

    document.getElementById("btnBulkActivate").onclick = () => bulkSetActive(true);
    document.getElementById("btnBulkDeactivate").onclick = () => bulkSetActive(false);

    document.getElementById("playerSearch").oninput = () => renderPlayers(computeStats());
    document.getElementById("playerStatusFilter").onchange = () => renderPlayers(computeStats());
    document.getElementById("playerStateFilter").onchange = () => renderPlayers(computeStats());
    document.getElementById("matrixSearch").oninput = () => renderMatrix(computeStats());
    document.getElementById("matrixFilter").onchange = () => renderMatrix(computeStats());
    document.getElementById("matrixPlayerFilter").onchange = () => renderMatrix(computeStats());
    document.getElementById("btnViewCards").onclick = () => {
      state.codesViewMode = "cards";
      renderMatrix(computeStats());
    };
    document.getElementById("btnViewMatrix").onclick = () => {
      state.codesViewMode = "matrix";
      renderMatrix(computeStats());
    };
    document.querySelectorAll("[data-runs-filter]").forEach((btn) => {
      btn.onclick = () => {
        state.runsFilter = btn.dataset.runsFilter;
        renderRunsHistory();
      };
    });

    // Manuel kod formu
    document.getElementById("manualRedeemForm").onsubmit = async (e) => {
      e.preventDefault();
      const code = document.getElementById("manualCodeInput").value.trim();
      const playerId = document.getElementById("manualPlayerSelect").value;
      if (!code) return;
      try {
        await triggerWorkflow("redeem_code", { code, player_id: playerId });
        document.getElementById("manualCodeInput").value = "";
      } catch (err) {
        toast(err.message, "error");
      }
    };

    document.getElementById("btnRunAuto").onclick = async () => {
      try {
        await triggerWorkflow("auto");
      } catch (err) {
        toast(err.message, "error");
      }
    };

    document.getElementById("btnRetryAll").onclick = async () => {
      try {
        await triggerWorkflow("retry_failed");
      } catch (err) {
        toast(err.message, "error");
      }
    };

    document.getElementById("btnDetailRetry").onclick = async () => {
      if (!state.activeDetail) return;
      try {
        await triggerWorkflow("retry_failed", {
          code: state.activeDetail.code,
          player_id: state.activeDetail.pid,
        });
        closeModal("detailModal");
      } catch (err) {
        toast(err.message, "error");
      }
    };

    // Oyuncu ekleme / düzenleme (doğrudan Supabase DB)
    document.getElementById("playerForm").onsubmit = async (e) => {
      e.preventDefault();
      const origPid = document.getElementById("editOriginalPid").value.trim();
      const nickname = document.getElementById("fNickname").value.trim();
      const pid = document.getElementById("fPlayerId").value.trim();
      const pState = document.getElementById("fState").value.trim();
      const note = document.getElementById("fNote").value.trim();
      const active = document.getElementById("fActive").checked;
      const runCatchup = !origPid && document.getElementById("fRunCatchup").checked;

      if (!/^\d+$/.test(pid)) {
        toast("Player ID sadece rakamlardan oluşmalıdır.", "error");
        return;
      }
      if (!/^\d+$/.test(pState)) {
        toast("State sadece rakamlardan oluşmalıdır.", "error");
        return;
      }

      const duplicate = state.players.find((p) => p.player_id === pid && p.player_id !== origPid);
      if (duplicate) {
        toast(`Bu Player ID (${pid}) zaten "${duplicate.nickname}" olarak kayıtlı.`, "error");
        return;
      }

      const btn = document.getElementById("btnSavePlayer");
      btn.disabled = true;
      btn.textContent = "Kaydediliyor…";

      try {
        const entry = {
          player_id: pid,
          nickname: nickname || pid,
          state: pState,
          active,
          note,
        };

        if (origPid && origPid === pid) {
          const { error } = await sb.from("players").update({
            nickname: entry.nickname,
            state: entry.state,
            active: entry.active,
            note: entry.note,
          }).eq("player_id", origPid);
          if (error) throw error;
        } else if (origPid && origPid !== pid) {
          // Player ID değiştiyse yeni kayıt ekle, eski kaydı sil
          const { error: insErr } = await sb.from("players").insert(entry);
          if (insErr) throw insErr;
          const { error: delErr } = await sb.from("players").delete().eq("player_id", origPid);
          if (delErr) throw delErr;
        } else {
          const { error } = await sb.from("players").insert(entry);
          if (error) throw error;
        }

        closeModal("playerModal");
        await loadAllData({ silent: true });
        toast(origPid ? `${entry.nickname} güncellendi.` : `${entry.nickname} eklendi.`, "success");

        if (runCatchup && active && state.patConfigured) {
          await triggerWorkflow("catchup_player", { player_id: pid });
        }
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Kaydet";
      }
    };
  }

  // ---------- Init ----------
  bindEvents();
  checkSessionAndBoot();
})();
