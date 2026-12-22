/* Shelf library: movies, shows, profiles, watchlist, progress, VLC handoff
   and the inbuilt player. Every optional field is tolerated. */

(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const UI = window.ShelfUI || {
    toast: () => ({ update() {}, close() {} }),
    notify() {},
    watchDownloads() {},
  };

  const state = {
    movies: [],
    shows: [],
    playables: new Map(),
    showsById: new Map(),
    view: "home",
    query: "",
    profiles: [],
    avatars: [],
    activeProfile: null,
    profileState: { progress: {}, list: [], watched: {} },
    settings: { player: "vlc" },
    detailItem: null,
    detail: null,
    detailFocus: null,
    detailSeason: null,
    playerFocus: null,
    player: {
      item: null,
      detail: null,
      tracks: { audio: [], subtitles: [] },
      session: null,
      hls: null,
      audioIndex: 0,
      subIndex: null,
      offset: 0,
      startAt: 0,
      hlsMode: false,
      seekTarget: null,
      seekTimer: null,
      sessionSeq: 0,
      sessionChain: Promise.resolve(),
      token: 0,
      error: false,
      closing: false,
      progressTimer: null,
    },
  };

  const detailCache = new Map();
  const shell = $("app-shell");

  const els = {
    loading: $("loading"),
    viewRoot: $("view-root"),
    grid: $("grid"),
    empty: $("empty"),
    emptyTitle: $("empty-title"),
    emptyText: $("empty-text"),
    noMatch: $("no-match"),
    fatal: $("fatal"),
    fatalReason: $("fatal-reason"),
    filter: $("filter"),
    viewTitle: $("view-title"),
    railCount: $("rail-count"),
    railStatus: $("rail-status"),
    railStatusText: $("rail-status-text"),
    connStatus: $("conn-status"),
    connText: $("conn-text"),
    profileSwitch: $("profile-switch"),
    railAvatar: $("rail-avatar"),
    railName: $("rail-name"),
    gate: $("profile-gate"),
    gateTitle: $("gate-title"),
    gateSub: $("gate-sub"),
    profileList: $("profile-list"),
    profileForm: $("profile-form"),
    profileFormTitle: $("profile-form-title"),
    profileAdd: $("profile-add"),
    profileName: $("profile-name"),
    avatarOptions: $("avatar-options"),
    profileCancel: $("profile-cancel"),
    profileSubmit: $("profile-submit"),
    profileStatus: $("profile-status"),
    banner: $("banner"),
    bannerTrack: $("banner-track"),
    bannerDots: $("banner-dots"),
    bannerPrev: $("banner-prev"),
    bannerNext: $("banner-next"),
    homeRows: $("home-rows"),
    detailLayer: $("detail-layer"),
    detail: $("detail"),
    detailArt: $("detail-art"),
    detailTitle: $("detail-title"),
    detailMeta: $("detail-meta"),
    detailRatings: $("detail-ratings"),
    detailGenres: $("detail-genres"),
    detailPoster: $("detail-poster"),
    detailOverview: $("detail-overview"),
    detailPeople: $("detail-people"),
    detailTrailer: $("detail-trailer"),
    detailFacts: $("detail-facts"),
    detailTracks: $("detail-tracks"),
    detailAudio: $("detail-audio"),
    detailSubs: $("detail-subs"),
    detailNote: $("detail-note"),
    detailPlay: $("detail-play"),
    detailPlayLabel: $("detail-play-label"),
    detailList: $("detail-list"),
    detailWatched: $("detail-watched"),
    detailBack: $("detail-back"),
    detailEpisodes: $("detail-episodes"),
    detailEpisodesTitle: $("detail-episodes-title"),
    detailSeason: $("detail-season"),
    episodeList: $("episode-list"),
    vlcLayer: $("vlc-layer"),
    vlcName: $("vlc-name"),
    vlcHelp: $("vlc-help"),
    vlcRetry: $("vlc-retry"),
    vlcPlaylist: $("vlc-playlist"),
    vlcInbuilt: $("vlc-inbuilt"),
    vlcClose: $("vlc-close"),
    player: $("player"),
    video: $("video"),
    playerTitle: $("player-title"),
    playerSub: $("player-sub"),
    playToggle: $("play-toggle"),
    playIcon: $("play-icon"),
    back10: $("back10"),
    fwd10: $("fwd10"),
    cur: $("cur"),
    dur: $("dur"),
    timeline: $("timeline"),
    timelineBuffer: $("timeline-buffer"),
    timelineFill: $("timeline-fill"),
    timelineThumb: $("timeline-thumb"),
    volume: $("volume"),
    mute: $("mute"),
    muteIcon: $("mute-icon"),
    speed: $("speed"),
    audio: $("audio"),
    audioWrap: $("audio-wrap"),
    subs: $("subs"),
    subsWrap: $("subs-wrap"),
    aspect: $("aspect"),
    pip: $("pip"),
    fullscreen: $("fullscreen"),
    closePlayer: $("close-player"),
    buffering: $("buffering"),
    shortcuts: $("shortcuts"),
    playerError: $("player-error"),
    playerErrorReason: $("player-error-reason"),
    playerFallback: $("player-fallback"),
    retry: $("retry"),
  };

  /* ---------- formatting ---------- */

  function clock(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
  }

  function runtime(seconds) {
    const total = Math.floor(Number(seconds) || 0);
    if (!total) return "";
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    if (!h) return `${m}m`;
    return `${h}h ${String(m).padStart(2, "0")}m`;
  }

  function bytes(n) {
    const value = Number(n);
    if (!Number.isFinite(value) || value <= 0) return "";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let size = value;
    let i = 0;
    while (size >= 1024 && i < units.length - 1) { size /= 1024; i += 1; }
    return `${size < 10 && i > 0 ? size.toFixed(1) : Math.round(size)} ${units[i]}`;
  }

  const codec = (value) => (typeof value === "string" && value ? value.toUpperCase() : "");
  const text = (value) => (typeof value === "string" && value.trim() ? value.trim() : null);
  const strings = (value) => Array.isArray(value)
    ? value.filter((entry) => typeof entry === "string" && entry.trim()).map((entry) => entry.trim())
    : [];
  const rating = (value) => {
    const number = Number(value);
    return Number.isFinite(number) && number > 0 ? number : null;
  };

  function metaLine(item) {
    const parts = [];
    if (item.year) parts.push(String(item.year));
    if (item.kind === "series" && item.episodeCount) {
      parts.push(`${item.episodeCount} episode${item.episodeCount === 1 ? "" : "s"}`);
    }
    const length = runtime(item.duration);
    if (length) parts.push(length);
    if (item.certification) parts.push(item.certification);
    return parts.join(" · ");
  }

  function ratingEntries(item) {
    const entries = [];
    if (item.rtRating) entries.push(["RT", item.rtRating]);
    if (item.tmdbRating) entries.push(["TMDB", item.tmdbRating.toFixed(1)]);
    return entries;
  }

  function badgeRating(item) {
    if (item.rtRating) return String(item.rtRating);
    return item.tmdbRating ? item.tmdbRating.toFixed(1) : "";
  }

  const LANG_ALIASES = {
    en: "en", eng: "en", english: "en",
    hi: "hi", hin: "hi", hindi: "hi",
    mr: "mr", mar: "mr", marathi: "mr",
  };

  function langCode(value) {
    const raw = String(value || "").trim().toLowerCase();
    if (!raw) return "";
    if (LANG_ALIASES[raw]) return LANG_ALIASES[raw];
    const first = raw.split(/[-_ ]+/)[0];
    return LANG_ALIASES[first] || first.slice(0, 2);
  }

  function targetLanguages(item) {
    const original = langCode(item && item.originalLanguage);
    if (original === "hi") return { audio: "hi", subtitle: "en" };
    if (original === "mr") return { audio: "mr", subtitle: "en" };
    return { audio: "en", subtitle: "en" };
  }

  function pickTrack(tracks, lang) {
    if (!Array.isArray(tracks) || !lang) return -1;
    for (const track of tracks) {
      if (track && langCode(track.lang) === lang) {
        return Number.isInteger(track.index) ? track.index : tracks.indexOf(track);
      }
    }
    for (const track of tracks) {
      const raw = String((track && track.title) || "").toLowerCase();
      if (lang === "hi" && raw.includes("hindi")) return track.index;
      if (lang === "mr" && raw.includes("marathi")) return track.index;
      if (lang === "en" && raw.includes("english")) return track.index;
    }
    return -1;
  }

  function defaultSelection(item, tracks) {
    const want = targetLanguages(item);
    const audioTracks = (tracks && tracks.audio) || [];
    const subTracks = (tracks && tracks.subtitles) || [];
    let audio = pickTrack(audioTracks, want.audio);
    if (audio < 0) audio = audioTracks[0] ? audioTracks[0].index : 0;
    let subtitle = pickTrack(subTracks, want.subtitle);
    if (subtitle < 0) subtitle = null;
    return { audio, subtitle };
  }

  function normalizeItem(value) {
    if (!value || typeof value !== "object") return null;
    const id = typeof value.id === "string" ? value.id : "";
    if (!id) return null;
    const year = Number(value.year);
    const duration = Number(value.duration);
    const size = Number(value.size);
    const season = Number(value.season);
    const episode = Number(value.episode);
    return {
      id,
      title: typeof value.title === "string" && value.title.trim() ? value.title.trim() : "Untitled",
      year: Number.isFinite(year) && year > 1800 ? year : null,
      kind: value.kind === "series" ? "series" : "movie",
      size: Number.isFinite(size) && size > 0 ? size : null,
      mtime: Number.isFinite(Number(value.mtime)) ? Number(value.mtime) : 0,
      duration: Number.isFinite(duration) && duration > 0 ? duration : null,
      container: typeof value.container === "string" ? value.container.toLowerCase() : "",
      videoCodec: typeof value.videoCodec === "string" ? value.videoCodec.toLowerCase() : "",
      audioTracks: Math.max(0, Math.floor(Number(value.audioTracks) || 0)),
      subtitleTracks: Math.max(0, Math.floor(Number(value.subtitleTracks) || 0)),
      poster: text(value.poster),
      backdrop: text(value.backdrop),
      description: text(value.description),
      genres: strings(value.genres),
      tmdbRating: rating(value.tmdbRating),
      rtRating: text(value.rtRating),
      certification: text(value.certification),
      director: strings(value.director),
      cast: strings(value.cast),
      trailer: text(value.trailer),
      originalLanguage: text(value.originalLanguage) ? text(value.originalLanguage).toLowerCase() : null,
      playableDirect: value.playableDirect === true,
      season: Number.isFinite(season) && season > 0 ? season : null,
      episode: Number.isFinite(episode) && episode > 0 ? episode : null,
      episodeTitle: text(value.episodeTitle),
      showTitle: text(value.showTitle),
      showId: text(value.showId),
      episodeCount: Number.isFinite(Number(value.episodeCount)) ? Number(value.episodeCount) : 0,
      seasons: null,
    };
  }

  function normalizeShow(value) {
    const base = normalizeItem(value);
    if (!base) return null;
    base.kind = "series";
    base.seasons = Array.isArray(value.seasons)
      ? value.seasons.map((season) => ({
          season: Number(season.season) || 1,
          episodes: (Array.isArray(season.episodes) ? season.episodes : [])
            .map(normalizeItem).filter(Boolean),
        })).filter((season) => season.episodes.length)
      : [];
    base.episodeCount = Number(value.episodeCount) || base.seasons.reduce((n, s) => n + s.episodes.length, 0);
    return base;
  }

  function normalizeTrack(value, index) {
    const track = value && typeof value === "object" ? value : {};
    const given = Number(track.index);
    const channels = Number(track.channels);
    return {
      index: Number.isInteger(given) && given >= 0 ? given : index,
      lang: typeof track.lang === "string" ? track.lang : "",
      title: typeof track.title === "string" ? track.title : "",
      codec: typeof track.codec === "string" ? track.codec : "",
      channels: Number.isFinite(channels) && channels > 0 ? channels : 0,
    };
  }

  function fallbackTracks(item) {
    return {
      audio: Array.from({ length: item.audioTracks || 0 }, (_, i) => normalizeTrack({}, i)),
      subtitles: Array.from({ length: item.subtitleTracks || 0 }, (_, i) => normalizeTrack({}, i)),
    };
  }

  async function failure(response) {
    try {
      const body = await response.json();
      if (body && typeof body.detail === "string") return body.detail;
    } catch { /* not JSON */ }
    return `Request failed (${response.status})`;
  }

  async function fetchDetail(item) {
    if (detailCache.has(item.id)) return detailCache.get(item.id);
    const response = await fetch(`/api/media/${encodeURIComponent(item.id)}`, {
      headers: { Accept: "application/json" },
    });
    if (!response.ok) throw new Error(await failure(response));
    const data = await response.json();
    const body = data && typeof data === "object" ? data : {};
    const base = normalizeItem(body.item) || item;
    const rawTracks = body.tracks && typeof body.tracks === "object" ? body.tracks : {};
    const fallback = fallbackTracks(base);
    const detail = {
      item: base,
      tracks: {
        audio: Array.isArray(rawTracks.audio) ? rawTracks.audio.map(normalizeTrack) : fallback.audio,
        subtitles: Array.isArray(rawTracks.subtitles) ? rawTracks.subtitles.map(normalizeTrack) : fallback.subtitles,
      },
      directUrl: typeof body.directUrl === "string" && body.directUrl
        ? body.directUrl
        : `/api/stream/${encodeURIComponent(item.id)}`,
      hlsUrl: typeof body.hlsUrl === "string" && body.hlsUrl ? body.hlsUrl : null,
    };
    detailCache.set(item.id, detail);
    return detail;
  }

  /* ---------- art ---------- */

  function mediaUrl(url) {
    if (!url) return null;
    if (url.startsWith("/")) return url;
    if (/^https?:\/\//i.test(url)) return `/api/art?u=${encodeURIComponent(url)}`;
    return null;
  }

  function artworkId(item) {
    if (item && item.seasons) {
      for (const season of item.seasons) {
        if (season.episodes && season.episodes.length) return season.episodes[0].id;
      }
    }
    return item ? item.id : "";
  }

  function posterFallback(item) {
    return `/api/poster/${encodeURIComponent(artworkId(item))}.svg`;
  }

  function backdropFallback(item) {
    return `/api/backdrop/${encodeURIComponent(artworkId(item))}.svg`;
  }

  function posterSources(item) {
    const remote = mediaUrl(item.poster);
    if (remote) return { primary: remote, fallback: posterFallback(item) };
    // no catalogue poster: use a cached video frame, then the generated card
    if (item.container) {
      return { primary: `/api/thumb/${encodeURIComponent(item.id)}.jpg`, fallback: posterFallback(item) };
    }
    return { primary: posterFallback(item), fallback: posterFallback(item) };
  }

  function art(img, preferred, fallback, alt) {
    img.alt = alt || "";
    img.onerror = () => {
      img.onerror = null;
      if (img.src !== fallback) img.src = fallback;
    };
    img.src = preferred || fallback;
  }

  /* ---------- connection ---------- */

  function setConnection(ok, message) {
    state.connection = ok;
    els.railStatus.dataset.state = ok ? "ok" : "bad";
    els.railStatusText.textContent = message || (ok ? "Connected" : "Server offline");
    if (els.connStatus) els.connStatus.dataset.state = ok ? "ok" : "bad";
    if (els.connText) els.connText.textContent = ok ? "Connected" : "Offline";
  }

  /* ---------- profiles ---------- */

  function progressEntries() {
    const progress = state.profileState.progress || {};
    return Object.entries(progress)
      .filter(([id, entry]) => entry && state.playables.has(id))
      .map(([id, entry]) => ({ item: state.playables.get(id), ...entry }))
      .sort((a, b) => (b.updated || 0) - (a.updated || 0));
  }

  function progressFor(id) {
    const entry = (state.profileState.progress || {})[id];
    if (!entry || !entry.duration) return null;
    const ratio = Math.min(1, Math.max(0, entry.position / entry.duration));
    if (ratio < 0.01 || ratio >= 0.96) return null;
    return { position: entry.position, duration: entry.duration, ratio };
  }

  function isWatched(id) {
    return Boolean((state.profileState.watched || {})[id]);
  }

  function inList(id) {
    return (state.profileState.list || []).includes(id);
  }

  function resumePosition(item) {
    const p = progressFor(item.id);
    if (!p) return 0;
    return p.position > 5 && p.position < p.duration - 10 ? p.position : 0;
  }

  async function toggleList(id, title) {
    if (!state.activeProfile) return;
    const pid = state.activeProfile.id;
    const adding = !inList(id);
    try {
      const response = await fetch(
        `/api/profiles/${encodeURIComponent(pid)}/list/${encodeURIComponent(id)}`,
        { method: adding ? "PUT" : "DELETE" }
      );
      if (!response.ok) throw new Error(await failure(response));
      const next = await response.json();
      state.profileState = mergeState(next);
      UI.toast(adding ? `Added to Watchlist${title ? ` · ${title}` : ""}` : "Removed from Watchlist", {
        tone: adding ? "ok" : "info",
      });
      syncListButtons();
      if (state.view === "list" || state.view === "home") renderView();
    } catch (error) {
      UI.toast(error && error.message ? error.message : "Could not update Watchlist", { tone: "bad" });
    }
  }

  function mergeState(next) {
    const base = state.profileState || {};
    return {
      progress: next && next.progress && typeof next.progress === "object" ? next.progress : base.progress || {},
      list: Array.isArray(next && next.list) ? next.list : base.list || [],
      watched: next && next.watched && typeof next.watched === "object" ? next.watched : base.watched || {},
    };
  }

  async function saveProgress(item, position, duration, options = {}) {
    if (!state.activeProfile || !item) return;
    const pid = state.activeProfile.id;
    const pos = Math.max(0, Number(position) || 0);
    const dur = Math.max(0, Number(duration) || item.duration || 0);
    const ratio = dur > 0 ? pos / dur : 0;
    const progress = state.profileState.progress;
    const watched = state.profileState.watched;
    if (dur > 0 && ratio >= 0.95) {
      delete progress[item.id];
      watched[item.id] = Date.now() / 1000;
    } else if (pos < 5 && ratio < 0.02) {
      delete progress[item.id];
    } else if (ratio > 0.01 || pos > 5) {
      delete watched[item.id];
      progress[item.id] = {
        position: pos,
        duration: dur,
        updated: Date.now() / 1000,
      };
    }
    try {
      await fetch(
        `/api/profiles/${encodeURIComponent(pid)}/progress/${encodeURIComponent(item.id)}`,
        {
          method: "PUT",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ position: pos, duration: dur }),
          keepalive: Boolean(options.keepalive),
        }
      );
    } catch { /* offline; local state keeps the resume point for this session */ }
  }

  function renderProfileChip() {
    const profile = state.activeProfile;
    if (!profile) return;
    els.railAvatar.src = `/api/avatar/${encodeURIComponent(profile.avatar)}.svg`;
    els.railAvatar.alt = "";
    els.railName.textContent = profile.name;
  }

  function showGate(forceForm = false) {
    els.gate.hidden = false;
    shell.inert = true;
    document.body.classList.add("locked");
    const none = state.profiles.length === 0;
    els.gateTitle.textContent = none ? "Create your profile" : "Who's watching?";
    els.gateSub.textContent = none
      ? "Pick a name and a fun avatar. Progress and Watch List stay separate for every profile."
      : "Pick a profile to keep your list and progress separate.";

    els.profileList.replaceChildren();
    for (const profile of state.profiles) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "profile-card";
      if (state.activeProfile && state.activeProfile.id === profile.id) {
        button.classList.add("is-active");
      }
      button.setAttribute("role", "listitem");
      button.setAttribute("aria-label", `Continue as ${profile.name}`);
      const wrap = document.createElement("span");
      wrap.className = "profile-avatar";
      const img = document.createElement("img");
      img.src = `/api/avatar/${encodeURIComponent(profile.avatar)}.svg`;
      img.alt = "";
      img.loading = "lazy";
      wrap.appendChild(img);
      const name = document.createElement("span");
      name.className = "profile-name";
      name.textContent = profile.name;
      button.append(wrap, name);
      button.addEventListener("click", () => chooseProfile(profile));
      els.profileList.appendChild(button);
    }
    els.profileAdd.hidden = none || state.profiles.length >= 8;
    els.profileForm.hidden = !forceForm && !none;
    els.profileStatus.textContent = "";
    if (!forceForm && !none) {
      els.profileAdd.hidden = false;
    }
    if (!els.profileForm.hidden) buildAvatarPicker();
    const target = none || forceForm
      ? els.profileName
      : (els.profileList.querySelector(".profile-card") || els.profileAdd);
    if (target && typeof target.focus === "function") {
      window.setTimeout(() => target.focus(), 40);
    }
  }

  function hideGate() {
    els.gate.hidden = true;
    shell.inert = false;
    document.body.classList.remove("locked");
  }

  let pickedAvatar = "fox";

  function buildAvatarPicker() {
    pickedAvatar = state.avatars.includes(pickedAvatar) ? pickedAvatar : (state.avatars[0] || "fox");
    els.avatarOptions.replaceChildren();
    for (const name of state.avatars) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "avatar-choice";
      button.dataset.avatar = name;
      button.setAttribute("aria-pressed", String(name === pickedAvatar));
      button.setAttribute("aria-label", `${name} avatar`);
      const img = document.createElement("img");
      img.src = `/api/avatar/${encodeURIComponent(name)}.svg`;
      img.alt = "";
      button.appendChild(img);
      button.addEventListener("click", () => {
        pickedAvatar = name;
        for (const choice of els.avatarOptions.children) {
          choice.setAttribute("aria-pressed", String(choice.dataset.avatar === name));
        }
      });
      els.avatarOptions.appendChild(button);
    }
  }

  async function chooseProfile(profile) {
    state.activeProfile = profile;
    try { localStorage.setItem("shelf.profile", profile.id); } catch { /* storage blocked */ }
    try {
      const response = await fetch(`/api/profiles/${encodeURIComponent(profile.id)}/state`, {
        headers: { Accept: "application/json" },
      });
      if (!response.ok) throw new Error(await failure(response));
      state.profileState = mergeState(await response.json());
    } catch {
      state.profileState = { progress: {}, list: [], watched: {} };
    }
    hideGate();
    renderProfileChip();
    if (state.loaded) renderView();
  }

  async function loadProfiles() {
    try {
      const response = await fetch("/api/profiles", { headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error(await failure(response));
      const data = await response.json();
      state.profiles = Array.isArray(data.profiles) ? data.profiles : [];
      state.avatars = Array.isArray(data.avatars) && data.avatars.length
        ? data.avatars
        : ["fox", "panda", "cat", "robot", "alien", "ghost", "bear", "rocket"];
    } catch {
      state.profiles = [];
      state.avatars = ["fox", "panda", "cat", "robot", "alien", "ghost", "bear", "rocket"];
    }
    let saved = "";
    try { saved = localStorage.getItem("shelf.profile") || ""; } catch { saved = ""; }
    const found = state.profiles.find((p) => p.id === saved);
    if (found) {
      await chooseProfile(found);
    } else {
      state.activeProfile = null;
      showGate();
    }
  }

  function wireProfiles() {
    els.profileAdd.addEventListener("click", () => {
      els.profileForm.hidden = false;
      els.profileAdd.hidden = true;
      els.profileName.value = "";
      els.profileStatus.textContent = "";
      pickedAvatar = state.avatars[0] || "fox";
      buildAvatarPicker();
      els.profileName.focus();
    });
    els.profileCancel.addEventListener("click", () => {
      els.profileForm.hidden = true;
      els.profileAdd.hidden = state.profiles.length === 0;
      const first = els.profileList.querySelector(".profile-card");
      if (first) first.focus();
    });
    els.profileForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const name = els.profileName.value.trim();
      if (!name) {
        els.profileStatus.textContent = "Enter a profile name";
        els.profileName.focus();
        return;
      }
      els.profileSubmit.disabled = true;
      els.profileStatus.textContent = "Creating…";
      try {
        const response = await fetch("/api/profiles", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ name, avatar: pickedAvatar }),
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
          els.profileStatus.textContent = body.detail || "Could not create the profile";
          return;
        }
        state.profiles = Array.isArray(body.profiles) ? body.profiles : state.profiles;
        const created = body.profile || state.profiles[state.profiles.length - 1];
        els.profileForm.hidden = true;
        if (created) await chooseProfile(created);
      } catch {
        els.profileStatus.textContent = "Cannot reach the server";
      } finally {
        els.profileSubmit.disabled = false;
      }
    });
    els.profileSwitch.addEventListener("click", () => showGate());
  }

  /* ---------- library ---------- */

  function setLoading(on) {
    els.loading.hidden = !on;
    els.viewRoot.hidden = on;
  }

  function showFatal(message) {
    setLoading(false);
    els.viewRoot.hidden = true;
    els.fatal.hidden = false;
    els.fatalReason.textContent = message || "The server did not answer.";
    setConnection(false, "Server offline");
  }

  let libraryPromise = null;

  async function loadLibrary() {
    if (libraryPromise) return libraryPromise;
    els.fatal.hidden = true;
    setLoading(true);
    els.noMatch.hidden = true;
    libraryPromise = (async () => {
      try {
        const response = await fetch("/api/library", { headers: { Accept: "application/json" } });
        if (!response.ok) throw new Error(await failure(response));
        const data = await response.json();
        const rawMovies = Array.isArray(data.movies)
          ? data.movies
          : (Array.isArray(data.items) ? data.items.filter((it) => it.kind === "movie") : []);
        state.movies = rawMovies.map(normalizeItem).filter(Boolean);
        state.shows = (Array.isArray(data.shows) ? data.shows : []).map(normalizeShow).filter(Boolean);
        state.playables = new Map();
        state.showsById = new Map();
        for (const movie of state.movies) state.playables.set(movie.id, movie);
        for (const show of state.shows) {
          state.showsById.set(show.id, show);
          for (const season of show.seasons) {
            for (const episode of season.episodes) {
              episode.season = episode.season || season.season;
              state.playables.set(episode.id, episode);
            }
          }
        }
        state.loaded = true;
        setConnection(true, "Connected");
        els.loading.hidden = true;
        renderView();
      } catch (error) {
        libraryPromise = null;
        showFatal(error && error.message ? error.message : "The server did not answer.");
      }
    })();
    return libraryPromise;
  }

  /* ---------- cards & views ---------- */

  function cardProgress(item) {
    if (state.playables.has(item.id)) {
      const p = progressFor(item.id);
      if (p) return p;
    }
    if (item.seasons) {
      let best = null;
      for (const season of item.seasons) {
        for (const episode of season.episodes) {
          const p = progressFor(episode.id);
          if (p && (!best || (state.profileState.progress[episode.id].updated || 0) > (best.updated || 0))) {
            best = { ...p, updated: state.profileState.progress[episode.id].updated || 0 };
          }
        }
      }
      if (best) return best;
    }
    return null;
  }

  function cardTitle(item) {
    if (item.season && item.episode && item.showTitle) {
      return `${item.showTitle} · S${String(item.season).padStart(2, "0")}E${String(item.episode).padStart(2, "0")}`;
    }
    return item.title;
  }

  function cardSub(item) {
    const parts = [];
    if (item.seasons) {
      const count = item.episodeCount || 0;
      parts.push(count ? `${count} episode${count === 1 ? "" : "s"}` : "Series");
      if (item.year) parts.unshift(String(item.year));
    } else if (item.season && item.episode) {
      const p = progressFor(item.id);
      if (p) parts.push(`Resume ${clock(p.position)}`);
      else if (runtime(item.duration)) parts.push(runtime(item.duration));
      else parts.push(`S${item.season} E${item.episode}`);
    } else {
      if (item.year) parts.push(String(item.year));
      const p = progressFor(item.id);
      if (p) parts.push(`Resume ${clock(p.position)}`);
      else if (runtime(item.duration)) parts.push(runtime(item.duration));
      else parts.push("Movie");
    }
    return parts.join(" · ");
  }

  function card(item) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "card";
    button.dataset.id = item.id;
    const isShow = Boolean(item.seasons);
    button.setAttribute(
      "aria-label",
      `Open ${cardTitle(item)}${item.year ? `, ${item.year}` : ""}${isShow ? ", series" : ""}`
    );

    const poster = document.createElement("span");
    poster.className = "poster";
    const img = document.createElement("img");
    img.loading = "lazy";
    img.decoding = "async";
    const sources = posterSources(item);
    art(img, sources.primary, sources.fallback);
    poster.appendChild(img);

    const badge = badgeRating(item);
    if (badge) {
      const score = document.createElement("span");
      score.className = "card-rating";
      score.textContent = badge;
      poster.appendChild(score);
    }
    if (isShow) {
      const tag = document.createElement("span");
      tag.className = "card-kind";
      tag.textContent = "Series";
      poster.appendChild(tag);
    }
    const p = cardProgress(item);
    if (p) {
      const bar = document.createElement("span");
      bar.className = "card-progress";
      const fill = document.createElement("i");
      fill.style.width = `${Math.round(p.ratio * 100)}%`;
      bar.appendChild(fill);
      poster.appendChild(bar);
    }

    const title = document.createElement("span");
    title.className = "card-title";
    title.textContent = cardTitle(item);

    const sub = document.createElement("span");
    sub.className = "card-sub";
    sub.textContent = cardSub(item);

    button.append(poster, title, sub);
    button.addEventListener("click", () => {
      if (isShow) openDetail(item);
      else if (item.season) openDetail(item);
      else openDetail(item);
    });

    // a button cannot nest inside the card button, so both sit in one shell
    const shellEl = document.createElement("div");
    shellEl.className = "card-shell";
    const del = document.createElement("button");
    del.type = "button";
    del.className = "card-delete";
    del.setAttribute("aria-label", `Delete ${cardTitle(item)} from Shelf`);
    del.title = "Delete from Shelf";
    del.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12"/></svg>';
    del.addEventListener("click", () => confirmDelete(item, isShow));
    shellEl.append(button, del);
    return shellEl;
  }

  function sizeText(n) {
    return UI.formatBytes ? UI.formatBytes(n) : `${Math.round(n / 1048576)} MB`;
  }

  function confirmDelete(item, isShow) {
    const dialog = $("delete-dialog");
    const confirmBtn = $("delete-confirm");
    const count = isShow ? item.episodeCount || 0 : 0;
    $("delete-name").textContent = cardTitle(item);
    $("delete-help").textContent = isShow
      ? `All ${count} episode${count === 1 ? "" : "s"}${item.size ? ` (${sizeText(item.size)})` : ""} will be removed from the server's disk. This cannot be undone.`
      : `The file${item.size ? ` (${sizeText(item.size)})` : ""} will be removed from the server's disk. This cannot be undone.`;
    confirmBtn.disabled = false;
    confirmBtn.textContent = "Delete";
    $("delete-cancel").onclick = () => dialog.close();
    dialog.onclick = (event) => { if (event.target === dialog) dialog.close(); };
    confirmBtn.onclick = async () => {
      confirmBtn.disabled = true;
      confirmBtn.textContent = "Deleting…";
      try {
        const response = await fetch(`/api/library/${encodeURIComponent(item.id)}`, { method: "DELETE" });
        if (!response.ok) throw new Error(await failure(response));
        const body = await response.json().catch(() => ({}));
        dialog.close();
        UI.toast(`Deleted · ${cardTitle(item)}${body.freed ? ` · ${sizeText(body.freed)} freed` : ""}`, { tone: "ok", ttl: 5000 });
        libraryPromise = null;
        await loadLibrary();
      } catch (error) {
        confirmBtn.disabled = false;
        confirmBtn.textContent = "Delete";
        UI.toast(error && error.message ? error.message : "Could not delete", { tone: "bad" });
      }
    };
    dialog.showModal();
  }

  function showEmpty(title, body, showLink) {
    els.empty.hidden = false;
    els.emptyTitle.textContent = title;
    els.emptyText.textContent = body;
    const link = els.empty.querySelector("a");
    if (link) link.hidden = !showLink;
    els.grid.replaceChildren();
  }

  function renderGrid(items, emptyTitle, emptyBody, showLink) {
    els.empty.hidden = true;
    els.noMatch.hidden = true;
    if (!items.length) {
      showEmpty(emptyTitle, emptyBody, showLink);
      return;
    }
    const frag = document.createDocumentFragment();
    for (const item of items) frag.appendChild(card(item));
    els.grid.replaceChildren(frag);
  }

  function recentItems() {
    const list = [...state.movies, ...state.shows];
    list.sort((a, b) => (b.mtime || 0) - (a.mtime || 0));
    return list;
  }

  function allItemsSorted() {
    return [...state.movies, ...state.shows].sort((a, b) =>
      cardTitle(a).localeCompare(cardTitle(b), undefined, { sensitivity: "base" })
    );
  }

  function viewItems() {
    if (state.view === "movies") return state.movies;
    if (state.view === "shows") return state.shows;
    if (state.view === "recent") return recentItems();
    if (state.view === "all") return allItemsSorted();
    if (state.view === "list") {
      const ids = state.profileState.list || [];
      const out = [];
      for (const id of ids) {
        const item = state.showsById.get(id) || state.playables.get(id);
        if (item) out.push(item);
      }
      return out;
    }
    if (state.view === "continue") {
      return progressEntries().map((entry) => entry.item);
    }
    return [];
  }

  const VIEW_TITLES = {
    home: "Home",
    continue: "Continue Watching",
    recent: "Recently Added",
    all: "All",
    movies: "Movies",
    shows: "Shows",
    list: "Watch List",
  };

  let bannerItems = [];
  let bannerIndex = 0;
  let bannerTimer = null;
  let bannerPaused = false;

  function stopBannerTimer() {
    if (bannerTimer) {
      window.clearInterval(bannerTimer);
      bannerTimer = null;
    }
  }

  function startBannerTimer() {
    stopBannerTimer();
    if (bannerItems.length < 2 || bannerPaused || state.view !== "home" || state.query.trim()) return;
    bannerTimer = window.setInterval(() => goBanner(bannerIndex + 1), 7000);
  }

  function goBanner(index) {
    if (!bannerItems.length) return;
    bannerIndex = ((index % bannerItems.length) + bannerItems.length) % bannerItems.length;
    els.bannerTrack.style.transform = `translateX(-${bannerIndex * 100}%)`;
    [...els.bannerTrack.children].forEach((slide, i) => {
      slide.setAttribute("aria-hidden", String(i !== bannerIndex));
      for (const node of slide.querySelectorAll("button, a")) {
        node.tabIndex = i === bannerIndex ? 0 : -1;
      }
    });
    [...els.bannerDots.children].forEach((dot, i) => {
      dot.setAttribute("aria-selected", String(i === bannerIndex));
      dot.classList.toggle("is-active", i === bannerIndex);
    });
  }

  function buildBanner(items) {
    stopBannerTimer();
    bannerItems = items.slice(0, 6);
    bannerIndex = 0;
    els.bannerTrack.replaceChildren();
    els.bannerDots.replaceChildren();
    if (!bannerItems.length) {
      els.banner.hidden = true;
      return;
    }
    els.banner.hidden = false;
    bannerItems.forEach((item, index) => {
      const slide = document.createElement("article");
      slide.className = "banner-slide";
      slide.setAttribute("role", "group");
      slide.setAttribute("aria-label", `${cardTitle(item)} featured`);

      const img = document.createElement("img");
      img.className = "banner-art";
      img.decoding = "async";
      img.alt = "";
      if (index === 0) img.fetchPriority = "high";
      else img.loading = "lazy";
      const backdrop = mediaUrl(item.backdrop);
      const poster = mediaUrl(item.poster);
      const artFallback = item.container
        ? `/api/thumb/${encodeURIComponent(item.id)}.jpg` : backdropFallback(item);
      art(img, backdrop || poster || artFallback, backdropFallback(item));
      const scrim = document.createElement("div");
      scrim.className = "banner-scrim";
      if (!backdrop) slide.classList.add(poster ? "poster-only" : "no-art");
      const posterCard = (!backdrop && poster) ? (() => {
        const figure = document.createElement("figure");
        figure.className = "banner-poster";
        const pimg = document.createElement("img");
        pimg.decoding = "async";
        pimg.alt = "";
        pimg.onerror = () => { figure.hidden = true; };
        pimg.src = poster;
        figure.appendChild(pimg);
        return figure;
      })() : null;

      const body = document.createElement("div");
      body.className = "banner-body";
      const kicker = document.createElement("p");
      kicker.className = "hero-kicker";
      kicker.textContent = `Featured ${item.seasons ? "Series" : "Movie"}`;
      const title = document.createElement("h2");
      title.className = "banner-title";
      title.textContent = cardTitle(item);
      const meta = document.createElement("p");
      meta.className = "banner-meta";
      meta.textContent = metaLine(item);
      const chips = document.createElement("div");
      chips.className = "chips";
      chips.hidden = true;
      if (item.genres.length) {
        chips.hidden = false;
        for (const genre of item.genres.slice(0, 4)) {
          const chip = document.createElement("span");
          chip.className = "chip";
          chip.textContent = genre;
          chips.appendChild(chip);
        }
      }
      const overview = document.createElement("p");
      overview.className = "banner-overview";
      overview.textContent = item.description || "";
      overview.hidden = !item.description;
      const ratings = document.createElement("div");
      ratings.className = "ratings";
      ratings.hidden = true;
      const entries = ratingEntries(item);
      if (entries.length) {
        ratings.hidden = false;
        for (const [label, value] of entries) {
          const entry = document.createElement("span");
          entry.className = "rating";
          const l = document.createElement("span");
          l.className = "rating-label";
          l.textContent = label;
          const v = document.createElement("span");
          v.className = "rating-value";
          v.textContent = value;
          entry.append(l, v);
          ratings.appendChild(entry);
        }
      }
      const actions = document.createElement("div");
      actions.className = "banner-actions";
      const play = document.createElement("button");
      play.type = "button";
      play.className = "primary hero-play";
      const playIcon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      playIcon.setAttribute("viewBox", "0 0 24 24");
      playIcon.setAttribute("aria-hidden", "true");
      const playPath = document.createElementNS("http://www.w3.org/2000/svg", "path");
      playPath.setAttribute("d", "M8 5.5 18 12 8 18.5z");
      playIcon.appendChild(playPath);
      const playText = document.createElement("span");
      playText.textContent = playLabelFor(item);
      play.append(playIcon, playText);
      play.addEventListener("click", () => {
        if (item.seasons) playShow(item);
        else playItem(item, {});
      });
      const listBtn = document.createElement("button");
      listBtn.type = "button";
      listBtn.className = "ghost hero-list";
      const syncList = () => {
        const has = inList(item.id);
        listBtn.textContent = has ? "In Watchlist" : "Add to Watchlist";
        listBtn.setAttribute("aria-pressed", String(has));
      };
      syncList();
      listBtn.addEventListener("click", async () => {
        await toggleList(item.id, item.title);
        syncList();
      });
      const detailBtn = document.createElement("button");
      detailBtn.type = "button";
      detailBtn.className = "ghost hero-detail";
      detailBtn.textContent = "Details";
      detailBtn.addEventListener("click", () => openDetail(item));
      actions.append(play, listBtn, detailBtn);
      if (item.trailer) {
        const trailer = document.createElement("a");
        trailer.className = "ghost hero-trailer";
        trailer.href = `https://www.youtube.com/watch?v=${encodeURIComponent(item.trailer)}`;
        trailer.target = "_blank";
        trailer.rel = "noopener";
        trailer.textContent = "Trailer";
        actions.appendChild(trailer);
      }
      body.append(kicker, title, meta, chips, overview, ratings, actions);
      slide.append(img, scrim, body);
      if (posterCard) slide.appendChild(posterCard);
      els.bannerTrack.appendChild(slide);

      const dot = document.createElement("button");
      dot.type = "button";
      dot.className = "banner-dot";
      dot.setAttribute("role", "tab");
      dot.setAttribute("aria-label", `Show ${cardTitle(item)}`);
      dot.addEventListener("click", () => {
        goBanner(index);
        startBannerTimer();
      });
      els.bannerDots.appendChild(dot);
    });
    goBanner(0);
    startBannerTimer();
  }

  function railRow(title, items) {
    if (!items.length) return null;
    const section = document.createElement("section");
    section.className = "rail-section";
    section.setAttribute("aria-label", title);
    const head = document.createElement("div");
    head.className = "rail-head";
    const heading = document.createElement("h2");
    heading.textContent = title;
    const count = document.createElement("span");
    count.textContent = String(items.length);
    head.append(heading, count);
    const track = document.createElement("div");
    track.className = "rail-track";
    track.append(...items.map(card));
    section.append(head, track);
    return section;
  }

  function renderHome() {
    const recent = recentItems();
    if (!recent.length) {
      els.banner.hidden = true;
      els.homeRows.hidden = true;
      els.grid.hidden = false;
      renderGrid([], "Nothing here yet",
        "Finished downloads appear here. Add a link on Downloads.", true);
      return;
    }
    els.grid.hidden = true;
    els.grid.replaceChildren();
    els.empty.hidden = true;
    els.noMatch.hidden = true;
    els.banner.hidden = false;
    els.homeRows.hidden = false;
    buildBanner(recent);
    const rows = [];
    const contRow = railRow("Continue Watching", progressEntries().map((entry) => entry.item));
    if (contRow) rows.push(contRow);
    const recentRow = railRow("Recently Added", recent);
    if (recentRow) rows.push(recentRow);
    const saved = [];
    for (const id of state.profileState.list || []) {
      const item = state.showsById.get(id) || state.playables.get(id);
      if (item) saved.push(item);
    }
    const listRow = railRow("Watch List", saved);
    if (listRow) rows.push(listRow);
    els.homeRows.replaceChildren(...rows);
  }

  function renderView() {
    if (!state.activeProfile) return;
    stopBannerTimer();
    els.loading.hidden = true;
    els.viewRoot.hidden = false;
    const query = state.query.trim().toLowerCase();
    els.viewTitle.textContent = query ? "Search" : (VIEW_TITLES[state.view] || "Home");
    for (const button of document.querySelectorAll(".rail-nav [data-view]")) {
      if (button.dataset.view === state.view && !query) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
    els.railCount.textContent = `${state.movies.length} movies · ${state.shows.length} shows`;
    els.grid.hidden = false;
    els.banner.hidden = true;
    els.homeRows.hidden = true;

    if (query) {
      const results = [...state.movies, ...state.shows]
        .filter((item) => item.title.toLowerCase().includes(query))
        .sort((a, b) => (b.mtime || 0) - (a.mtime || 0));
      if (!results.length) {
        els.grid.replaceChildren();
        els.empty.hidden = true;
        els.noMatch.hidden = false;
        els.noMatch.textContent = `No movies or shows match “${state.query.trim()}”.`;
        return;
      }
      renderGrid(results, "", "", false);
      return;
    }
    if (state.view === "home") {
      renderHome();
      return;
    }
    const copy = {
      continue: ["Nothing in progress", "Start watching something in the player and you can pick it up here.", false],
      recent: ["Nothing here yet", "Finished movies and shows appear here after a download completes.", true],
      all: ["Nothing here yet", "Finished movies and shows appear here after a download completes.", true],
      movies: ["No movies yet", "Finished movies appear here. Add a magnet or direct link on Downloads.", true],
      shows: ["No shows yet", "Put episodes in a show folder (S01E01 style) and they appear here automatically.", true],
      list: ["Your watch list is empty", "Open a movie or show and choose Add to Watchlist to keep it here.", false],
    }[state.view] || ["Nothing here yet", "", true];
    renderGrid(viewItems(), copy[0], copy[1], copy[2]);
  }

  function renderRatings(node, item) {
    const entries = ratingEntries(item);
    node.replaceChildren(...entries.map(([label, value]) => {
      const entry = document.createElement("span");
      entry.className = "rating";
      const name = document.createElement("span");
      name.className = "rating-label";
      name.textContent = label;
      const score = document.createElement("span");
      score.className = "rating-value";
      score.textContent = value;
      entry.append(name, score);
      return entry;
    }));
    node.hidden = entries.length === 0;
  }

  function renderGenres(node, item) {
    node.replaceChildren(...item.genres.map((genre) => {
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.textContent = genre;
      return chip;
    }));
    node.hidden = item.genres.length === 0;
  }

  function renderTrailer(node, id) {
    if (!id) {
      node.removeAttribute("href");
      node.hidden = true;
      return;
    }
    node.href = `https://www.youtube.com/watch?v=${encodeURIComponent(id)}`;
    node.hidden = false;
  }

  function playLabelFor(item) {
    if (item.seasons) {
      const target = nextEpisodeForShow(item);
      if (!target) return "Play";
      const p = progressFor(target.id);
      return p ? `Resume S${target.season}E${target.episode}` : `Play S${target.season}E${target.episode}`;
    }
    const p = progressFor(item.id);
    return p ? `Resume ${clock(p.position)}` : "Play";
  }

  function nextEpisodeForShow(show) {
    const episodes = [];
    for (const season of show.seasons) for (const ep of season.episodes) episodes.push(ep);
    if (!episodes.length) return null;
    let picked = null;
    for (const ep of episodes) {
      const p = state.profileState.progress[ep.id];
      if (p && (!picked || (p.updated || 0) > (picked.updated || 0))) picked = { ep, updated: p.updated || 0 };
    }
    if (picked) return picked.ep;
    const unwatched = episodes.find((ep) => !isWatched(ep.id));
    return unwatched || episodes[0];
  }

  function playShow(show) {
    const ep = nextEpisodeForShow(show);
    if (!ep) {
      UI.toast("No playable episodes found", { tone: "bad" });
      return;
    }
    playItem(ep, {});
  }

  /* ---------- detail ---------- */

  function fact(label, value) {
    if (!value) return null;
    const row = document.createElement("div");
    const term = document.createElement("dt");
    term.textContent = label;
    const description = document.createElement("dd");
    description.textContent = value;
    row.append(term, description);
    return row;
  }

  function renderPeople(item) {
    const rows = [
      fact("Director", item.director.join(", ")),
      fact("Cast", item.cast.join(", ")),
    ].filter(Boolean);
    els.detailPeople.replaceChildren(...rows);
    els.detailPeople.hidden = rows.length === 0;
  }

  function trackName(track, index) {
    const name = track.title || track.lang || `Track ${index + 1}`;
    const extras = [];
    if (track.codec) extras.push(track.codec.toUpperCase());
    if (track.channels) extras.push(`${track.channels} ch`);
    return extras.length ? `${name} · ${extras.join(" · ")}` : name;
  }

  function fillTrackSelect(select, tracks, kind, selected) {
    select.replaceChildren();
    if (kind === "subtitles") {
      const off = document.createElement("option");
      off.value = "off";
      off.textContent = "Off";
      select.appendChild(off);
    }
    tracks.forEach((track, index) => {
      const option = document.createElement("option");
      option.value = String(track.index);
      option.textContent = trackName(track, index);
      select.appendChild(option);
    });
    select.value = selected === null || selected === undefined
      ? (kind === "subtitles" ? "off" : (tracks[0] ? String(tracks[0].index) : "0"))
      : String(selected);
  }

  function renderDetailTracks(tracks, selection) {
    const audio = Array.isArray(tracks.audio) ? tracks.audio : [];
    const subtitles = Array.isArray(tracks.subtitles) ? tracks.subtitles : [];
    const fallback = defaultSelection({}, tracks);
    const wanted = selection || fallback;
    const audioIndex = audio.some((t) => t.index === wanted.audio)
      ? wanted.audio : (audio[0] ? audio[0].index : 0);
    const subIndex = wanted.subtitle !== null && subtitles.some((t) => t.index === wanted.subtitle)
      ? wanted.subtitle : null;
    fillTrackSelect(els.detailAudio, audio, "audio", audioIndex);
    fillTrackSelect(els.detailSubs, subtitles, "subtitles", subIndex);
    els.detailAudio.parentElement.hidden = audio.length <= 1;
    els.detailSubs.parentElement.hidden = subtitles.length === 0;
    els.detailTracks.hidden = els.detailAudio.parentElement.hidden && els.detailSubs.parentElement.hidden;
  }

  function renderDetailInfo(item) {
    els.detailTitle.textContent = cardTitle(item);
    els.detailMeta.textContent = metaLine(item);
    renderRatings(els.detailRatings, item);
    renderGenres(els.detailGenres, item);
    els.detailOverview.textContent = item.description || "";
    els.detailOverview.hidden = !item.description;
    renderPeople(item);
    renderTrailer(els.detailTrailer, item.trailer);
    const artBackdrop = mediaUrl(item.backdrop) || mediaUrl(item.poster);
    art(els.detailArt, artBackdrop, backdropFallback(item));
    const poster = posterSources(item);
    art(els.detailPoster, poster.primary, poster.fallback);
  }

  function renderDetailFacts(base) {
    const facts = [
      fact("Year", base.year ? String(base.year) : ""),
      fact("Runtime", runtime(base.duration)),
      fact("Size", bytes(base.size)),
      fact("Container", codec(base.container)),
      fact("Video", codec(base.videoCodec)),
      fact("Audio", base.audioTracks ? `${base.audioTracks} track${base.audioTracks === 1 ? "" : "s"}` : ""),
      fact("Subtitles", base.subtitleTracks ? `${base.subtitleTracks} track${base.subtitleTracks === 1 ? "" : "s"}` : ""),
    ].filter(Boolean);
    els.detailFacts.replaceChildren(...facts);
    els.detailFacts.hidden = facts.length === 0;
  }

  function syncListButtons() {
    const item = state.detailItem;
    if (!item) return;
    const has = inList(item.id);
    els.detailList.textContent = has ? "In Watchlist" : "Add to Watchlist";
    els.detailList.setAttribute("aria-pressed", String(has));
  }

  function renderEpisodeList(show) {
    const seasonNumber = state.detailSeason || (show.seasons[0] && show.seasons[0].season) || 1;
    const season = show.seasons.find((s) => s.season === seasonNumber) || show.seasons[0];
    if (!season) {
      els.episodeList.replaceChildren();
      return;
    }
    const frag = document.createDocumentFragment();
    for (const episode of season.episodes) {
      const p = progressFor(episode.id);
      const watched = isWatched(episode.id);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "episode-row";
      button.dataset.id = episode.id;
      if (p) button.classList.add("has-progress");
      if (watched) button.classList.add("is-watched");

      const number = document.createElement("span");
      number.className = "episode-num";
      number.textContent = `E${String(episode.episode).padStart(2, "0")}`;

      const body = document.createElement("span");
      body.className = "episode-body";
      const title = document.createElement("span");
      title.className = "episode-title";
      title.textContent = episode.episodeTitle || episode.title || `Episode ${episode.episode}`;
      const meta = document.createElement("span");
      meta.className = "episode-meta";
      const parts = [];
      if (runtime(episode.duration)) parts.push(runtime(episode.duration));
      if (p) parts.push(`Resume ${clock(p.position)}`);
      else if (watched) parts.push("Watched");
      if (bytes(episode.size)) parts.push(bytes(episode.size));
      meta.textContent = parts.join(" · ");
      body.append(title, meta);
      if (p) {
        const bar = document.createElement("span");
        bar.className = "episode-bar";
        const fill = document.createElement("i");
        fill.style.width = `${Math.round(p.ratio * 100)}%`;
        bar.appendChild(fill);
        body.appendChild(bar);
      }

      const action = document.createElement("span");
      action.className = "episode-action";
      action.textContent = p ? "Resume" : (watched ? "Replay" : "Play");

      button.append(number, body, action);
      button.addEventListener("click", () => playItem(episode, {}));
      frag.appendChild(button);
    }
    els.episodeList.replaceChildren(frag);
  }

  function syncDetailButtons(item) {
    if (!item) return;
    els.detailPlayLabel.textContent = playLabelFor(item);
    const has = inList(item.id);
    els.detailList.textContent = has ? "In Watchlist" : "Add to Watchlist";
    els.detailList.setAttribute("aria-pressed", String(has));
    if (item.seasons) {
      els.detailWatched.hidden = true;
      els.detailEpisodes.hidden = false;
      els.detailEpisodesTitle.textContent = `Episodes · ${item.episodeCount || 0}`;
      els.detailSeason.replaceChildren();
      for (const season of item.seasons) {
        const option = document.createElement("option");
        option.value = String(season.season);
        option.textContent = `Season ${season.season}`;
        els.detailSeason.appendChild(option);
      }
      els.detailSeason.value = String(state.detailSeason || item.seasons[0].season);
      els.detailSeason.parentElement.hidden = item.seasons.length <= 1;
      renderEpisodeList(item);
    } else {
      els.detailWatched.hidden = false;
      els.detailEpisodes.hidden = true;
      const watched = isWatched(item.id);
      els.detailWatched.textContent = watched ? "Mark unwatched" : "Mark watched";
    }
  }

  async function openDetail(item) {
    state.detailItem = item;
    state.detail = null;
    state.detailFocus = document.activeElement;
    if (item.seasons) state.detailSeason = item.seasons[0] ? item.seasons[0].season : 1;

    const cached = !item.seasons ? detailCache.get(item.id) : null;
    const base = cached ? cached.item : item;
    renderDetailInfo(base);
    renderDetailFacts(base);
    els.detailNote.hidden = true;
    els.detailLayer.hidden = false;
    syncLock();

    if (item.seasons) {
      els.detailTracks.hidden = true;
      syncDetailButtons(item);
    } else {
      const tracks = cached ? cached.tracks : fallbackTracks(base);
      renderDetailTracks(tracks, defaultSelection(base, tracks));
      syncDetailButtons(base);
    }

    els.detailPlay.onclick = () => {
      if (item.seasons) {
        playShow(item);
        return;
      }
      const audioValue = els.detailAudio.value === "" ? 0 : Number(els.detailAudio.value);
      const subValue = els.detailSubs.value === "off" || els.detailSubs.value === ""
        ? null : Number(els.detailSubs.value);
      playItem(base, {
        audio: Number.isInteger(audioValue) ? audioValue : 0,
        subtitle: Number.isInteger(subValue) ? subValue : null,
      });
    };
    els.detailList.onclick = () => toggleList(item.id, item.title);
    els.detailWatched.onclick = async () => {
      if (!state.activeProfile || item.seasons) return;
      const pid = state.activeProfile.id;
      const watched = !isWatched(item.id);
      try {
        await fetch(
          `/api/profiles/${encodeURIComponent(pid)}/watched/${encodeURIComponent(item.id)}`,
          { method: watched ? "PUT" : "DELETE" }
        );
        if (watched) {
          state.profileState.watched[item.id] = Date.now() / 1000;
          delete state.profileState.progress[item.id];
        } else {
          delete state.profileState.watched[item.id];
        }
        syncDetailButtons(item);
        renderView();
      } catch { /* ignore */ }
    };
    els.detailSeason.onchange = () => {
      state.detailSeason = Number(els.detailSeason.value);
      renderEpisodeList(item);
    };

    els.detail.focus({ preventScroll: true });
    history.pushState({ shelf: "detail", id: item.id }, "");

    if (item.seasons || cached) return;
    try {
      const detail = await fetchDetail(item);
      if (state.detailItem !== item || els.detailLayer.hidden) return;
      state.detail = detail;
      renderDetailInfo(detail.item);
      renderDetailFacts(detail.item);
      renderDetailTracks(detail.tracks, defaultSelection(detail.item, detail.tracks));
      syncDetailButtons(detail.item);
    } catch (error) {
      if (state.detailItem !== item || els.detailLayer.hidden) return;
      els.detailNote.hidden = false;
      els.detailNote.textContent = `Track details are unavailable. ${error && error.message ? error.message : ""}`.trim();
    }
  }

  function closeDetail() {
    if (els.detailLayer.hidden) return;
    const previous = state.detailFocus;
    const detailId = state.detailItem ? state.detailItem.id : "";
    els.detailLayer.hidden = true;
    state.detailItem = null;
    state.detail = null;
    syncLock();
    state.detailFocus = null;
    renderView();
    let target = detailId ? els.grid.querySelector(`[data-id="${detailId}"]`) : null;
    if (!target && previous && document.contains(previous) && typeof previous.focus === "function") {
      target = previous;
    }
    if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
  }

  function requestCloseDetail() {
    if (history.state && history.state.shelf === "detail") history.back();
    else closeDetail();
  }

  /* ---------- VLC handoff ---------- */

  function vlcIntentUrl(url) {
    try {
      const parsed = new URL(url);
      const rest = `${parsed.host}${parsed.pathname}${parsed.search}`;
      return `intent://${rest}#Intent;scheme=${parsed.protocol.replace(":", "")};type=video/*;package=org.videolan.vlc;end`;
    } catch {
      return "";
    }
  }

  function triggerExternal(url) {
    try {
      const a = document.createElement("a");
      a.href = url;
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      window.setTimeout(() => a.remove(), 1000);
    } catch { /* blocked */ }
  }

  async function launchVlc(item) {
    let detail;
    try {
      detail = await fetchDetail(item);
    } catch (error) {
      UI.toast(error && error.message ? error.message : "Could not reach the stream", { tone: "bad" });
      return;
    }
    const absolute = new URL(detail.directUrl, window.location.origin).toString();
    const isAndroid = /Android/i.test(navigator.userAgent || "");
    const vlcUrl = `vlc://${absolute}`;
    const launchUrl = isAndroid ? (vlcIntentUrl(absolute) || vlcUrl) : vlcUrl;
    const playlist = new URL(`/api/playlist/${encodeURIComponent(item.id)}.m3u`, window.location.origin).toString();

    els.vlcName.textContent = cardTitle(item);
    els.vlcRetry.href = launchUrl;
    els.vlcPlaylist.href = playlist;
    els.vlcHelp.textContent = isAndroid
      ? "Handing the stream to VLC on this device. If it did not open, tap Open VLC again."
      : "Handing the stream to VLC. If nothing opened, allow vlc:// links or download the playlist and open it in VLC.";
    els.vlcLayer.hidden = false;
    els.vlcLayer.inert = false;
    syncLock();
    els.vlcLayer.querySelector(".vlc-panel").focus({ preventScroll: true });
    triggerExternal(launchUrl);
    UI.toast(`Opening in VLC · ${cardTitle(item)}`, { ttl: 3500 });

    els.vlcInbuilt.onclick = () => {
      closeVlc();
      openPlayer(item, { forceInbuilt: true });
    };
    els.vlcRetry.onclick = () => triggerExternal(launchUrl);
  }

  function closeVlc() {
    if (els.vlcLayer.hidden) return;
    els.vlcLayer.hidden = true;
    syncLock();
    if (!els.detailLayer.hidden) els.detail.focus({ preventScroll: true });
  }

  /* ---------- player (inbuilt) ---------- */

  function playerDuration() {
    const player = state.player;
    const itemDuration = player.item && Number.isFinite(player.item.duration) ? player.item.duration : 0;
    if (player.hlsMode) return itemDuration;
    const native = els.video.duration;
    if (Number.isFinite(native) && native > 0) return native;
    return itemDuration;
  }

  function clampPosition(value) {
    const duration = playerDuration();
    const target = Math.max(0, Number(value) || 0);
    return duration > 0 ? Math.min(duration, target) : target;
  }

  function playerPosition() {
    const player = state.player;
    if (player.seekTarget !== null) return player.seekTarget;
    const current = Number.isFinite(els.video.currentTime) ? els.video.currentTime : 0;
    return Math.max(0, player.offset + current);
  }

  function seekBy(seconds) {
    const player = state.player;
    if (!playerDuration()) return;
    const target = clampPosition(playerPosition() + seconds);
    if (player.hlsMode) {
      player.seekTarget = target;
      commitHlsSeek();
      return;
    }
    els.video.currentTime = target;
    renderProgress();
    poke();
  }

  function commitHlsSeek() {
    const player = state.player;
    window.clearTimeout(player.seekTimer);
    player.seekTimer = null;
    if (!player.hlsMode || player.seekTarget === null) return;
    player.seekTarget = clampPosition(player.seekTarget);
    els.video.pause();
    setBuffering(true);
    renderProgress();
    renderBuffered();
    startSession(player.audioIndex, player.seekTarget, true);
  }

  function scheduleHlsSeek() {
    const player = state.player;
    if (!player.hlsMode || player.seekTarget === null) return;
    window.clearTimeout(player.seekTimer);
    player.seekTimer = window.setTimeout(() => {
      player.seekTimer = null;
      commitHlsSeek();
    }, 140);
  }

  function setIcon(svg, path, filled) {
    svg.replaceChildren();
    const shape = document.createElementNS("http://www.w3.org/2000/svg", "path");
    shape.setAttribute("d", path);
    svg.appendChild(shape);
    svg.style.fill = filled ? "currentColor" : "none";
    svg.style.stroke = filled ? "none" : "currentColor";
  }

  function showPlayerError(message) {
    const player = state.player;
    if (player.closing || els.player.hidden) return;
    player.error = true;
    els.buffering.hidden = true;
    els.playerError.hidden = false;
    els.playerErrorReason.textContent = message || "The stream could not be opened.";
    els.playerFallback.href = player.detail && player.detail.directUrl
      ? player.detail.directUrl
      : `/api/stream/${encodeURIComponent(player.item ? player.item.id : "")}`;
    els.shortcuts.hidden = true;
    els.player.dataset.idle = "false";
    showControls();
  }

  function clearPlayerError() {
    state.player.error = false;
    els.playerError.hidden = true;
  }

  function setBuffering(on) {
    els.buffering.hidden = !on;
  }

  function resetVideo() {
    const video = els.video;
    video.pause();
    video.removeAttribute("src");
    video.querySelectorAll("track").forEach((track) => track.remove());
    video.load();
  }

  function mountSubtitles(index) {
    const video = els.video;
    const item = state.player.item;
    video.querySelectorAll("track").forEach((track) => track.remove());
    state.player.subIndex = Number.isInteger(index) ? index : null;
    if (!item || !Number.isInteger(index)) return;
    const tracks = state.player.tracks.subtitles || [];
    const found = tracks.find((track) => track.index === index);
    const track = document.createElement("track");
    track.kind = "subtitles";
    track.label = found ? (found.title || found.lang || `Subtitle ${index + 1}`) : `Subtitle ${index + 1}`;
    track.srclang = found && found.lang ? found.lang : "und";
    track.src = `/api/subtitles/${encodeURIComponent(item.id)}/${index}.vtt`;
    track.default = true;
    track.addEventListener("load", () => {
      if (track.track) track.track.mode = "showing";
    }, { once: true });
    video.appendChild(track);
    if (track.track) track.track.mode = "showing";
  }

  function fillMenus() {
    const player = state.player;
    const tracks = player.tracks;
    els.audio.replaceChildren();
    tracks.audio.forEach((track, index) => {
      const option = document.createElement("option");
      option.value = String(track.index);
      option.textContent = trackName(track, index);
      els.audio.appendChild(option);
    });
    const audioCount = tracks.audio.length || (player.item ? player.item.audioTracks : 0);
    els.audioWrap.hidden = audioCount <= 1;
    if (tracks.audio.length) els.audio.value = String(player.audioIndex);

    els.subs.replaceChildren();
    const off = document.createElement("option");
    off.value = "off";
    off.textContent = "Off";
    els.subs.appendChild(off);
    tracks.subtitles.forEach((track, index) => {
      const option = document.createElement("option");
      option.value = String(track.index);
      option.textContent = trackName(track, index);
      els.subs.appendChild(option);
    });
    const subCount = tracks.subtitles.length || (player.item ? player.item.subtitleTracks : 0);
    els.subsWrap.hidden = subCount === 0;
    els.subs.value = Number.isInteger(player.subIndex) ? String(player.subIndex) : "off";
  }

  function startDirect(item, prefs) {
    const player = state.player;
    const video = els.video;
    const source = player.detail ? player.detail.directUrl : `/api/stream/${encodeURIComponent(item.id)}`;
    if (player.startAt > 0) {
      video.addEventListener("loadedmetadata", () => {
        if (state.player.item !== item) return;
        try { video.currentTime = player.startAt; } catch { /* not seekable */ }
      }, { once: true });
    }
    video.src = source;
    video.load();
    video.playbackRate = Number(els.speed.value) || 1;
    mountSubtitles(Number.isInteger(player.subIndex) ? player.subIndex : null);
    video.play().catch(() => {
      setBuffering(false);
      renderPlayState();
    });
  }

  function startSession(audio, start, autoplay = true) {
    const player = state.player;
    const seq = player.sessionSeq + 1;
    player.sessionSeq = seq;
    player.sessionChain = player.sessionChain
      .catch(() => {})
      .then(() => openSession(seq, audio, start, autoplay));
    return player.sessionChain;
  }

  async function openSession(seq, audio, start, autoplay) {
    const player = state.player;
    if (seq !== player.sessionSeq || player.closing) return;
    const token = player.token;
    clearPlayerError();
    setBuffering(true);
    const previous = player.session;
    player.session = null;
    if (previous) {
      await fetch(`/api/player/session/${encodeURIComponent(previous)}`, { method: "DELETE" }).catch(() => {});
    }
    if (seq !== player.sessionSeq || token !== player.token || player.closing) return;
    let playlist = "";
    try {
      const response = await fetch("/api/player/session", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({
          id: player.item.id,
          audio: Number.isInteger(audio) ? audio : 0,
          start: Math.max(0, Number(start) || 0),
        }),
      });
      if (!response.ok) throw new Error(await failure(response));
      const data = await response.json();
      playlist = data && typeof data.playlist === "string" ? data.playlist : "";
      const session = data && typeof data.session === "string" ? data.session : null;
      if (!playlist) throw new Error("The server returned no playlist.");
      if (seq !== player.sessionSeq || token !== player.token || player.closing) {
        if (session) {
          await fetch(`/api/player/session/${encodeURIComponent(session)}`, { method: "DELETE" }).catch(() => {});
        }
        return;
      }
      player.session = session;
      player.offset = Math.max(0, Number(start) || 0);
      player.hlsMode = true;
    } catch (error) {
      if (seq !== player.sessionSeq || token !== player.token || player.closing) return;
      setBuffering(false);
      showPlayerError(error && error.message ? error.message : "The player session could not start.");
      return;
    }
    attachPlaylist(playlist, autoplay, seq);
  }

  function playlistReady(url, seq) {
    const player = state.player;
    const token = player.token;
    const deadline = Date.now() + 25000;
    return (async () => {
      while (Date.now() < deadline) {
        if (seq !== player.sessionSeq || token !== player.token || player.closing) return false;
        try {
          const response = await fetch(url, { cache: "no-store" });
          if (response.ok) {
            const text = await response.text();
            if (text.includes("#EXTINF")) return true;
          }
        } catch { /* still writing */ }
        await new Promise((resolve) => setTimeout(resolve, 250));
      }
      return false;
    })();
  }

  let hlsLoad = null;
  // hls.js is 400 KB and only MKV playback needs it, so fetch it on first use.
  function loadHls() {
    hlsLoad ||= new Promise((resolve) => {
      const script = document.createElement("script");
      script.src = "/vendor/hls.min.js";
      script.onload = script.onerror = () => resolve();
      document.head.append(script);
    });
    return hlsLoad;
  }

  async function attachPlaylist(url, autoplay, seq) {
    const player = state.player;
    const video = els.video;
    const hlsReady = loadHls();
    await playlistReady(url, seq);
    await hlsReady;
    if (seq !== player.sessionSeq || player.closing) return;

    const settleSeek = () => {
      if (seq !== player.sessionSeq || player.seekTarget === null) return;
      player.seekTarget = null;
      renderProgress();
      renderBuffered();
    };
    video.addEventListener("loadedmetadata", settleSeek, { once: true });
    video.addEventListener("canplay", settleSeek, { once: true });

    if (player.hls) {
      player.hls.destroy();
      player.hls = null;
    }

    const native = video.canPlayType("application/vnd.apple.mpegurl");
    if (window.Hls && window.Hls.isSupported()) {
      const hls = new window.Hls({
        enableWorker: true,
        lowLatencyMode: false,
        startPosition: 0,
        manifestLoadingMaxRetry: 30,
        manifestLoadingRetryDelay: 250,
        manifestLoadingMaxRetryTimeout: 2000,
        levelLoadingMaxRetry: 20,
        levelLoadingRetryDelay: 250,
        levelLoadingMaxRetryTimeout: 2000,
      });
      player.hls = hls;
      hls.on(window.Hls.Events.ERROR, (_event, data) => {
        if (!data || !data.fatal) return;
        showPlayerError(data.details ? `HLS error: ${data.details}` : "HLS playback failed.");
      });
      hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
        setBuffering(false);
        if (autoplay) video.play().catch(() => setBuffering(false));
      });
      hls.loadSource(url);
      hls.attachMedia(video);
      video.playbackRate = Number(els.speed.value) || 1;
      return;
    }
    if (native) {
      video.src = url;
      video.load();
      video.playbackRate = Number(els.speed.value) || 1;
      if (autoplay) video.play().catch(() => setBuffering(false));
      return;
    }
    setBuffering(false);
    showPlayerError("This browser cannot play HLS. Open the direct stream instead.");
  }

  function hevcSupported() {
    const probe = document.createElement("video");
    return Boolean(
      probe.canPlayType('video/mp4; codecs="hvc1.1.6.L120.90"') ||
      probe.canPlayType('video/mp4; codecs="hvc1"') ||
      probe.canPlayType('video/mp4; codecs="hev1"')
    );
  }

  function saveCurrentProgress(keepalive = false) {
    const player = state.player;
    if (!player.item) return;
    const duration = playerDuration();
    const position = playerPosition();
    if (duration > 0 || position > 5) saveProgress(player.item, position, duration, { keepalive });
  }

  function playItem(item, prefs) {
    if (!item) return;
    const options = prefs || {};
    if (!options.forceInbuilt && state.settings.player === "vlc" && !item.seasons) {
      launchVlc(item);
      return;
    }
    openPlayer(item, options);
  }

  async function openPlayer(item, prefs) {
    const options = prefs || {};
    const player = state.player;
    player.token += 1;
    const token = player.token;

    state.playerFocus = document.activeElement;
    if (player.session) {
      fetch(`/api/player/session/${encodeURIComponent(player.session)}`, { method: "DELETE" }).catch(() => {});
      player.session = null;
    }
    if (player.hls) {
      player.hls.destroy();
      player.hls = null;
    }
    window.clearInterval(player.progressTimer);

    const resumeAt = options.resume !== undefined ? options.resume : resumePosition(item);
    player.item = item;
    player.detail = null;
    player.session = null;
    player.error = false;
    player.closing = false;
    const hasAudioPref = Number.isInteger(options.audio);
    const hasSubPref = Object.prototype.hasOwnProperty.call(options, "subtitle");
    player.audioIndex = hasAudioPref ? options.audio : 0;
    player.subIndex = hasSubPref && Number.isInteger(options.subtitle) ? options.subtitle : null;
    player.tracks = fallbackTracks(item);
    player.offset = 0;
    player.startAt = Math.max(0, Number(resumeAt) || 0);
    player.hlsMode = !item.playableDirect || player.audioIndex > 0;
    player.seekTarget = null;

    clearPlayerError();
    setBuffering(true);
    els.player.hidden = false;
    els.player.setAttribute("aria-hidden", "false");
    els.player.tabIndex = -1;
    els.player.dataset.idle = "false";
    els.player.dataset.ratio = "fit";
    els.aspect.value = "fit";
    els.speed.value = "1";
    els.video.playbackRate = 1;
    syncLock();

    if (["hevc", "h265", "hevc1"].includes(item.videoCodec) && !hevcSupported()) {
      els.playerTitle.textContent = cardTitle(item);
      els.playerSub.textContent = "H.265 / HEVC";
      showPlayerError("This browser cannot decode HEVC. Use the direct stream link in a native player such as Stremio, VLC or mpv.");
      return;
    }

    els.playerTitle.textContent = cardTitle(item);
    els.playerSub.textContent = metaLine(item);

    resetVideo();
    fillMenus();
    renderPlayState();
    renderProgress();
    renderBuffered();
    els.player.focus({ preventScroll: true });
    history.pushState({ shelf: "player", id: item.id }, "");
    showHint();
    poke();

    // save the resume point every few seconds while the inbuilt player runs
    player.progressTimer = window.setInterval(() => {
      if (!els.player.hidden && !els.video.paused && !state.player.error) saveCurrentProgress(false);
    }, 5000);

    const applyDefaults = () => {
      if (hasAudioPref && hasSubPref) return;
      const chosen = defaultSelection(player.detail ? player.detail.item : item, player.tracks);
      if (!hasAudioPref) player.audioIndex = chosen.audio;
      if (!hasSubPref) player.subIndex = chosen.subtitle;
      fillMenus();
    };
    const cached = detailCache.get(item.id);
    if (cached) {
      player.detail = cached;
      player.tracks = cached.tracks;
      applyDefaults();
    } else {
      try {
        const detail = await fetchDetail(item);
        if (token !== player.token) return;
        player.detail = detail;
        player.tracks = detail.tracks;
        applyDefaults();
      } catch {
        if (token !== player.token) return;
      }
    }
    if (token !== player.token) return;

    const tracks = player.tracks;
    const wantsSession = !item.playableDirect || (player.audioIndex > 0 && tracks.audio.length > 1);
    player.hlsMode = wantsSession;

    if (wantsSession) {
      mountSubtitles(player.subIndex);
      await startSession(player.audioIndex, player.startAt);
    } else {
      startDirect(item, options);
    }
  }

  function teardownPlayer() {
    const player = state.player;
    if (player.item && !player.error) saveCurrentProgress(true);
    player.closing = true;
    player.token += 1;
    player.sessionSeq += 1;
    window.clearTimeout(idleTimer);
    window.clearTimeout(hintTimer);
    window.clearTimeout(player.seekTimer);
    window.clearInterval(player.progressTimer);

    if (player.hls) {
      player.hls.destroy();
      player.hls = null;
    }
    if (player.session) {
      fetch(`/api/player/session/${encodeURIComponent(player.session)}`, {
        method: "DELETE",
        keepalive: true,
      }).catch(() => {});
      player.session = null;
    }
    resetVideo();
    setBuffering(false);
    clearPlayerError();
    els.player.hidden = true;
    els.player.setAttribute("aria-hidden", "true");
    els.player.dataset.idle = "false";
    els.shortcuts.hidden = true;
    player.item = null;
    player.detail = null;
    player.tracks = { audio: [], subtitles: [] };
    player.offset = 0;
    player.startAt = 0;
    player.hlsMode = false;
    player.seekTarget = null;
    player.seekTimer = null;
    player.closing = false;
    syncLock();

    const focus = state.playerFocus;
    state.playerFocus = null;
    if (focus && typeof focus.focus === "function") focus.focus({ preventScroll: true });
    renderView();
    if (state.detailItem && !els.detailLayer.hidden) syncDetailButtons(state.detailItem);
  }

  function requestClosePlayer() {
    if (els.player.hidden) return;
    if (history.state && history.state.shelf === "player") history.back();
    else teardownPlayer();
  }

  function syncLock() {
    const modalOpen = !els.player.hidden || !els.detailLayer.hidden || !els.vlcLayer.hidden;
    document.body.classList.toggle("locked", modalOpen || !els.gate.hidden);
    if (shell) shell.inert = modalOpen || !els.gate.hidden;
    els.detailLayer.inert = !els.player.hidden || !els.vlcLayer.hidden;
  }

  /* ---------- player controls ---------- */

  function renderProgress() {
    const duration = playerDuration();
    const current = duration > 0 ? Math.min(duration, playerPosition()) : playerPosition();
    const percent = duration ? Math.min(100, Math.max(0, (current / duration) * 100)) : 0;
    els.timelineFill.style.width = `${percent}%`;
    els.timelineThumb.style.left = `${percent}%`;
    els.cur.textContent = clock(current);
    els.dur.textContent = clock(duration);
    els.timeline.setAttribute("aria-valuemax", String(duration || 0));
    els.timeline.setAttribute("aria-valuenow", current.toFixed(1));
    els.timeline.setAttribute("aria-valuetext", `${clock(current)} of ${clock(duration)}`);
  }

  function renderBuffered() {
    const video = els.video;
    const player = state.player;
    const duration = playerDuration();
    const nodes = [];
    if (duration > 0 && player.seekTarget === null) {
      for (let i = 0; i < video.buffered.length; i += 1) {
        const start = player.offset + video.buffered.start(i);
        const end = player.offset + video.buffered.end(i);
        const left = Math.min(100, Math.max(0, (start / duration) * 100));
        const right = Math.min(100, Math.max(0, (end / duration) * 100));
        if (right <= left) continue;
        const span = document.createElement("span");
        span.style.left = `${left}%`;
        span.style.width = `${right - left}%`;
        nodes.push(span);
      }
    }
    els.timelineBuffer.replaceChildren(...nodes);
  }

  function renderPlayState() {
    const paused = els.video.paused;
    els.playToggle.setAttribute("aria-label", paused ? "Play" : "Pause");
    els.playToggle.title = paused ? "Play" : "Pause";
    setIcon(els.playIcon, paused ? "M8 5.5 18 12 8 18.5z" : "M8.5 5.5v13M15.5 5.5v13", paused);
    if (paused) showControls();
    else poke();
  }

  function renderVolume() {
    const video = els.video;
    const muted = video.muted || video.volume === 0;
    els.volume.value = String(muted ? 0 : video.volume);
    els.mute.setAttribute("aria-label", muted ? "Unmute" : "Mute");
    els.mute.title = muted ? "Unmute" : "Mute";
    const path = muted
      ? "M4 9.8h3.6L12 6v12l-4.4-3.8H4zM16.5 9.5l4 5M20.5 9.5l-4 5"
      : "M4 9.8h3.6L12 6v12l-4.4-3.8H4zM16 9.5a4 4 0 0 1 0 5M18.5 7a7.5 7.5 0 0 1 0 10";
    setIcon(els.muteIcon, path, false);
  }

  function togglePlay() {
    if (state.player.error) return;
    if (els.video.paused) els.video.play().catch(() => {});
    else els.video.pause();
  }

  function toggleMute() {
    els.video.muted = !els.video.muted;
    if (!els.video.muted && els.video.volume === 0) els.video.volume = 1;
    renderVolume();
  }

  function setVolume(value) {
    const volume = Math.min(1, Math.max(0, Number(value) || 0));
    els.video.volume = volume;
    els.video.muted = volume === 0;
    renderVolume();
  }

  function timelineTarget(event) {
    const rect = els.timeline.getBoundingClientRect();
    const duration = playerDuration();
    if (!rect.width || duration <= 0) return null;
    const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
    return ratio * duration;
  }

  function previewTimeline(event) {
    const target = timelineTarget(event);
    if (target === null) return null;
    const player = state.player;
    if (player.hlsMode) {
      player.seekTarget = target;
      renderProgress();
      renderBuffered();
    } else {
      els.video.currentTime = target;
      renderProgress();
    }
    return target;
  }

  function toggleFullscreen() {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else if (els.player.requestFullscreen) els.player.requestFullscreen().catch(() => {});
    else if (els.video.webkitEnterFullscreen) els.video.webkitEnterFullscreen();
  }

  function togglePip() {
    if (document.pictureInPictureElement) document.exitPictureInPicture().catch(() => {});
    else if (els.video.requestPictureInPicture) els.video.requestPictureInPicture().catch(() => {});
  }

  /* ---------- idle controls ---------- */

  let idleTimer = null;

  function showControls() {
    els.player.dataset.idle = "false";
  }

  function poke() {
    if (els.player.hidden || state.player.error) return;
    showControls();
    window.clearTimeout(idleTimer);
    if (els.video.paused) return;
    idleTimer = window.setTimeout(() => {
      if (els.video.paused || state.player.error) return;
      const active = document.activeElement;
      if (active && (active.closest(".player-controls") || active.closest(".player-top"))) return;
      els.player.dataset.idle = "true";
    }, 3000);
  }

  let hintTimer = null;

  function showHint() {
    let seen = false;
    try { seen = sessionStorage.getItem("shelf-theater-hint") === "1"; } catch { seen = false; }
    if (seen) return;
    try { sessionStorage.setItem("shelf-theater-hint", "1"); } catch { /* blocked */ }
    els.shortcuts.hidden = false;
    window.clearTimeout(hintTimer);
    hintTimer = window.setTimeout(() => { els.shortcuts.hidden = true; }, 6000);
  }

  /* ---------- keyboard ---------- */

  function keyboard(event) {
    const playerOpen = !els.player.hidden;
    if (!playerOpen) {
      if (event.key === "Escape") {
        if (!els.vlcLayer.hidden) { event.preventDefault(); closeVlc(); }
        else if (!els.detailLayer.hidden) { event.preventDefault(); requestCloseDetail(); }
      }
      return;
    }
    const target = event.target;
    const inField = target && typeof target.closest === "function" && target.closest("input, select, textarea");
    const onControl = target && typeof target.closest === "function" && target.closest("button, a");
    if (event.key === "Escape") {
      event.preventDefault();
      requestClosePlayer();
      return;
    }
    if (inField) return;
    if (event.key === " " || event.key === "k") {
      if (onControl) return;
      event.preventDefault();
      togglePlay();
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      seekBy(-10);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      seekBy(10);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setVolume(els.video.volume + 0.05);
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      setVolume(els.video.volume - 0.05);
    } else if (event.key === "m" || event.key === "M") {
      event.preventDefault();
      toggleMute();
    } else if (event.key === "f" || event.key === "F") {
      event.preventDefault();
      toggleFullscreen();
    }
  }

  /* ---------- wiring ---------- */

  function wire() {
    for (const button of document.querySelectorAll(".rail-nav [data-view]")) {
      button.addEventListener("click", () => {
        state.view = button.dataset.view;
        state.query = "";
        els.filter.value = "";
        renderView();
        window.scrollTo({ top: 0, behavior: "auto" });
      });
    }

    let searchTimer = null;
    els.filter.addEventListener("input", () => {
      state.query = els.filter.value;
      window.clearTimeout(searchTimer);
      searchTimer = window.setTimeout(renderView, 80);
    });

    els.retry.addEventListener("click", () => {
      libraryPromise = null;
      loadLibrary();
    });

    els.bannerPrev.addEventListener("click", () => {
      goBanner(bannerIndex - 1);
      startBannerTimer();
    });
    els.bannerNext.addEventListener("click", () => {
      goBanner(bannerIndex + 1);
      startBannerTimer();
    });
    els.banner.addEventListener("mouseenter", () => {
      bannerPaused = true;
      stopBannerTimer();
    });
    els.banner.addEventListener("mouseleave", () => {
      bannerPaused = false;
      startBannerTimer();
    });
    els.banner.addEventListener("focusin", () => {
      bannerPaused = true;
      stopBannerTimer();
    });
    els.banner.addEventListener("focusout", () => {
      bannerPaused = false;
      startBannerTimer();
    });

    els.detailBack.addEventListener("click", requestCloseDetail);
    els.detailLayer.addEventListener("click", (event) => {
      if (event.target === els.detailLayer) requestCloseDetail();
    });
    els.vlcClose.addEventListener("click", closeVlc);
    els.vlcLayer.addEventListener("click", (event) => {
      if (event.target === els.vlcLayer) closeVlc();
    });

    els.playToggle.addEventListener("click", togglePlay);
    els.back10.addEventListener("click", () => seekBy(-10));
    els.fwd10.addEventListener("click", () => seekBy(10));
    els.mute.addEventListener("click", toggleMute);
    els.volume.addEventListener("input", () => setVolume(els.volume.value));
    els.closePlayer.addEventListener("click", requestClosePlayer);
    els.speed.addEventListener("change", () => {
      els.video.playbackRate = Number(els.speed.value) || 1;
    });
    els.aspect.addEventListener("change", () => {
      els.player.dataset.ratio = els.aspect.value || "fit";
    });
    els.pip.addEventListener("click", togglePip);
    els.fullscreen.addEventListener("click", toggleFullscreen);

    els.audio.addEventListener("change", () => {
      const index = Number(els.audio.value);
      const player = state.player;
      if (!Number.isInteger(index) || index === player.audioIndex) return;
      const position = playerPosition();
      player.audioIndex = index;
      player.hlsMode = true;
      player.seekTarget = position;
      window.clearTimeout(player.seekTimer);
      player.seekTimer = null;
      els.video.pause();
      setBuffering(true);
      renderProgress();
      renderBuffered();
      startSession(index, position, true);
    });

    els.subs.addEventListener("change", () => {
      const value = els.subs.value;
      mountSubtitles(value === "off" ? null : Number(value));
    });

    els.timeline.addEventListener("pointerdown", (event) => {
      window.clearTimeout(state.player.seekTimer);
      state.player.seekTimer = null;
      els.timeline.dataset.dragging = "true";
      els.timeline.setPointerCapture(event.pointerId);
      previewTimeline(event);
      poke();
    });
    els.timeline.addEventListener("pointermove", (event) => {
      if (els.timeline.dataset.dragging === "true") previewTimeline(event);
    });
    els.timeline.addEventListener("pointerup", () => {
      delete els.timeline.dataset.dragging;
      if (state.player.hlsMode) scheduleHlsSeek();
    });
    els.timeline.addEventListener("pointercancel", () => {
      delete els.timeline.dataset.dragging;
      if (state.player.hlsMode && state.player.seekTimer === null) {
        state.player.seekTarget = null;
        renderProgress();
        renderBuffered();
      }
    });

    els.video.addEventListener("click", togglePlay);
    els.video.addEventListener("play", renderPlayState);
    els.video.addEventListener("pause", () => {
      renderPlayState();
      saveCurrentProgress(false);
    });
    els.video.addEventListener("timeupdate", renderProgress);
    els.video.addEventListener("durationchange", () => {
      renderProgress();
      renderBuffered();
    });
    els.video.addEventListener("progress", renderBuffered);
    els.video.addEventListener("loadedmetadata", renderProgress);
    els.video.addEventListener("volumechange", renderVolume);
    els.video.addEventListener("waiting", () => setBuffering(true));
    els.video.addEventListener("playing", () => setBuffering(false));
    els.video.addEventListener("canplay", () => setBuffering(false));
    els.video.addEventListener("ended", () => {
      showControls();
      saveCurrentProgress(true);
    });
    els.video.addEventListener("error", () => {
      if (state.player.closing || !els.video.getAttribute("src")) return;
      const code = els.video.error ? els.video.error.code : 0;
      const reasons = {
        1: "Playback was aborted.",
        2: "A network error stopped the stream.",
        3: "This browser cannot decode the video.",
        4: "The stream is not available.",
      };
      showPlayerError(reasons[code] || "The video failed to play.");
    });

    els.player.addEventListener("pointermove", poke);
    els.player.addEventListener("pointerdown", poke);

    document.addEventListener("keydown", keyboard);
    document.addEventListener("fullscreenchange", () => {
      els.fullscreen.setAttribute("aria-pressed", String(Boolean(document.fullscreenElement)));
      els.fullscreen.setAttribute("aria-label", document.fullscreenElement ? "Exit fullscreen" : "Fullscreen");
    });
    if (!document.pictureInPictureEnabled) els.pip.hidden = true;

    window.addEventListener("popstate", () => {
      if (!els.player.hidden) teardownPlayer();
      else if (!els.detailLayer.hidden) closeDetail();
    });
    window.addEventListener("pagehide", () => {
      const player = state.player;
      if (player.item && !player.error) saveCurrentProgress(true);
      const session = player.session;
      if (!session) return;
      fetch(`/api/player/session/${encodeURIComponent(session)}`, {
        method: "DELETE",
        keepalive: true,
      }).catch(() => {});
    });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden" && !els.player.hidden && !state.player.error) {
        saveCurrentProgress(true);
      }
    });

    renderVolume();
  }

  async function loadSettings() {
    try {
      const response = await fetch("/api/settings", { headers: { Accept: "application/json" } });
      if (response.ok) {
        const data = await response.json();
        if (data && (data.player === "inbuilt" || data.player === "vlc")) {
          state.settings.player = data.player;
        }
      }
    } catch { /* defaults to VLC */ }
  }

  async function ping() {
    try {
      const response = await fetch("/api/health", { headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error("down");
      setConnection(true, "Connected");
    } catch {
      setConnection(false, "Server offline");
    }
  }

  function viewFromHash() {
    const name = (window.location.hash || "").replace(/^#/, "");
    const views = ["home", "movies", "shows", "list"];
    state.view = views.includes(name) ? name : "home";
  }

  viewFromHash();
  window.addEventListener("hashchange", () => {
    viewFromHash();
    renderView();
  });

  wire();
  wireProfiles();
  UI.watchDownloads();
  loadSettings();
  ping();
  loadProfiles().then(() => loadLibrary());
  window.setInterval(ping, 60000);
})();
