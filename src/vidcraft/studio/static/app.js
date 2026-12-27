/* VidCraft Studio — self-contained dark-theme review UI (vanilla JS, no Node). */
(function () {
  "use strict";

  const STATE = {
    token: "",
    projects: [],
    profiles: [],
    projectId: "",
    project: null,
    timeline: null,
    assets: [],
    revisions: [],
    profilesExport: [],
    comments: [],
    approval: null,
    jobs: [],
    frame: 0,
    durationFrames: 0,
    fps: 30,
    selectedClipId: "",
    compare: false,
    diff: null,
    jobsTimer: null,
    frameRequestSeq: 0,
    viewingRevision: null,
  };

  const $ = (id) => document.getElementById(id);

  const els = {
    projectSelect: $("project-select"),
    refreshBtn: $("refresh-btn"),
    authPanel: $("auth-panel"),
    tokenForm: $("token-form"),
    tokenInput: $("token-input"),
    loadingBar: $("loading-bar"),
    loadingText: $("loading-text"),
    errorBanner: $("error-banner"),
    errorText: $("error-text"),
    errorDismiss: $("error-dismiss"),
    statusLine: $("status-line"),
    app: $("studio-app"),
    projectList: $("project-list"),
    assetList: $("asset-list"),
    assetsEmpty: $("assets-empty"),
    revisionList: $("revision-list"),
    revisionsEmpty: $("revisions-empty"),
    compareToggle: $("compare-toggle"),
    compareFrom: $("compare-from"),
    compareTo: $("compare-to"),
    revisionDiff: $("revision-diff"),
    revisionBadge: $("revision-badge"),
    player: $("player"),
    frameImage: $("frame-image"),
    playerEmpty: $("player-empty"),
    compareStrip: $("compare-strip"),
    compareBeforeImg: $("compare-before-img"),
    compareAfterImg: $("compare-after-img"),
    compareBeforeLabel: $("compare-before-label"),
    compareAfterLabel: $("compare-after-label"),
    playPauseBtn: $("play-pause-btn"),
    prevFrameBtn: $("prev-frame-btn"),
    nextFrameBtn: $("next-frame-btn"),
    seekSlider: $("seek-slider"),
    timeReadout: $("time-readout"),
    frameReadout: $("frame-readout"),
    waveformState: $("waveform-state"),
    waveform: $("waveform"),
    timelineRuler: $("timeline-ruler"),
    timelineTracks: $("timeline-tracks"),
    timelineMeta: $("timeline-meta"),
    timelineEmpty: $("timeline-empty"),
    clipDetail: $("clip-detail"),
    renderPreviewBtn: $("render-preview-btn"),
    jobsList: $("jobs-list"),
    jobsEmpty: $("jobs-empty"),
    commentForm: $("comment-form"),
    commentAuthor: $("comment-author"),
    commentVerdict: $("comment-verdict"),
    commentFrameHint: $("comment-frame-hint"),
    commentText: $("comment-text"),
    commentList: $("comment-list"),
    commentsEmpty: $("comments-empty"),
    approvalStatus: $("approval-status"),
    approveBtn: $("approve-btn"),
    changesBtn: $("changes-btn"),
    exportProfile: $("export-profile"),
    exportSubtitles: $("export-subtitles"),
    exportStrict: $("export-strict"),
    exportBtn: $("export-btn"),
    exportStatus: $("export-status"),
  };

  function setStatus(message) {
    els.statusLine.textContent = message || "";
  }

  function setLoading(on, text) {
    els.loadingBar.hidden = !on;
    els.app.setAttribute("aria-busy", on ? "true" : "false");
    if (text) els.loadingText.textContent = text;
  }

  function showError(err) {
    const message = err && err.message ? err.message : String(err);
    const code = err && err.code ? `[${err.code}] ` : "";
    els.errorText.textContent = code + message;
    els.errorBanner.hidden = false;
  }

  function clearError() {
    els.errorBanner.hidden = true;
    els.errorText.textContent = "";
  }

  function tokenQuery(extra) {
    const params = new URLSearchParams(extra || {});
    params.set("token", STATE.token);
    return params.toString();
  }

  async function api(path, options) {
    const opts = Object.assign({ method: "GET", headers: {} }, options || {});
    opts.headers = Object.assign({}, opts.headers, {
      "X-VidCraft-Token": STATE.token,
    });
    if (opts.body && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(path, opts);
    } catch (networkErr) {
      const e = new Error("Studio server is unreachable: " + networkErr.message);
      e.code = "NETWORK";
      throw e;
    }
    let payload = null;
    try {
      payload = await res.json();
    } catch (_jsonErr) {
      payload = null;
    }
    if (!res.ok || (payload && payload.ok === false)) {
      const body = (payload && payload.error) || {};
      const err = new Error(body.message || `Request failed (${res.status})`);
      err.code = body.code || String(res.status);
      err.status = res.status;
      err.details = body.details;
      err.suggestions = body.suggestions;
      throw err;
    }
    return payload || {};
  }

  function mediaUrl(path, params) {
    return `${path}?${tokenQuery(params)}`;
  }

  function formatTime(seconds) {
    const sec = Math.max(0, Number(seconds) || 0);
    const m = Math.floor(sec / 60);
    const s = sec - m * 60;
    return `${String(m).padStart(2, "0")}:${s.toFixed(2).padStart(5, "0")}`;
  }

  function frameToSec(frame) {
    return frame / (STATE.fps || 30);
  }

  function secToFrame(sec) {
    return Math.max(0, Math.min(STATE.durationFrames, Math.round(sec * (STATE.fps || 30))));
  }

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  // ---------------- token + startup ----------------
  function readTokenFromUrl() {
    const params = new URLSearchParams(window.location.search);
    return params.get("token") || "";
  }

  function ensureToken() {
    if (STATE.token) {
      els.authPanel.hidden = true;
      return true;
    }
    els.authPanel.hidden = false;
    els.app.setAttribute("aria-busy", "false");
    els.tokenInput.focus();
    return false;
  }

  els.tokenForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const value = els.tokenInput.value.trim();
    if (!value) return;
    STATE.token = value;
    els.authPanel.hidden = true;
    clearError();
    await boot();
  });

  els.errorDismiss.addEventListener("click", clearError);

  // ---------------- project list + load ----------------
  async function loadProjects() {
    const data = await api("/api/projects");
    STATE.projects = data.projects || [];
    STATE.profiles = data.profiles || [];
    renderProjectSelect();
    renderProjectList();
    if (!STATE.projectId && STATE.projects.length) {
      const requested = new URLSearchParams(window.location.search).get("project_id");
      const chosen = STATE.projects.find((p) => p.project_id === requested) || STATE.projects[0];
      await openProject(chosen.project_id);
    } else if (!STATE.projects.length) {
      renderEmptyProjectState();
    }
  }

  function renderProjectSelect() {
    clear(els.projectSelect);
    if (!STATE.projects.length) {
      const opt = make("option", "", "No projects yet");
      opt.value = "";
      els.projectSelect.appendChild(opt);
      return;
    }
    for (const project of STATE.projects) {
      const opt = make("option", "", `${project.name || project.project_id} — ${project.project_id}`);
      opt.value = project.project_id;
      opt.selected = project.project_id === STATE.projectId;
      els.projectSelect.appendChild(opt);
    }
  }

  function renderProjectList() {
    clear(els.projectList);
    if (!STATE.projects.length) {
      els.projectList.appendChild(make("p", "empty-state", "No projects in this workspace. Create one with vidcraft MCP/CLI."));
      return;
    }
    for (const project of STATE.projects) {
      const item = make("div", "list-item clickable" + (project.project_id === STATE.projectId ? " active" : ""));
      item.setAttribute("role", "button");
      item.tabIndex = 0;
      item.appendChild(make("div", "title", project.name || project.project_id));
      item.appendChild(make("div", "meta", `${project.project_id} · rev ${project.revision || "—"} · ${project.profile_id || ""}`));
      const activate = () => openProject(project.project_id);
      item.addEventListener("click", activate);
      item.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); activate(); }
      });
      els.projectList.appendChild(item);
    }
  }

  function renderEmptyProjectState() {
    els.playerEmpty.hidden = false;
    els.playerEmpty.textContent = "No projects in this workspace yet.";
    els.timelineEmpty.hidden = false;
    els.timelineEmpty.textContent = "Open a project to view its timeline.";
  }

  els.projectSelect.addEventListener("change", async () => {
    if (els.projectSelect.value) await openProject(els.projectSelect.value);
  });
  els.refreshBtn.addEventListener("click", () => refreshCurrent());

  async function openProject(projectId) {
    clearError();
    setLoading(true, "Loading project…");
    try {
      STATE.projectId = projectId;
      STATE.viewingRevision = null;
      const [overview, timeline, comments, approval, jobs, revisions, profiles] = await Promise.all([
        api(`/api/project?project_id=${encodeURIComponent(projectId)}`),
        api(`/api/timeline?project_id=${encodeURIComponent(projectId)}`),
        api(`/api/comments?project_id=${encodeURIComponent(projectId)}`),
        api(`/api/approval?project_id=${encodeURIComponent(projectId)}`),
        api(`/api/jobs?project_id=${encodeURIComponent(projectId)}`),
        api(`/api/revisions?project_id=${encodeURIComponent(projectId)}`),
        api("/api/export/profiles"),
      ]);
      STATE.project = overview.project;
      STATE.assets = overview.assets || [];
      STATE.timeline = timeline;
      STATE.comments = comments.comments || [];
      STATE.approval = approval;
      STATE.jobs = jobs.jobs || [];
      STATE.revisions = revisions.revisions || [];
      STATE.profilesExport = profiles.profiles || [];
      STATE.durationFrames = Math.max(1, Number(timeline.duration_frames) || 1);
      STATE.fps = Number(timeline.fps) || 30;
      STATE.frame = 0;
      STATE.selectedClipId = "";
      renderProjectSelect();
      renderProjectList();
      renderAssets();
      renderRevisions();
      renderTimeline();
      renderComments();
      renderApproval();
      renderExportProfiles();
      renderJobs();
      updateFrameControls();
      updateApprovalButtons();
      await loadMediaForCurrentProject();
      await loadWaveform();
      setStatus(`Loaded ${projectId} at revision ${STATE.project.revision}`);
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
  }

  async function refreshCurrent() {
    if (!STATE.projectId) {
      await loadProjects();
      return;
    }
    await openProject(STATE.projectId);
  }

  // ---------------- assets ----------------
  function renderAssets() {
    clear(els.assetList);
    els.assetsEmpty.hidden = STATE.assets.length > 0;
    for (const asset of STATE.assets) {
      const li = make("li", "list-item");
      li.appendChild(make("div", "title", `${asset.kind.toUpperCase()} · ${asset.name || asset.asset_id}`));
      const bits = [asset.asset_id, asset.status];
      if (asset.width && asset.height) bits.push(`${asset.width}x${asset.height}`);
      if (asset.duration_sec) bits.push(`${asset.duration_sec}s`);
      if (!asset.file_present) bits.push("offline");
      li.appendChild(make("div", "meta", bits.join(" · ")));
      els.assetList.appendChild(li);
    }
  }

  // ---------------- media player ----------------
  async function loadMediaForCurrentProject() {
    const pid = STATE.projectId;
    if (!pid) return;
    const rev = STATE.viewingRevision || (STATE.project && STATE.project.revision);
    const previewUrl = mediaUrl("/api/media/stream", {
      project_id: pid, kind: "preview", revision: String(rev || 1),
    });
    els.playerEmpty.hidden = true;
    els.player.hidden = false;
    els.frameImage.hidden = true;
    els.player.src = previewUrl;
    els.player.load();
    els.player.onerror = () => {
      // No preview mp4 yet: fall back to per-frame PNG scrubbing.
      els.player.hidden = true;
      els.frameImage.hidden = false;
      loadFrameImage(STATE.frame);
    };
    els.player.onloadedmetadata = () => {
      const videoFrames = Number.isFinite(els.player.duration)
        ? Math.max(1, Math.round(els.player.duration * STATE.fps))
        : STATE.durationFrames;
      STATE.durationFrames = Math.max(STATE.durationFrames, videoFrames);
      updateFrameControls();
      seekToFrame(STATE.frame, false);
    };
    els.player.ontimeupdate = () => {
      if (!els.player.paused) {
        const frame = secToFrame(els.player.currentTime || 0);
        if (frame !== STATE.frame) {
          STATE.frame = frame;
          updateFrameControls();
          updatePlayhead();
          updateCommentPin();
        }
      }
    };
    els.player.onplay = () => {
      els.playPauseBtn.textContent = "⏸";
      els.playPauseBtn.setAttribute("aria-label", "Pause");
    };
    els.player.onpause = () => {
      els.playPauseBtn.textContent = "▶";
      els.playPauseBtn.setAttribute("aria-label", "Play");
    };
    updateFrameControls();
  }

  async function loadFrameImage(frame) {
    if (!STATE.projectId) return;
    const rev = STATE.viewingRevision || (STATE.project && STATE.project.revision);
    const seq = ++STATE.frameRequestSeq;
    const url = mediaUrl("/api/frame", {
      project_id: STATE.projectId,
      revision: String(rev || 1),
      frame: String(frame),
      quality: "standard",
    });
    try {
      const res = await fetch(url, { headers: { "X-VidCraft-Token": STATE.token } });
      if (!res.ok) throw new Error("Frame preview unavailable");
      const blob = await res.blob();
      if (seq !== STATE.frameRequestSeq) return;
      const objectUrl = URL.createObjectURL(blob);
      const previous = els.frameImage.dataset.objectUrl;
      els.frameImage.src = objectUrl;
      els.frameImage.dataset.objectUrl = objectUrl;
      if (previous) URL.revokeObjectURL(previous);
      els.frameImage.hidden = false;
      els.playerEmpty.hidden = true;
    } catch (err) {
      if (seq === STATE.frameRequestSeq && els.frameImage.hidden) {
        els.playerEmpty.hidden = false;
        els.playerEmpty.textContent = "No preview video/frame rendered for this revision yet.";
      }
    }
  }

  function updateFrameControls() {
    const max = Math.max(1, STATE.durationFrames);
    els.seekSlider.max = String(max);
    els.seekSlider.value = String(Math.min(STATE.frame, max));
    els.frameReadout.textContent = `frame ${STATE.frame}`;
    els.timeReadout.textContent = `${formatTime(frameToSec(STATE.frame))} / ${formatTime(frameToSec(max))}`;
    const revision = STATE.viewingRevision || (STATE.project && STATE.project.revision) || "—";
    els.revisionBadge.textContent = `rev ${revision}${STATE.viewingRevision && STATE.project && STATE.viewingRevision !== STATE.project.revision ? " (history)" : ""}`;
    updateCommentPin();
    updatePlayhead();
  }

  function updateCommentPin() {
    els.commentFrameHint.textContent = `Pinned to frame ${STATE.frame} · ${formatTime(frameToSec(STATE.frame))}`;
  }

  function seekToFrame(frame, loadImage) {
    const max = Math.max(0, STATE.durationFrames);
    STATE.frame = Math.max(0, Math.min(max, Math.round(frame)));
    updateFrameControls();
    const sec = frameToSec(STATE.frame);
    if (!els.player.hidden && els.player.src) {
      try { els.player.currentTime = sec; } catch (_ignore) { /* not ready */ }
    }
    if ((loadImage !== false) && !els.frameImage.hidden) {
      loadFrameImage(STATE.frame);
    }
  }

  function stepFrame(delta) {
    if (!els.player.paused) els.player.pause();
    seekToFrame(STATE.frame + delta, true);
  }

  function togglePlay() {
    if (els.player.hidden || !els.player.src) {
      loadFrameImage(STATE.frame);
      return;
    }
    if (els.player.paused) {
      els.player.play().catch(() => loadFrameImage(STATE.frame));
    } else {
      els.player.pause();
    }
  }

  els.playPauseBtn.addEventListener("click", togglePlay);
  els.prevFrameBtn.addEventListener("click", () => stepFrame(-1));
  els.nextFrameBtn.addEventListener("click", () => stepFrame(1));
  els.seekSlider.addEventListener("input", () => {
    if (!els.player.paused) els.player.pause();
    seekToFrame(Number(els.seekSlider.value), true);
  });

  // ---------------- waveform ----------------
  async function loadWaveform() {
    if (!STATE.projectId) return;
    els.waveformState.textContent = "Loading peaks…";
    const rev = STATE.viewingRevision || (STATE.project && STATE.project.revision) || 1;
    let data = null;
    try {
      data = await api(`/api/waveform?project_id=${encodeURIComponent(STATE.projectId)}&revision=${rev}&kind=preview`);
    } catch (_err) {
      data = null;
    }
    if ((!data || !data.available) && STATE.assets.length) {
      const audioAsset = STATE.assets.find((a) => (a.kind === "audio" || a.kind === "video") && a.streamable);
      if (audioAsset) {
        try {
          data = await api(`/api/waveform?project_id=${encodeURIComponent(STATE.projectId)}&kind=source&asset_id=${encodeURIComponent(audioAsset.asset_id)}`);
        } catch (_err2) {
          data = null;
        }
      }
    }
    drawWaveform(data && data.available ? data.peaks || [] : []);
    els.waveformState.textContent = data && data.available
      ? `${data.bins || (data.peaks || []).length} peak bins · ${Number(data.duration_sec || 0).toFixed(1)}s`
      : "No audio peaks yet.";
  }

  function drawWaveform(peaks) {
    const canvas = els.waveform;
    if (!canvas || !canvas.getContext) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#0a0f18";
    ctx.fillRect(0, 0, w, h);
    if (!peaks.length) {
      ctx.fillStyle = "#4d5b70";
      ctx.font = "12px sans-serif";
      ctx.fillText("No waveform available", 10, h / 2 + 4);
      return;
    }
    const mid = h / 2;
    const step = w / peaks.length;
    ctx.fillStyle = "#5b9dff";
    peaks.forEach((p, i) => {
      const amp = Math.max(1, Math.min(1, Number(p) || 0) * (h * 0.44));
      const x = i * step;
      ctx.fillRect(x, mid - amp, Math.max(1, step * 0.72), amp * 2);
    });
  }

  // ---------------- timeline ----------------
  function renderTimeline() {
    const tl = STATE.timeline;
    clear(els.timelineTracks);
    clear(els.timelineRuler);
    if (!tl) {
      els.timelineEmpty.hidden = false;
      return;
    }
    const duration = Math.max(1, Number(tl.duration_frames) || 1);
    els.timelineMeta.textContent = `${duration} frames · ${Number(tl.fps || 30).toFixed(2)} fps · ${tl.profile || ""}`;
    const clips = tl.clips || [];
    els.timelineEmpty.hidden = clips.length > 0;
    // Ruler ticks (up to 8).
    const tickCount = Math.min(8, Math.max(2, Math.floor(duration / Math.max(1, Math.round(STATE.fps)))));
    for (let i = 0; i <= tickCount; i++) {
      const frac = i / tickCount;
      const span = make("span", "", formatTime(frameToSec(Math.round(duration * frac))));
      span.dataset.frac = String(frac);
      span.style.left = `${(frac * 100).toFixed(2)}%`;
      els.timelineRuler.appendChild(span);
    }
    const tracks = tl.tracks || [];
    for (const track of tracks) {
      const row = make("div", "track-row");
      row.setAttribute("role", "listitem");
      const label = make("div", "track-label", track.id);
      label.title = `${track.id} · ${track.type}${track.muted ? " · muted" : ""}`;
      const lane = make("div", "track-lane");
      lane.dataset.trackId = track.id;
      lane.addEventListener("click", (ev) => {
        if (ev.target === lane) {
          const rect = lane.getBoundingClientRect();
          const frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
          if (!els.player.paused) els.player.pause();
          seekToFrame(Math.round(frac * duration), true);
        }
      });
      const trackClips = clips.filter((c) => c.clip_id && (c.track_id === track.id));
      for (const clip of trackClips) {
        const leftPct = (clip.start_frame / duration) * 100;
        const widthPct = Math.max(1.5, (clip.duration_frames / duration) * 100);
        const block = make("button", "clip-block " + clip.track_type + (clip.enabled ? "" : " disabled") + (STATE.selectedClipId === clip.clip_id ? " selected" : ""));
        block.type = "button";
        block.style.left = `${leftPct.toFixed(2)}%`;
        block.style.width = `${widthPct.toFixed(2)}%`;
        const text = clip.kind === "text"
          ? (clip.text || "text")
          : (clip.asset_id || clip.kind || "clip");
        block.textContent = clip.template_role ? `${clip.template_role}: ${text}` : text;
        block.title = `${clip.clip_id} · frames ${clip.start_frame}–${clip.start_frame + clip.duration_frames}`;
        block.setAttribute("aria-label", `Clip ${clip.clip_id} on ${clip.track_id}, ${clip.duration_frames} frames`);
        block.addEventListener("click", (ev) => {
          ev.stopPropagation();
          STATE.selectedClipId = clip.clip_id;
          renderTimeline();
          showClipDetail(clip);
          seekToFrame(clip.start_frame, true);
        });
        lane.appendChild(block);
      }
      row.appendChild(label);
      row.appendChild(lane);
      els.timelineTracks.appendChild(row);
    }
    updatePlayhead();
    if (STATE.selectedClipId) {
      const found = clips.find((c) => c.clip_id === STATE.selectedClipId);
      if (found) showClipDetail(found);
    }
  }

  function showClipDetail(clip) {
    els.clipDetail.textContent =
      `Selected ${clip.clip_id} · ${clip.kind} · ${clip.track_id} · ` +
      `frames ${clip.start_frame}–${clip.start_frame + clip.duration_frames} ` +
      `(${Number(clip.start_sec).toFixed(2)}s–${Number(clip.start_sec + clip.duration_sec).toFixed(2)}s)` +
      (clip.asset_id ? ` · asset ${clip.asset_id}` : "") +
      (clip.template_role ? ` · template role ${clip.template_role}` : "") +
      (clip.template_instance_id ? ` @ ${clip.template_instance_id}` : "");
  }

  function updatePlayhead() {
    const lanes = els.timelineTracks.querySelectorAll(".track-lane");
    if (!lanes.length) return;
    const duration = Math.max(1, Number(STATE.timeline && STATE.timeline.duration_frames) || 1);
    const pct = `${Math.max(0, Math.min(100, (STATE.frame / duration) * 100)).toFixed(2)}%`;
    lanes.forEach((lane) => {
      let head = lane.querySelector(".playhead");
      if (!head) {
        head = make("div", "playhead");
        lane.appendChild(head);
      }
      head.style.left = pct;
    });
  }

  // ---------------- revisions & compare ----------------
  function renderRevisions() {
    clear(els.revisionList);
    els.revisionsEmpty.hidden = STATE.revisions.length > 0;
    const current = STATE.project ? STATE.project.revision : null;
    for (const rev of STATE.revisions) {
      const item = make("li", "list-item clickable" + (rev.revision === (STATE.viewingRevision || current) ? " active" : ""));
      const title = `Revision ${rev.revision}${rev.current ? " · current" : ""}`;
      item.appendChild(make("div", "title", title));
      const meta = [];
      if (rev.duration_frames !== undefined) meta.push(`${rev.duration_frames} frames`);
      if (rev.clip_count !== undefined) meta.push(`${rev.clip_count} clips`);
      if (rev.template_id) meta.push(`${rev.template_id} v${rev.template_version || ""}`);
      item.appendChild(make("div", "meta", meta.join(" · ")));
      item.addEventListener("click", () => openRevision(rev.revision));
      els.revisionList.appendChild(item);
    }
    // Compare dropdowns
    const sorted = [...STATE.revisions].sort((a, b) => a.revision - b.revision);
    const options = sorted.length ? sorted : (current ? [{ revision: current }] : []);
    fillRevisionSelect(els.compareFrom, options);
    fillRevisionSelect(els.compareTo, options);
    if (options.length) {
      els.compareFrom.value = String(options[0].revision);
      els.compareTo.value = String(options[options.length - 1].revision);
    }
    els.compareStrip.hidden = !STATE.compare;
  }

  function fillRevisionSelect(select, options) {
    const previous = select.value;
    clear(select);
    for (const rev of options) {
      const opt = make("option", "", `r${rev.revision}`);
      opt.value = String(rev.revision);
      select.appendChild(opt);
    }
    if (options.some((r) => String(r.revision) === previous)) select.value = previous;
  }

  async function openRevision(revision) {
    if (!STATE.projectId) return;
    clearError();
    setLoading(true, `Loading revision ${revision}…`);
    try {
      STATE.viewingRevision = revision;
      const [timeline, comments] = await Promise.all([
        api(`/api/timeline?project_id=${encodeURIComponent(STATE.projectId)}&revision=${revision}`),
        api(`/api/comments?project_id=${encodeURIComponent(STATE.projectId)}&revision=${revision}`),
      ]);
      STATE.timeline = timeline;
      STATE.comments = comments.comments || [];
      STATE.durationFrames = Math.max(1, Number(timeline.duration_frames) || 1);
      STATE.fps = Number(timeline.fps) || STATE.fps;
      STATE.frame = Math.min(STATE.frame, STATE.durationFrames);
      renderTimeline();
      renderComments();
      renderRevisions();
      updateFrameControls();
      await loadMediaForCurrentProject();
      await loadWaveform();
      setStatus(`Viewing revision ${revision}`);
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
  }

  els.compareToggle.addEventListener("change", async () => {
    STATE.compare = els.compareToggle.checked;
    els.compareStrip.hidden = !STATE.compare;
    if (STATE.compare) {
      await loadComparison();
    } else {
      els.revisionDiff.textContent = "";
    }
  });
  els.compareFrom.addEventListener("change", loadComparison);
  els.compareTo.addEventListener("change", loadComparison);

  async function loadComparison() {
    if (!STATE.projectId) return;
    if (!STATE.compare) return;
    const fromRev = Number(els.compareFrom.value);
    const toRev = Number(els.compareTo.value);
    if (!fromRev || !toRev) return;
    try {
      const diffRes = await api(`/api/revisions/diff?project_id=${encodeURIComponent(STATE.projectId)}&from=${fromRev}&to=${toRev}`);
      const diff = diffRes.diff || {};
      const s = diff.summary || {};
      els.revisionDiff.textContent =
        `r${fromRev} → r${toRev}: +${s.clips_added || 0} / −${s.clips_removed || 0} clips, ` +
        `${s.clips_changed || 0} changed, duration Δ ${diff.duration_delta_frames || 0} frames` +
        (diff.template && diff.template.changed ? ` · template ${diff.template.before.id || "—"} → ${diff.template.after.id || "—"}` : "");
      const frame = STATE.frame;
      els.compareBeforeLabel.textContent = `Revision ${fromRev} · frame ${frame}`;
      els.compareAfterLabel.textContent = `Revision ${toRev} · frame ${frame}`;
      els.compareBeforeImg.src = mediaUrl("/api/frame", {
        project_id: STATE.projectId, revision: String(fromRev),
        frame: String(frame), quality: "standard",
      });
      els.compareAfterImg.src = mediaUrl("/api/frame", {
        project_id: STATE.projectId, revision: String(toRev),
        frame: String(frame), quality: "standard",
      });
      els.compareStrip.hidden = false;
      els.playerEmpty.hidden = true;
    } catch (err) {
      showError(err);
    }
  }

  // ---------------- jobs ----------------
  function renderJobs() {
    clear(els.jobsList);
    els.jobsEmpty.hidden = STATE.jobs.length > 0;
    for (const job of STATE.jobs) {
      const item = make("div", "list-item");
      item.setAttribute("role", "listitem");
      const head = make("div", "job-head");
      head.appendChild(make("div", "title", `${job.type || "job"} · ${job.job_id}`));
      const canCancel = job.status === "queued" || job.status === "running" || job.status === "cancelling";
      if (canCancel) {
        const cancelBtn = make("button", "btn small secondary", "Cancel");
        cancelBtn.type = "button";
        cancelBtn.setAttribute("aria-label", `Cancel job ${job.job_id}`);
        cancelBtn.addEventListener("click", async () => {
          try {
            await api(`/api/jobs/${encodeURIComponent(job.job_id)}/cancel?project_id=${encodeURIComponent(STATE.projectId)}`, { method: "POST", body: {} });
            await refreshJobs();
          } catch (err) {
            showError(err);
          }
        });
        head.appendChild(cancelBtn);
      }
      item.appendChild(head);
      const progress = job.progress || {};
      const done = Number(progress.done || 0);
      const total = Math.max(1, Number(progress.total || 1));
      const pct = Math.max(0, Math.min(100, (done / total) * 100));
      const bar = make("div", "progress");
      bar.setAttribute("role", "progressbar");
      bar.setAttribute("aria-valuemin", "0");
      bar.setAttribute("aria-valuemax", "100");
      bar.setAttribute("aria-valuenow", String(Math.round(pct)));
      bar.setAttribute("aria-label", `Job ${job.job_id} progress`);
      const fill = make("div", "progress-bar");
      fill.style.width = `${pct.toFixed(1)}%`;
      bar.appendChild(fill);
      item.appendChild(bar);
      item.appendChild(make("div", "job-status " + (job.status || ""),
        `${job.status || "unknown"} · ${progress.stage || ""} ${done}/${total}` +
        (job.error && job.error.message ? ` · ${job.error.message}` : "")));
      els.jobsList.appendChild(item);
    }
  }

  async function refreshJobs() {
    if (!STATE.projectId) return;
    try {
      const data = await api(`/api/jobs?project_id=${encodeURIComponent(STATE.projectId)}`);
      STATE.jobs = data.jobs || [];
      renderJobs();
      const active = STATE.jobs.some((j) => j.status === "queued" || j.status === "running");
      if (active && !STATE.jobsTimer) {
        STATE.jobsTimer = window.setInterval(refreshJobs, 1500);
      } else if (!active && STATE.jobsTimer) {
        window.clearInterval(STATE.jobsTimer);
        STATE.jobsTimer = null;
        if (STATE.projectId) {
          // A completed preview artifact becomes streamable; refresh media.
          const completedPreview = STATE.jobs.some((j) => j.type === "render.preview" && j.status === "completed");
          if (completedPreview) loadMediaForCurrentProject();
        }
      }
    } catch (_err) {
      // polling errors stay quiet; explicit actions surface errors
    }
  }

  els.renderPreviewBtn.addEventListener("click", async () => {
    if (!STATE.projectId) return;
    clearError();
    try {
      await api("/api/render/preview", {
        method: "POST",
        body: { project_id: STATE.projectId, revision: STATE.project.revision, wait_ms: 0 },
      });
      setStatus("Preview render queued");
      await refreshJobs();
    } catch (err) {
      showError(err);
    }
  });

  // ---------------- comments ----------------
  function renderComments() {
    clear(els.commentList);
    els.commentsEmpty.hidden = STATE.comments.length > 0;
    for (const comment of STATE.comments) {
      const item = make("li", "list-item");
      item.appendChild(make("div", "title", `${comment.reviewer || "Reviewer"} · ${comment.verdict || "comment"}`));
      const frameText = comment.frame !== null && comment.frame !== undefined
        ? `frame ${comment.frame}` + (comment.timestamp_sec !== null && comment.timestamp_sec !== undefined ? ` (${formatTime(comment.timestamp_sec)})` : "")
        : "frame —";
      item.appendChild(make("div", "meta", `r${comment.revision} · ${frameText}`));
      const body = make("p", "", comment.text || "");
      body.style.marginTop = "4px";
      item.appendChild(body);
      if (comment.frame !== null && comment.frame !== undefined) {
        item.classList.add("clickable");
        item.tabIndex = 0;
        const jump = () => {
          if (comment.revision && STATE.project && comment.revision !== (STATE.viewingRevision || STATE.project.revision)) {
            openRevision(comment.revision).then(() => seekToFrame(comment.frame, true));
          } else {
            seekToFrame(comment.frame, true);
          }
          els.commentText.focus();
        };
        item.addEventListener("click", jump);
        item.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); jump(); }
        });
      }
      els.commentList.appendChild(item);
    }
  }

  els.commentForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!STATE.projectId) return;
    const text = els.commentText.value.trim();
    if (!text) {
      showError(new Error("Write a comment before submitting."));
      els.commentText.focus();
      return;
    }
    clearError();
    const revision = STATE.viewingRevision || (STATE.project && STATE.project.revision);
    try {
      await api("/api/comments", {
        method: "POST",
        body: {
          project_id: STATE.projectId,
          revision: revision,
          frame: STATE.frame,
          timestamp_ms: Math.round(frameToSec(STATE.frame) * 1000),
          text: text,
          author: els.commentAuthor.value.trim() || "Studio Reviewer",
          verdict: els.commentVerdict.value,
        },
      });
      els.commentText.value = "";
      const data = await api(`/api/comments?project_id=${encodeURIComponent(STATE.projectId)}&revision=${encodeURIComponent(revision)}`);
      STATE.comments = data.comments || [];
      renderComments();
      setStatus(`Comment saved at frame ${STATE.frame} (revision ${revision})`);
    } catch (err) {
      showError(err);
    }
  });

  // ---------------- approval + export ----------------
  function renderApproval() {
    const approval = STATE.approval;
    els.approvalStatus.classList.remove("approved", "changes_requested");
    if (!approval || !approval.approval) {
      els.approvalStatus.textContent = "Not approved";
    } else {
      const a = approval.approval;
      if (a.decision === "approved") {
        els.approvalStatus.textContent = `Approved by ${a.reviewer || "Reviewer"} · revision ${a.revision}`;
        els.approvalStatus.classList.add("approved");
      } else {
        els.approvalStatus.textContent = `Changes requested by ${a.reviewer || "Reviewer"} · revision ${a.revision}`;
        els.approvalStatus.classList.add("changes_requested");
      }
      if (a.notes) els.approvalStatus.textContent += ` — ${a.notes}`;
    }
    els.exportBtn.disabled = !(approval && approval.approved === true);
  }

  function updateApprovalButtons() {
    const ready = Boolean(STATE.projectId);
    els.approveBtn.disabled = !ready;
    els.changesBtn.disabled = !ready;
    els.exportBtn.disabled = !(ready && STATE.approval && STATE.approval.approved === true);
  }

  async function decideApproval(decision) {
    if (!STATE.projectId) return;
    clearError();
    try {
      const revision = STATE.project.revision;
      await api("/api/approval", {
        method: "POST",
        body: {
          project_id: STATE.projectId,
          revision: revision,
          decision: decision,
          reviewer: els.commentAuthor.value.trim() || "Studio Reviewer",
          notes: "",
        },
      });
      STATE.approval = await api(`/api/approval?project_id=${encodeURIComponent(STATE.projectId)}&revision=${revision}`);
      renderApproval();
      updateApprovalButtons();
      setStatus(decision === "approved" ? `Revision ${revision} approved for export` : `Changes requested for revision ${revision}`);
    } catch (err) {
      showError(err);
    }
  }

  els.approveBtn.addEventListener("click", () => decideApproval("approved"));
  els.changesBtn.addEventListener("click", () => decideApproval("changes_requested"));

  function renderExportProfiles() {
    clear(els.exportProfile);
    for (const profile of STATE.profilesExport) {
      const opt = make("option", "", `${profile.label || profile.id} — ${profile.description || ""}`);
      opt.value = profile.id;
      els.exportProfile.appendChild(opt);
    }
    if (STATE.profilesExport.some((p) => p.id === "standard")) {
      els.exportProfile.value = "standard";
    }
  }

  els.exportBtn.addEventListener("click", async () => {
    if (!STATE.projectId) return;
    clearError();
    els.exportStatus.textContent = "Queuing export…";
    try {
      const res = await api("/api/export", {
        method: "POST",
        body: {
          project_id: STATE.projectId,
          revision: STATE.project.revision,
          profile: els.exportProfile.value,
          subtitles: els.exportSubtitles.checked,
          strict_qa: els.exportStrict.checked,
          wait_ms: 0,
        },
      });
      const job = res.job || {};
      els.exportStatus.textContent = `Export ${job.status || "queued"} (${res.profile || els.exportProfile.value}) · job ${job.job_id || "—"}`;
      await refreshJobs();
    } catch (err) {
      els.exportStatus.textContent = "Export failed";
      showError(err);
    }
  });

  // ---------------- keyboard shortcuts ----------------
  document.addEventListener("keydown", (event) => {
    const target = event.target;
    const tag = target && target.tagName ? target.tagName.toLowerCase() : "";
    if (tag === "input" || tag === "textarea" || tag === "select" || (target && target.isContentEditable)) {
      if (event.key === "Escape" && target === els.commentText) target.blur();
      return;
    }
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    switch (event.key) {
      case " ":
      case "k":
      case "K":
        event.preventDefault();
        togglePlay();
        break;
      case "ArrowLeft":
        event.preventDefault();
        stepFrame(event.shiftKey ? -10 : -1);
        break;
      case "ArrowRight":
        event.preventDefault();
        stepFrame(event.shiftKey ? 10 : 1);
        break;
      case "Home":
        event.preventDefault();
        seekToFrame(0, true);
        break;
      case "End":
        event.preventDefault();
        seekToFrame(STATE.durationFrames, true);
        break;
      case "c":
      case "C":
        event.preventDefault();
        els.commentText.focus();
        break;
      case "r":
      case "R":
        event.preventDefault();
        refreshCurrent();
        break;
      default:
        break;
    }
  });

  // ---------------- boot ----------------
  async function boot() {
    if (!ensureToken()) return;
    clearError();
    setLoading(true, "Connecting to studio…");
    try {
      await loadProjects();
      if (STATE.projectId) {
        await refreshJobs();
      }
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
  }

  window.VidCraftStudio = {
    state: STATE,
    api,
    boot,
    seekToFrame,
    stepFrame,
    loadFrameImage,
    refreshJobs,
  };

  STATE.token = readTokenFromUrl();
  boot();
})();
