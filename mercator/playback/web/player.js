const $ = (id) => document.getElementById(id);
const video = $("video");
const seek = $("seek");
const seekPreview = $("seek-preview");
const seekImage = $("seek-image");
let catalog = [];
let timeline = [];
let total = 0;
let selected = -1;
let loadingClip = null;
let scrubbing = false;
let previewPath = "";
let previewTimer;
let live = false;
let liveAvailable = false;
let liveRequest = 0;

const dateLabel = (day) => day.split("-").reverse().join("/");
const clipTime = (clip) => clip.start.slice(11, 19);
const clock = (seconds) => {
  const whole = Math.max(0, Math.floor(seconds));
  return [Math.floor(whole / 3600), Math.floor((whole % 3600) / 60), whole % 60]
    .map((unit) => String(unit).padStart(2, "0")).join(":");
};

function drawProgress(seconds = live ? total : (timeline[selected]?.offset ?? 0) + video.currentTime) {
  const position = Math.min(total, Math.max(0, seconds));
  seek.value = position;
  seek.style.setProperty("--progress", total ? (position / total) * 100 + "%" : "0%");
  $("elapsed").textContent = live && !scrubbing ? "Agora" : clock(position);
  seek.setAttribute("aria-valuetext", clock(position));
  const point = locate(position);
  const current = point ? clipClock(timeline[point.index], point.offset) : "";
  $("timeline-time").textContent = live && !scrubbing ? "Ao vivo" : current;
  const markers = [...$("filmstrip").children];
  const active = markers.findLast((marker) => Number(marker.dataset.position) <= position);
  for (const marker of markers) marker.setAttribute("aria-current", String(marker === active));
}

function clipClock(clip, offset) {
  const [hours, minutes, seconds] = clipTime(clip).split(":").map(Number);
  return clock((hours * 3600 + minutes * 60 + seconds + offset) % 86400);
}

function thumbnail(clip, seconds = 0) {
  const frame = document.createElement("span");
  frame.className = "thumbnail";
  const image = document.createElement("img");
  image.alt = "";
  image.loading = "lazy";
  image.decoding = "async";
  image.width = 320;
  image.height = 180;
  image.src = "/api/clips/" + clip.id + "/preview?t=" + Math.floor(seconds);
  image.addEventListener("error", () => { image.hidden = true; });
  frame.append(image);
  return frame;
}

function updatePlaybackButtons() {
  const paused = video.paused || video.ended;
  $("play").textContent = paused ? "▶" : "Ⅱ";
  $("play").setAttribute("aria-label", paused ? "Reproduzir" : "Pausar");
  $("screen-play").hidden = !paused || !$("media-message").hidden;
}

function renderList() {
  const rows = timeline.map((clip, index) => {
    const item = document.createElement("button");
    item.className = "segment-item";
    item.type = "button";
    item.addEventListener("click", () => selectClip(index, 0, true));

    const meta = document.createElement("span");
    meta.className = "segment-meta";
    const name = document.createElement("span");
    name.className = "segment-start";
    name.textContent = clipTime(clip);
    const length = document.createElement("span");
    length.className = "segment-duration";
    length.textContent = clock(clip.duration).replace(/^00:/, "");
    const icon = document.createElement("span");
    icon.className = "segment-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = "▶";
    meta.append(name, length);
    item.append(thumbnail(clip), meta, icon);
    return item;
  });
  if (!rows.length) {
    const message = document.createElement("p");
    message.className = "segment-empty";
    message.textContent = "Nenhum segmento fechado para exibir.";
    rows.push(message);
  }
  $("segments").replaceChildren(...rows);
}

function renderFilmstrip() {
  const count = Math.min(timeline.length, 7);
  const last = timeline.at(-1)?.offset ?? 0;
  const markers = [];
  for (let index = 0; index < count; index++) {
    const position = timeline.length <= 7 ? timeline[index].offset : last * index / (count - 1);
    const point = locate(position);
    if (!point) continue;
    const clip = timeline[point.index];
    const button = document.createElement("button");
    button.type = "button";
    button.className = "filmstrip-item";
    button.dataset.position = position;
    const label = document.createElement("span");
    label.textContent = clipClock(clip, point.offset).slice(0, 5);
    button.setAttribute("aria-label", "Reproduzir a partir de " + clipClock(clip, point.offset));
    button.addEventListener("click", () => selectClip(point.index, point.offset, true));
    button.append(thumbnail(clip, point.offset), label);
    markers.push(button);
  }
  $("filmstrip").replaceChildren(...markers);
}

function markSelected() {
  const rows = $("segments").querySelectorAll("button");
  rows.forEach((row, index) => row.setAttribute("aria-current", String(index === selected)));
  const row = rows[selected];
  if (row) {
    const panel = $("segments");
    if (row.offsetTop < panel.scrollTop) {
      panel.scrollTop = row.offsetTop;
    } else if (row.offsetTop + row.offsetHeight > panel.scrollTop + panel.clientHeight) {
      panel.scrollTop = row.offsetTop + row.offsetHeight - panel.clientHeight;
    }
  }
}

function attemptPlay() {
  video.play().catch((error) => {
    if (error.name !== "AbortError" && error.name !== "NotAllowedError") showMediaError();
  });
}

function showMediaError() {
  showMediaMessage(live
    ? "O sinal ao vivo foi interrompido. Clique em Ao vivo para tentar novamente."
    : "O navegador não conseguiu reproduzir este trecho. Você pode abri-lo no player VLC do Mercator.");
}

function showMediaMessage(text, connecting = false) {
  const message = $("media-message");
  message.textContent = text;
  message.classList.toggle("connecting", connecting);
  message.hidden = false;
  updatePlaybackButtons();
}

function updateLiveMode() {
  $("live").disabled = !liveAvailable;
  $("live").setAttribute("aria-pressed", String(live));
  for (const id of ["back", "forward"]) $(id).disabled = live || !timeline.length;
  $("play").disabled = !live && !timeline.length;
  $("fullscreen").disabled = !live && !timeline.length;
}

function startLive() {
  if (!liveAvailable || (live && !video.paused && !video.ended && video.readyState >= 2)) return;
  live = true;
  loadingClip = null;
  scrubbing = false;
  selected = -1;
  hidePreview();
  const date = $("date");
  if (date.options.length && date.selectedIndex !== 0) {
    date.selectedIndex = 0;
    loadDay(date.value, null, 0, true);
  }
  markSelected();
  updateLiveMode();
  $("clip-name").textContent = "Câmera 01";
  $("clip-date").textContent = "";
  video.removeAttribute("poster");
  video.src = "/api/live?v=" + (++liveRequest);
  showMediaMessage("Conectando ao sinal ao vivo…", true);
  drawProgress();
  attemptPlay();
}

function selectClip(index, time = 0, autoplay = false) {
  const clip = timeline[index];
  if (!clip) return;
  live = false;
  updateLiveMode();
  selected = index;
  const source = "/api/clips/" + clip.id;
  $("media-message").hidden = true;
  if (video.getAttribute("src") === source + "/video" && video.readyState >= 1) {
    video.currentTime = time;
    if (autoplay) attemptPlay();
  } else {
    loadingClip = {time, autoplay};
    video.poster = source + "/poster";
    video.src = source + "/video";
    if (autoplay) attemptPlay();
  }
  $("clip-name").textContent = "Trecho das " + clipTime(clip);
  $("clip-date").textContent = dateLabel(clip.start.slice(0, 10));
  markSelected();
  updatePlaybackButtons();
  drawProgress(clip.offset + time);
}

function loadDay(day, previous = null, time = 0, keepLive = false) {
  hidePreview();
  total = 0;
  timeline = catalog.filter((clip) => clip.start.startsWith(day + "T")).map((clip) => {
    const offset = total;
    total += clip.duration;
    return {...clip, offset};
  });
  seek.max = total || 1;
  selected = timeline.findIndex((clip) => clip.id === previous);
  const hasClips = timeline.length > 0;
  for (const id of ["seek", "play", "screen-play", "back", "forward", "latest", "fullscreen"]) {
    $(id).disabled = !hasClips;
  }
  $("total").textContent = clock(total);
  $("summary").textContent = hasClips
    ? "Trechos das " + clipTime(timeline[0]) + " às " + clipTime(timeline[timeline.length - 1])
    : "Os segmentos aparecem aqui quando estiverem fechados.";
  $("segment-count").textContent = timeline.length + (timeline.length === 1 ? " arquivo" : " arquivos");
  renderList();
  renderFilmstrip();
  if (keepLive) {
    selected = -1;
    markSelected();
    drawProgress();
  } else if (selected !== -1) {
    markSelected();
    drawProgress(timeline[selected].offset + time);
  } else if (hasClips) {
    video.pause();
    selectClip(0);
  } else {
    live = false;
    video.pause();
    video.removeAttribute("src");
    video.removeAttribute("poster");
    video.load();
    $("clip-name").textContent = "Selecione um trecho";
    $("clip-date").textContent = "";
    $("media-message").hidden = true;
    drawProgress(0);
  }
  updateLiveMode();
}

function locate(seconds) {
  const position = Math.max(0, Math.min(total - 0.001, seconds));
  const index = timeline.findIndex((clip) => position < clip.offset + clip.duration);
  return index < 0 ? null : {index, offset: position - timeline[index].offset};
}

function goTo(seconds) {
  const point = locate(seconds);
  if (point) selectClip(point.index, point.offset, live || (!video.paused && !video.ended));
}

function hidePreview() {
  clearTimeout(previewTimer);
  seekPreview.hidden = true;
  previewPath = "";
}

function showPreview(seconds) {
  const point = locate(seconds);
  if (!point) return;
  seekPreview.hidden = false;
  $("seek-time").textContent = clock(seconds);
  const width = $("seek-wrap").clientWidth;
  const half = seekPreview.offsetWidth / 2;
  seekPreview.style.left = Math.max(half, Math.min(width - half, width * seconds / total)) + "px";

  const clip = timeline[point.index];
  const frame = Math.floor(point.offset / 3) * 3;
  const path = "/api/clips/" + clip.id + "/preview?t=" + frame;
  if (path === previewPath) return;
  clearTimeout(previewTimer);
  previewPath = path;
  const ready = seekImage.getAttribute("src") === path && seekImage.complete && seekImage.naturalWidth > 0;
  seekImage.hidden = !ready;
  if (!ready) previewTimer = setTimeout(() => { seekImage.src = path; }, 100);
}

function hoverPreview(event) {
  if (scrubbing || event.pointerType === "touch" || !total) return;
  const track = seek.getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (event.clientX - track.left - 7.5) / (track.width - 15)));
  showPreview(total * ratio);
}

async function loadCatalog() {
  $("refresh").disabled = true;
  try {
    const response = await fetch("/api/clips");
    if (!response.ok) throw new Error("Pasta indisponível");
    const data = await response.json();
    const previous = timeline[selected]?.id;
    const time = video.currentTime;
    const date = $("date");
    const currentDay = date.value;
    catalog = data.clips;
    const days = [...new Set(catalog.map((clip) => clip.start.slice(0, 10)))].reverse();
    date.replaceChildren(...days.map((day) => new Option(dateLabel(day), day)));
    date.disabled = !days.length;
    date.value = days.includes(currentDay) ? currentDay : (days[0] || "");
    liveAvailable = data.live;
    loadDay(date.value, previous, time, live);
    $("recording").hidden = !data.active;
  } catch {
    $("summary").textContent = "Não foi possível carregar os trechos. Confira o HD e clique em Atualizar.";
  } finally {
    $("refresh").disabled = false;
  }
}

function togglePlay() {
  if (live) {
    if (video.paused || video.ended) {
      startLive();
    } else {
      video.pause();
      video.removeAttribute("src");
      video.load();
      showMediaMessage("Ao vivo pausado. Clique em Reproduzir para voltar ao sinal.", true);
    }
    return;
  }
  if (selected === -1) return;
  if (video.paused || video.ended) {
    if (video.ended) selectClip(0, 0, true);
    else attemptPlay();
  } else {
    video.pause();
  }
}

video.addEventListener("loadedmetadata", () => {
  if (loadingClip) {
    const {time, autoplay} = loadingClip;
    loadingClip = null;
    if (time) video.currentTime = time;
    if (autoplay) attemptPlay();
  }
});
video.addEventListener("timeupdate", () => {
  if (!scrubbing && !loadingClip) drawProgress();
});
video.addEventListener("ended", () => {
  if (live) {
    showMediaError();
    return;
  }
  if (selected + 1 < timeline.length) selectClip(selected + 1, 0, true);
  else drawProgress(total);
  updatePlaybackButtons();
});
video.addEventListener("error", () => {
  if (live || selected >= 0) showMediaError();
});
video.addEventListener("playing", () => {
  if (live) {
    $("media-message").hidden = true;
    updatePlaybackButtons();
  }
});
for (const event of ["play", "pause", "loadeddata"]) video.addEventListener(event, updatePlaybackButtons);
video.addEventListener("click", togglePlay);
$("screen-play").addEventListener("click", togglePlay);
$("play").addEventListener("click", togglePlay);
$("refresh").addEventListener("click", loadCatalog);
$("live").addEventListener("click", startLive);
$("date").addEventListener("change", (event) => loadDay(event.target.value));
$("latest").addEventListener("click", () => selectClip(timeline.length - 1, 0, true));
$("back").addEventListener("click", () => goTo(Number(seek.value) - 10));
$("forward").addEventListener("click", () => goTo(Number(seek.value) + 10));
$("fullscreen").addEventListener("click", () => {
  if (video.requestFullscreen) video.requestFullscreen().catch(() => {});
  else video.webkitEnterFullscreen?.();
});
seek.addEventListener("input", () => {
  scrubbing = true;
  drawProgress(Number(seek.value));
  showPreview(Number(seek.value));
});
seek.addEventListener("change", () => {
  scrubbing = false;
  goTo(Number(seek.value));
  if (!seek.matches(":hover")) hidePreview();
});
seek.addEventListener("pointerenter", hoverPreview);
seek.addEventListener("pointermove", hoverPreview);
seek.addEventListener("pointerleave", () => { if (!scrubbing) hidePreview(); });
seek.addEventListener("pointerup", (event) => { if (event.pointerType === "touch") hidePreview(); });
seek.addEventListener("pointercancel", () => { scrubbing = false; hidePreview(); });
seek.addEventListener("blur", hidePreview);
seekImage.addEventListener("load", () => {
  seekImage.hidden = seekImage.getAttribute("src") !== previewPath;
});
seekImage.addEventListener("error", () => { seekImage.hidden = true; });
document.addEventListener("keydown", (event) => {
  if (event.target.closest("input, select, button")) return;
  if (event.code === "Space") {
    event.preventDefault();
    togglePlay();
  } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    goTo(Number(seek.value) + (event.key === "ArrowLeft" ? -10 : 10));
  }
});
loadCatalog();
