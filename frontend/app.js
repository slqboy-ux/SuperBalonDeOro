const apiUrl = window.location.origin;
let selectedGateGroupId = null;

const brandTitle = document.getElementById("brandTitle");
const seasonNameEl = document.getElementById("seasonName");
const seasonInput = document.getElementById("seasonInput");
const groupSelect = document.getElementById("groupSelect");
const seasonSelect = document.getElementById("seasonSelect");
const newGroupBtn = document.getElementById("newGroupBtn");
const newSeasonBtn = document.getElementById("newSeasonBtn");
const groupGate = document.getElementById("groupGate");
const appShell = document.getElementById("appShell");
const groupGateList = document.getElementById("groupGateList");
const newGroupNameInput = document.getElementById("newGroupName");
const newGroupPasswordInput = document.getElementById("newGroupPassword");
const newGroupPublicInput = document.getElementById("newGroupPublic");
const createGroupGateBtn = document.getElementById("createGroupGateBtn");
const taglineEl = document.getElementById("tagline");
const bulkPlayersInput = document.getElementById("bulkPlayersInput");
const playerNameInput = document.getElementById("playerName");
const playerList = document.getElementById("playerList");
const teamList = document.getElementById("teamList");
const teamSizeInput = document.getElementById("teamSize");
const standingsBody = document.getElementById("standingsBody");
const matchList = document.getElementById("matchList");
const homeTeamSelect = document.getElementById("homeTeamSelect");
const awayTeamSelect = document.getElementById("awayTeamSelect");
const totalPlayersEl = document.getElementById("totalPlayers");
const totalTeamsEl = document.getElementById("totalTeams");
const totalMatchesEl = document.getElementById("totalMatches");
const championNameEl = document.getElementById("championName");
const shareTeamsBtn = document.getElementById("shareTeamsBtn");
const gateSeasonSelect = document.getElementById("gateSeasonSelect");
const enterAppBtn = document.getElementById("enterAppBtn");
const changeGroupBtn = document.getElementById("changeGroupBtn");
const readOnlyBanner = document.getElementById("readOnlyBanner");
const visibilityBtn = document.getElementById("visibilityBtn");

// Grupo/temporada activos de ESTE dispositivo. Se guardan en localStorage y se
// mandan en cada request (X-Group-Id / X-Season-Id); el servidor no guarda nada
// global, así cada teléfono tiene su propio contexto.
const CONTEXT_STORAGE_KEY = "hayequipo.context";
const deviceContext = { groupId: 0, seasonId: 0 };

function loadDeviceContext() {
  try {
    const stored = JSON.parse(localStorage.getItem(CONTEXT_STORAGE_KEY) || "null");
    if (stored) {
      deviceContext.groupId = Number(stored.groupId) || 0;
      deviceContext.seasonId = Number(stored.seasonId) || 0;
    }
  } catch {
    // Sin storage disponible: el contexto queda sólo en memoria.
  }
}

function setDeviceContext(groupId, seasonId) {
  deviceContext.groupId = Number(groupId) || 0;
  deviceContext.seasonId = Number(seasonId) || 0;
  try {
    localStorage.setItem(CONTEXT_STORAGE_KEY, JSON.stringify(deviceContext));
  } catch {
    // Ignorado: seguimos con el contexto en memoria.
  }
}

loadDeviceContext();

// Grupos en los que este dispositivo ya puso la contraseña: { id: { token, name } }.
const ACCESS_STORAGE_KEY = "hayequipo.access";
let groupAccess = {};
try {
  groupAccess = JSON.parse(localStorage.getItem(ACCESS_STORAGE_KEY) || "null") || {};
} catch {
  groupAccess = {};
}

function saveGroupAccess(groupId, access) {
  if (access) groupAccess[groupId] = access;
  else delete groupAccess[groupId];
  try {
    localStorage.setItem(ACCESS_STORAGE_KEY, JSON.stringify(groupAccess));
  } catch {
    // Ignorado: queda en memoria.
  }
}

// Los nombres los escribe cualquiera: siempre escaparlos antes de usar innerHTML.
function esc(value) {
  const entities = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  return String(value ?? "").replace(/[&<>"']/g, (char) => entities[char]);
}

async function fetchJson(url, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (deviceContext.groupId) headers["X-Group-Id"] = String(deviceContext.groupId);
  if (deviceContext.seasonId) headers["X-Season-Id"] = String(deviceContext.seasonId);
  const access = groupAccess[deviceContext.groupId];
  if (access) headers["X-Group-Token"] = access.token;

  const response = await fetch(url, {
    ...options,
    headers,
  });

  if (!response.ok) {
    const text = await response.text();
    let message = "Hubo un error";

    try {
      const parsed = JSON.parse(text);
      if (parsed?.detail) {
        if (Array.isArray(parsed.detail)) {
          message = parsed.detail.map((entry) => entry?.msg || "Datos inválidos").join(". ");
        } else if (typeof parsed.detail === "string") {
          message = parsed.detail;
        }
      }
    } catch {
      message = text || message;
    }

    throw new Error(message);
  }

  return response.json();
}

// Grupos visibles + los invisibles a los que ya entró este dispositivo.
async function fetchGroups() {
  const groups = await fetchJson(`${apiUrl}/groups`);
  const listed = new Set(groups.map((group) => group.id));
  const own = Object.entries(groupAccess)
    .filter(([id]) => !listed.has(Number(id)))
    .map(([id, access]) => ({ id: Number(id), name: access.name, has_password: true, is_public: false }));
  return [...own, ...groups];
}

// credentials: { group_id, password } o { group_name, password }
async function loginToGroup(credentials) {
  const login = await fetchJson(`${apiUrl}/groups/login`, {
    method: "POST",
    body: JSON.stringify(credentials),
  });
  saveGroupAccess(login.group_id, { token: login.token, name: login.name });
  return login;
}

function describeGroup(group) {
  if (!group.is_public) return "🔒 Invisible";
  if (!group.has_password) return "Abierto: cualquiera puede modificar";
  return groupAccess[group.id] ? "Visible · podés modificar" : "👁 Visible · seguí la tabla";
}

function syncDefaultTeamSize(playerCount) {
  const defaultSize = playerCount > 0 ? Math.max(1, Math.floor(playerCount / 2)) : 2;
  if (!teamSizeInput.value || Number(teamSizeInput.value) === 2) {
    teamSizeInput.value = String(defaultSize);
  }
}

function renderPlayers(players) {
  if (!players.length) {
    playerList.innerHTML = "<li>No hay jugadores todavía.</li>";
    syncDefaultTeamSize(0);
    return;
  }

  syncDefaultTeamSize(players.length);

  playerList.innerHTML = players
    .map(
      (player) => `
        <li>
          <span>${esc(player.name)}</span>
          <button class="delete-player-btn edit-only" type="button" data-player-id="${player.id}" aria-label="Eliminar ${esc(player.name)}">Eliminar</button>
        </li>
      `
    )
    .join("");

  playerList.querySelectorAll(".delete-player-btn").forEach((button) => {
    button.addEventListener("click", async () => {
      const playerId = Number(button.dataset.playerId);
      if (!playerId) return;

      try {
        await fetchJson(`${apiUrl}/players/${playerId}`, {
          method: "DELETE",
        });
        loadData();
      } catch (error) {
        alert(error.message);
      }
    });
  });
}

function renderTeams(teams) {
  if (!teams.length) {
    teamList.innerHTML = "<p class='empty-state'>Aún no hay equipos armados.</p>";
    return;
  }

  teamList.innerHTML = teams
    .map(
      (team) => `
        <div class="team-card">
          <strong>${esc(team.name)}</strong>
          <div class="members">${esc(team.players.map((p) => p.name).join(", ")) || "Sin jugadores"}</div>
        </div>
      `
    )
    .join("");
}

function formatMatchDate(rawValue) {
  if (!rawValue) return "";

  const value = rawValue.includes("T") ? rawValue : `${rawValue.slice(0, 10)}T${rawValue.slice(11, 16) || "00:00"}`;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return rawValue;

  return date.toLocaleString("es-AR", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function renderMatches(matches) {
  if (!matches.length) {
    matchList.innerHTML = "<li>No hay resultados cargados todavía.</li>";
    return;
  }

  matchList.innerHTML = matches
    .map((match) => {
      const meta = [];
      if (match.played_at) meta.push(formatMatchDate(match.played_at));
      if (match.location) meta.push(`Lugar: ${match.location}`);

      const homePlayers = Array.isArray(match.home_players) ? match.home_players.join(", ") : "";
      const awayPlayers = Array.isArray(match.away_players) ? match.away_players.join(", ") : "";
      const observationText = match.notes ? `Observaciones: ${match.notes}` : "";

      return `
        <li class="match-item">
          <span class="match-result">${esc(match.home_name)} ${match.home_goals} - ${match.away_goals} ${esc(match.away_name)}</span>
          ${meta.length ? `<span class="match-meta">${esc(meta.join(" • "))}</span>` : ""}
          ${homePlayers ? `<span class="match-meta"><strong>${esc(match.home_name)}:</strong> ${esc(homePlayers)}</span>` : ""}
          ${awayPlayers ? `<span class="match-meta"><strong>${esc(match.away_name)}:</strong> ${esc(awayPlayers)}</span>` : ""}
          ${observationText ? `<span class="match-note">${esc(observationText)}</span>` : ""}
        </li>
      `;
    })
    .join("");
}

function renderStandings(standings) {
  if (!standings.length) {
    standingsBody.innerHTML = "<tr><td colspan='10'>Sin resultados todavía</td></tr>";
    return;
  }

  standingsBody.innerHTML = standings
    .map(
      (player) => `
        <tr>
          <td>${player.position}</td>
          <td>${esc(player.player_name)}</td>
          <td>${player.played}</td>
          <td>${player.wins}</td>
          <td>${player.draws}</td>
          <td>${player.losses}</td>
          <td>${player.goals_for}</td>
          <td>${player.goals_against}</td>
          <td>${player.goal_difference}</td>
          <td>${player.points}</td>
        </tr>
      `
    )
    .join("");
}

function populateTeamSelects(teams) {
  const options = teams
    .map((team) => `<option value="${team.id}">${esc(team.name)}</option>`)
    .join("");

  homeTeamSelect.innerHTML = options;
  awayTeamSelect.innerHTML = options;

  if (teams.length > 1) {
    homeTeamSelect.value = String(teams[0].id);
    awayTeamSelect.value = String(teams[1].id);
  }
}

function showAppShell(show) {
  appShell.classList.toggle("hidden", !show);
  groupGate.classList.toggle("hidden", show);
}

async function renderGateSeasons(groupId) {
  selectedGateGroupId = groupId;

  try {
    const currentConfig = await fetchJson(`${apiUrl}/config`);
    const configGroupId = Number(currentConfig.current_group_id || 0);
    if (!configGroupId) {
      if (groupAccess[groupId]) {
        // El token guardado ya no sirve (p. ej. cambió la contraseña).
        saveGroupAccess(groupId, null);
        renderGroupGate(await fetchGroups());
        alert("Este grupo pide la contraseña de nuevo. Entrá con el nombre y la contraseña.");
      }
      gateSeasonSelect.innerHTML = '<option value="">Seleccioná un grupo primero</option>';
      gateSeasonSelect.disabled = true;
      enterAppBtn.disabled = true;
      return;
    }

    const seasons = await fetchJson(`${apiUrl}/seasons`);
    if (!seasons.length) {
      gateSeasonSelect.innerHTML = '<option value="">Sin temporadas</option>';
      gateSeasonSelect.disabled = true;
      enterAppBtn.disabled = true;
      return;
    }

    const selectedGroup = (await fetchGroups()).find((group) => group.id === groupId);
    const groupName = selectedGroup ? selectedGroup.name : "Grupo";

    gateSeasonSelect.innerHTML = seasons
      .map((season) => `<option value="${season.id}">${esc(groupName)} - ${esc(season.name)}</option>`)
      .join("");
    gateSeasonSelect.disabled = false;
    enterAppBtn.disabled = false;

    if (currentConfig.current_season_id) {
      gateSeasonSelect.value = String(currentConfig.current_season_id);
    }
  } catch (error) {
    console.error(error);
    gateSeasonSelect.innerHTML = '<option value="">Error al cargar temporadas</option>';
    gateSeasonSelect.disabled = true;
    enterAppBtn.disabled = true;
  }
}

function renderGroupGate(groups) {
  const visibleGroups = groups.filter((group) => group.name && group.name.toLowerCase() !== "mi grupo");

  if (!visibleGroups.length) {
    groupGateList.innerHTML = '<div class="group-gate-empty">Todavía no hay grupos.</div>';
    gateSeasonSelect.innerHTML = '<option value="">Seleccioná un grupo primero</option>';
    gateSeasonSelect.disabled = true;
    enterAppBtn.disabled = true;
    return;
  }

  groupGateList.innerHTML = visibleGroups
    .map(
      (group) => `
        <button class="group-gate-item" type="button" data-group-id="${group.id}">
          <span>${esc(group.name)}</span>
          <small>${describeGroup(group)}</small>
        </button>
      `
    )
    .join("");

  groupGateList.querySelectorAll(".group-gate-item").forEach((button) => {
    const groupId = Number(button.dataset.groupId);
    const group = groups.find((item) => item.id === groupId);
    if (!group) return;

    button.addEventListener("click", async () => {
      const seasonOptions = [...gateSeasonSelect.options].map((option) => option.textContent).join(" | ");
      if (seasonOptions) {
        button.title = `${group.name} - ${seasonOptions}`;
      }
    });
  });

  groupGateList.querySelectorAll(".group-gate-item").forEach((button) => {
    button.addEventListener("click", async () => {
      const groupId = Number(button.dataset.groupId);
      const group = groups.find((item) => item.id === groupId);
      if (!group) return;

      try {
        // Los visibles se siguen sin contraseña; se pide recién para modificar.
        setDeviceContext(groupId, 0);
        selectedGateGroupId = groupId;
        await renderGateSeasons(groupId);
      } catch (error) {
        alert(error.message);
      }
    });
  });
}

function renderGroups(groups, selectedGroupId) {
  if (!groups.length) {
    groupSelect.innerHTML = '<option value="">Sin grupos</option>';
    return;
  }

  groupSelect.innerHTML = groups
    .map((group) => `<option value="${group.id}">${esc(group.name)}</option>`)
    .join("");
  groupSelect.value = String(selectedGroupId ?? groups[0].id);
}

function renderSeasons(seasons, selectedSeasonId) {
  if (!seasons.length) {
    seasonSelect.innerHTML = '<option value="">Sin temporadas</option>';
    return;
  }

  seasonSelect.innerHTML = seasons
    .map((season) => `<option value="${season.id}">${esc(season.name)}</option>`)
    .join("");
  seasonSelect.value = String(selectedSeasonId ?? seasons[0].id);
}

async function ensureActiveContext() {
  try {
    const config = await fetchJson(`${apiUrl}/config`);
    const hasSelection = Boolean(config.current_group_id && config.current_season_id);
    setDeviceContext(config.current_group_id, config.current_season_id);
    if (!hasSelection) {
      alert("Elegí un grupo y una temporada antes de cargar jugadores o equipos.");
      showAppShell(false);
      return false;
    }
    return true;
  } catch (error) {
    console.error(error);
    return false;
  }
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

function todayForDatetimeLocal() {
  const d = new Date();
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

function applyMatchFormDefaults(matches) {
  const dateInput = document.getElementById("matchDate");
  if (dateInput && !dateInput.value) {
    dateInput.value = todayForDatetimeLocal();
  }

  const locationInput = document.getElementById("matchLocation");
  if (locationInput && !locationInput.value) {
    const lastWithLocation = (matches || []).find((match) => match.location && match.location.trim());
    if (lastWithLocation) {
      locationInput.value = lastWithLocation.location;
    }
  }
}

function renderAccess(config) {
  document.body.classList.toggle("read-only", !config.can_edit);
  readOnlyBanner.classList.toggle("hidden", config.can_edit);
  visibilityBtn.classList.toggle("hidden", !config.can_edit || !config.has_password);
  visibilityBtn.textContent = config.is_public ? "👁 Visible" : "🔒 Invisible";
  visibilityBtn.dataset.public = String(config.is_public);
}

async function unlockCurrentGroup() {
  const password = window.prompt("Ingresá la contraseña del grupo");
  if (!password) return;
  try {
    await loginToGroup({ group_id: deviceContext.groupId, password });
    await loadData();
  } catch (error) {
    alert(error.message);
  }
}

async function toggleVisibility() {
  const makePublic = visibilityBtn.dataset.public !== "true";
  const question = makePublic
    ? "¿Hacer visible el grupo? Cualquiera va a poder ver los jugadores, los partidos y la tabla. Para modificar se sigue necesitando la contraseña."
    : "¿Hacer invisible el grupo? No va a aparecer en la lista y sólo se podrá ver con el nombre y la contraseña.";
  if (!window.confirm(question)) return;
  try {
    await fetchJson(`${apiUrl}/groups/visibility`, {
      method: "POST",
      body: JSON.stringify({ is_public: makePublic }),
    });
    await loadData();
  } catch (error) {
    alert(error.message);
  }
}

async function enterWithPassword() {
  const nameInput = document.getElementById("loginGroupName");
  const passwordInput = document.getElementById("loginGroupPassword");
  const groupName = nameInput.value.trim();
  if (!groupName) {
    alert("Escribí el nombre del grupo.");
    return;
  }
  try {
    const login = await loginToGroup({ group_name: groupName, password: passwordInput.value });
    nameInput.value = "";
    passwordInput.value = "";
    setDeviceContext(login.group_id, login.season_id);
    showAppShell(true);
    await loadData();
  } catch (error) {
    alert(error.message);
  }
}

async function loadData() {
  try {
    const config = await fetchJson(`${apiUrl}/config`);
    // El servidor valida el contexto (p. ej. si la temporada no es del grupo,
    // cae a la primera): guardamos lo que resolvió.
    setDeviceContext(config.current_group_id, config.current_season_id);
    if (!config.current_group_id || !config.current_season_id) {
      showAppShell(false);
      return;
    }

    const [groups, seasons, players, teams, matches, standings, summary] = await Promise.all([
      fetchGroups(),
      fetchJson(`${apiUrl}/seasons`),
      fetchJson(`${apiUrl}/players`),
      fetchJson(`${apiUrl}/teams`),
      fetchJson(`${apiUrl}/matches`),
      fetchJson(`${apiUrl}/standings`),
      fetchJson(`${apiUrl}/summary`),
    ]);

    brandTitle.textContent = config.brand;
    seasonNameEl.textContent = config.season_name;
    seasonInput.value = config.season_name;
    taglineEl.textContent = config.tagline || "Armá equipos, jugá cada fecha y definí al campeón sin planilla.";
    totalPlayersEl.textContent = String(summary.total_players ?? players.length);
    totalTeamsEl.textContent = String(summary.total_teams ?? teams.length);
    totalMatchesEl.textContent = String(summary.total_matches ?? matches.length);
    championNameEl.textContent = summary.champion ? summary.champion.player_name : "Sin resultados";

    renderAccess(config);
    renderGroupGate(groups);
    renderGroups(groups, config.current_group_id);
    renderSeasons(seasons, config.current_season_id);
    renderPlayers(players);
    renderTeams(teams);
    populateTeamSelects(teams);
    renderMatches(matches);
    applyMatchFormDefaults(matches);
    renderStandings(standings);
    shareTeamsBtn.disabled = teams.length === 0;
  } catch (error) {
    console.error(error);
    playerList.innerHTML = "<li>No se pudo conectar con la API.</li>";
  }
}

async function addPlayer() {
  if (!(await ensureActiveContext())) return;

  const name = playerNameInput.value.trim();
  if (!name) return;

  try {
    await fetchJson(`${apiUrl}/players`, {
      method: "POST",
      body: JSON.stringify({ name }),
    });
    playerNameInput.value = "";
    loadData();
  } catch (error) {
    alert(error.message);
  }
}

function parseBulkPlayers(rawText) {
  const lines = rawText
    .split(/\r?\n/)
    .flatMap((line) => line.split(/[;,]/))
    .map((entry) => entry.trim())
    .filter(Boolean)
    .filter((entry) => !/^(?:reenv|forward|fwd)/i.test(entry))
    .map((entry) => entry.replace(/^\s*(?:[-*•]|\d+[.)]|[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+[.)])\s*/i, ""))
    .map((entry) => entry.replace(/^\s*[-*•]\s*/, ""))
    .map((entry) => entry.trim())
    .filter(Boolean);

  return [...new Set(lines)];
}

async function bulkAddPlayers() {
  if (!(await ensureActiveContext())) return;

  const rawText = (bulkPlayersInput.value || "").trim();
  if (!rawText) return;

  const names = parseBulkPlayers(rawText);
  if (!names.length) return;

  let added = 0;
  let skipped = 0;
  for (const name of names) {
    try {
      await fetchJson(`${apiUrl}/players`, {
        method: "POST",
        body: JSON.stringify({ name }),
      });
      added += 1;
    } catch {
      // Ya existe en el grupo (u otro problema puntual): lo salteamos.
      skipped += 1;
    }
  }

  bulkPlayersInput.value = "";
  await loadData();

  const parts = [];
  if (added) parts.push(`${added} jugador${added === 1 ? "" : "es"} agregado${added === 1 ? "" : "s"}`);
  if (skipped) parts.push(`${skipped} ya estaba${skipped === 1 ? "" : "n"} en la lista`);
  if (parts.length) alert(parts.join(" · "));
}

async function copyPlayerList() {
  if (!(await ensureActiveContext())) return;

  try {
    const players = await fetchJson(`${apiUrl}/players`);
    const text = players.map((player) => player.name).join("\n");
    await navigator.clipboard.writeText(text);
    alert("Lista de jugadores copiada para WhatsApp.");
  } catch (error) {
    alert("No se pudo copiar la lista.");
  }
}

async function generateTeams() {
  if (!(await ensureActiveContext())) return;

  const teamSize = Number(teamSizeInput.value || 2);

  try {
    await fetchJson(`${apiUrl}/teams/generate`, {
      method: "POST",
      body: JSON.stringify({ team_size: teamSize }),
    });
    loadData();
  } catch (error) {
    alert(error.message);
  }
}

// Link público fijo (no window.location: en desarrollo sería localhost).
const APP_SHARE_URL = "https://superbalon-mvp-production.up.railway.app/";

function isAndroidWebView() {
  return /; wv\)/.test(navigator.userAgent);
}

async function copyToClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const helper = document.createElement("textarea");
    helper.value = text;
    helper.setAttribute("readonly", "");
    helper.style.position = "fixed";
    helper.style.opacity = "0";
    document.body.appendChild(helper);
    helper.select();
    let copied = false;
    try {
      copied = document.execCommand("copy");
    } catch {
      copied = false;
    }
    helper.remove();
    return copied;
  }
}

// Comparte un texto por el mejor canal disponible:
// 1) app Android con el puente nativo → menú "Compartir" del sistema;
// 2) navegador con Web Share (celulares) → menú nativo;
// 3) navegador sin Web Share (PC) → WhatsApp en otra pestaña;
// 4) WebView viejo sin puente (no puede abrir WhatsApp) → copia al portapapeles.
async function shareText(text) {
  if (window.AndroidShare && typeof window.AndroidShare.share === "function") {
    window.AndroidShare.share(text);
    return;
  }

  if (navigator.share) {
    try {
      await navigator.share({ text });
      return;
    } catch (error) {
      if (error && error.name === "AbortError") return; // el usuario canceló
    }
  }

  if (!isAndroidWebView()) {
    window.open(`https://wa.me/?text=${encodeURIComponent(text)}`, "_blank");
    return;
  }

  if (await copyToClipboard(text)) {
    alert("Mensaje copiado. Pegalo en WhatsApp para compartirlo.");
  } else {
    window.prompt("Copiá este mensaje y pegalo en WhatsApp:", text);
  }
}

function buildInviteText() {
  const lines = [
    "¡Sumate al SUPERBALÓN DE ORO! ⚽🏆",
    "Armamos equipos, cargamos los resultados y vemos quién se lleva la temporada.",
  ];
  const groupName = !appShell.classList.contains("hidden") && groupSelect.selectedOptions[0]?.textContent;
  if (groupName) {
    lines.push(`Entrá al grupo "${groupName}".`);
  }
  const directLink = groupName && visibilityBtn.dataset.public === "true";
  lines.push("", `Entrá acá: ${APP_SHARE_URL}${directLink ? `?grupo=${deviceContext.groupId}` : ""}`);
  return lines.join("\n");
}

function inviteFriends() {
  shareText(buildInviteText());
}

function buildTeamsShareText(teams) {
  const season = seasonNameEl.textContent || "Temporada";
  const appLink = APP_SHARE_URL;
  const lines = [
    `${season}`,
    "",
    "Equipos armados:",
    ...teams.map((team, index) => `${index + 1}. ${team.name}: ${team.players.map((player) => player.name).join(", ") || "Sin jugadores"}`),
    "",
    `Ingresá acá: ${appLink}`,
    "Compartido desde SUPERBALON DE ORO",
  ];
  return lines.join("\n");
}

async function shareTeamsOnWhatsapp() {
  try {
    const teams = await fetchJson(`${apiUrl}/teams`);
    if (!teams.length) {
      alert("Primero armá los equipos para compartirlos.");
      return;
    }

    await shareText(buildTeamsShareText(teams));
  } catch (error) {
    alert("No se pudieron compartir los equipos.");
  }
}

async function saveMatch() {
  if (!(await ensureActiveContext())) return;

  const homeTeamId = Number(homeTeamSelect.value);
  const awayTeamId = Number(awayTeamSelect.value);
  const homeGoals = Number(document.getElementById("homeGoals").value || 0);
  const awayGoals = Number(document.getElementById("awayGoals").value || 0);
  const matchDate = document.getElementById("matchDate").value;
  const matchLocation = document.getElementById("matchLocation").value.trim();
  const matchNotes = document.getElementById("matchNotes").value.trim();

  if (homeTeamId === awayTeamId) {
    alert("Elegí dos equipos distintos.");
    return;
  }

  try {
    await fetchJson(`${apiUrl}/matches`, {
      method: "POST",
      body: JSON.stringify({
        home_team_id: homeTeamId,
        away_team_id: awayTeamId,
        home_goals: homeGoals,
        away_goals: awayGoals,
        match_date: matchDate,
        location: matchLocation,
        notes: matchNotes,
      }),
    });

    document.getElementById("homeGoals").value = 0;
    document.getElementById("awayGoals").value = 0;
    document.getElementById("matchDate").value = "";
    document.getElementById("matchLocation").value = "";
    document.getElementById("matchNotes").value = "";
    loadData();
  } catch (error) {
    alert(error.message);
  }
}

async function createGroup() {
  const name = window.prompt("Nombre del grupo", "Mi grupo");
  if (!name) return;

  const password = window.prompt("Contraseña del grupo (opcional)", "");
  if (password === null) return;
  // Sin contraseña el grupo sólo puede ser visible.
  const isPublic =
    !password.trim() ||
    window.confirm("¿Querés que el grupo sea VISIBLE?\n\nAceptar: cualquiera puede seguir la tabla, sin modificar.\nCancelar: invisible, sólo se ve con la contraseña.");

  try {
    const response = await fetchJson(`${apiUrl}/groups`, {
      method: "POST",
      body: JSON.stringify({ name, password, is_public: isPublic }),
    });
    if (response.has_password) saveGroupAccess(response.id, { token: response.token, name: response.name });
    setDeviceContext(response.id, response.season_id);
    showAppShell(true);
    loadData();
  } catch (error) {
    alert(error.message);
  }
}

async function createGroupFromGate() {
  const name = newGroupNameInput.value.trim();
  const password = newGroupPasswordInput.value.trim();
  if (!name) {
    alert("Poné un nombre para el grupo.");
    return;
  }
  const isPublic = newGroupPublicInput.checked;
  if (!isPublic && !password) {
    alert("Un grupo invisible necesita contraseña. Poné una o marcá el grupo como visible.");
    return;
  }

  try {
    const response = await fetchJson(`${apiUrl}/groups`, {
      method: "POST",
      body: JSON.stringify({ name, password, is_public: isPublic }),
    });
    if (response.has_password) saveGroupAccess(response.id, { token: response.token, name: response.name });
    setDeviceContext(response.id, response.season_id);
    selectedGateGroupId = response.id;
    newGroupNameInput.value = "";
    newGroupPasswordInput.value = "";
    newGroupPublicInput.checked = false;

    const groups = await fetchGroups();
    renderGroupGate(groups);
    await renderGateSeasons(response.id);
  } catch (error) {
    alert(error.message);
  }
}

async function createSeason() {
  const selectedGroupId = Number(groupSelect.value);
  const name = window.prompt("Nombre de la temporada", "Primer Temporada");
  if (!name) return;

  try {
    const season = await fetchJson(`${apiUrl}/seasons`, {
      method: "POST",
      body: JSON.stringify({
        group_id: selectedGroupId || undefined,
        name,
      }),
    });
    setDeviceContext(season.group_id, season.id);
    loadData();
  } catch (error) {
    alert(error.message);
  }
}

async function changeCurrentGroup() {
  const groupId = Number(groupSelect.value);
  if (!groupId) return;

  // Temporada en 0: el servidor resuelve la primera del grupo nuevo.
  setDeviceContext(groupId, 0);
  loadData();
}

async function changeCurrentSeason() {
  const seasonId = Number(seasonSelect.value);
  if (!seasonId) return;

  setDeviceContext(deviceContext.groupId, seasonId);
  loadData();
}

async function returnToGroupSelection() {
  setDeviceContext(0, 0);

  selectedGateGroupId = null;
  gateSeasonSelect.innerHTML = '<option value="">Seleccioná un grupo primero</option>';
  gateSeasonSelect.disabled = true;
  enterAppBtn.disabled = true;

  try {
    const groups = await fetchGroups();
    renderGroupGate(groups);
  } catch (error) {
    console.error(error);
  }

  showAppShell(false);
}

async function clearPlayersList() {
  if (!(await ensureActiveContext())) return;

  const confirmed = window.confirm("Se van a borrar todos los jugadores, equipos y partidos de la temporada actual. ¿Continuás?");
  if (!confirmed) return;

  try {
    await fetchJson(`${apiUrl}/players`, {
      method: "DELETE",
    });
    loadData();
  } catch (error) {
    alert(error.message);
  }
}


document.getElementById("addPlayerBtn").addEventListener("click", addPlayer);
document.getElementById("bulkAddPlayersBtn").addEventListener("click", bulkAddPlayers);
document.getElementById("copyPlayersBtn").addEventListener("click", copyPlayerList);
document.getElementById("generateTeamsBtn").addEventListener("click", generateTeams);
document.getElementById("shareTeamsBtn").addEventListener("click", shareTeamsOnWhatsapp);
document.getElementById("saveMatchBtn").addEventListener("click", saveMatch);
document.getElementById("unlockBtn").addEventListener("click", unlockCurrentGroup);
document.getElementById("loginGroupBtn").addEventListener("click", enterWithPassword);
visibilityBtn.addEventListener("click", toggleVisibility);
changeGroupBtn.addEventListener("click", returnToGroupSelection);
document.querySelectorAll("[data-invite]").forEach((button) => button.addEventListener("click", inviteFriends));
groupSelect.addEventListener("change", changeCurrentGroup);
seasonSelect.addEventListener("change", changeCurrentSeason);
newGroupBtn.addEventListener("click", createGroup);
newSeasonBtn.addEventListener("click", createSeason);
createGroupGateBtn.addEventListener("click", createGroupFromGate);
enterAppBtn.addEventListener("click", async () => {
  const groupId = Number(selectedGateGroupId || groupSelect.value || 0);
  const seasonId = Number(gateSeasonSelect.value || 0);

  if (!groupId || !seasonId) {
    alert("Elegí primero un grupo y una temporada.");
    return;
  }

  try {
    setDeviceContext(groupId, seasonId);
    showAppShell(true);
    await loadData();
  } catch (error) {
    alert(error.message);
  }
});
document.getElementById("saveSeasonBtn").addEventListener("click", async () => {
  const newSeason = seasonInput.value.trim();
  if (!newSeason) return;

  try {
    await fetchJson(`${apiUrl}/config`, {
      method: "POST",
      body: JSON.stringify({ season_name: newSeason }),
    });
    loadData();
  } catch (error) {
    alert(error.message);
  }
});

gateSeasonSelect.addEventListener("change", () => {
  const seasonId = Number(gateSeasonSelect.value || 0);
  enterAppBtn.disabled = !seasonId;
});

playerNameInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter") addPlayer();
});

(async function bootstrap() {
  try {
    // Link directo a un grupo visible: /?grupo=ID
    const linkedGroupId = Number(new URLSearchParams(window.location.search).get("grupo")) || 0;
    if (linkedGroupId) {
      if (linkedGroupId !== deviceContext.groupId) setDeviceContext(linkedGroupId, 0);
      window.history.replaceState(null, "", window.location.pathname);
    }
    const groups = await fetchGroups();
    renderGroupGate(groups);
    if (!deviceContext.groupId) {
      showAppShell(false);
      return;
    }
    const previousGroupId = deviceContext.groupId;
    const config = await fetchJson(`${apiUrl}/config`);
    setDeviceContext(config.current_group_id, config.current_season_id);
    if (config.current_group_id && config.current_season_id) {
      showAppShell(true);
      await loadData();
      return;
    }
    showAppShell(false);
    // Dispositivos que ya usaban un grupo con contraseña, o link a uno invisible.
    saveGroupAccess(previousGroupId, null);
    document.getElementById("loginNotice").classList.remove("hidden");
  } catch (error) {
    console.error(error);
    showAppShell(false);
  }
})();
