const APP_VERSION = 'shots-ui-8-history';

// Report every browser-side step/error to the server log (and the console) so failures are never silent.
function clientLog(level, message, detail) {
    (console[level] || console.log)(`[${APP_VERSION}] ${message}`, detail ?? '');
    try {
        const body = JSON.stringify({ level, message: String(message), version: APP_VERSION, detail: detail ? String(detail) : null });
        navigator.sendBeacon('/api/client-log', new Blob([body], { type: 'application/json' }));
    } catch (_) { /* logging must never break the UI */ }
}

function showUiError(text) {
    const box = document.getElementById('uiError');
    if (!box) return;
    box.textContent = `Something went wrong in the page: ${text}. Try a hard refresh (Cmd+Shift+R). Details were logged.`;
    box.classList.remove('hidden');
}

window.addEventListener('error', (e) => {
    clientLog('error', `JS error: ${e.message}`, `${e.filename}:${e.lineno}:${e.colno}`);
    showUiError(e.message);
});
window.addEventListener('unhandledrejection', (e) => {
    clientLog('error', `Unhandled promise rejection: ${e.reason && e.reason.message || e.reason}`);
    showUiError(String(e.reason && e.reason.message || e.reason));
});

document.addEventListener('DOMContentLoaded', () => {
    const $ = (id) => document.getElementById(id);
    clientLog('info', 'page loaded');

    // Upload
    const dropzone = $('dropzone');
    const videoInput = $('videoInput');
    const browseBtn = $('browseBtn');
    const dropzonePrompt = $('dropzonePrompt');
    const uploadProgress = $('uploadProgress');
    const uploadStatusText = $('uploadStatusText');
    const videoPreviewContainer = $('videoPreviewContainer');
    const videoPlayer = $('videoPlayer');
    const metaFileName = $('metaFileName');
    const metaFileSize = $('metaFileSize');
    const metaDuration = $('metaDuration');
    const removeVideoBtn = $('removeVideoBtn');

    // Settings
    const analyzeBtn = $('analyzeBtn');
    const framesPerShot = $('framesPerShot');
    const forceRerun = $('forceRerun');
    const statusBadge = $('statusBadge');

    // Results
    const emptyState = $('emptyState');
    const resultsContainer = $('resultsContainer');
    const progressBanner = $('progressBanner');
    const progressTitle = $('progressTitle');
    const progressTime = $('progressTime');
    const progressFill = $('progressFill');
    const progressSub = $('progressSub');
    const warningBox = $('warningBox');
    const summaryGrid = $('summaryGrid');
    const timelineSection = $('timelineSection');
    const timeline = $('timeline');
    const shotList = $('shotList');
    const promptBox = $('promptBox');
    const reportModelTag = $('reportModelTag');
    const reportMarkdown = $('reportMarkdown');
    const copyPromptBtn = $('copyPromptBtn');
    const copyReportBtn = $('copyReportBtn');
    const copyShotPromptsBtn = $('copyShotPromptsBtn');

    // Chat
    const chatBox = $('chatBox');
    const chatInput = $('chatInput');
    const sendChatBtn = $('sendChatBtn');
    const chatThread = $('chatThread');
    const chipBtns = document.querySelectorAll('.chip-btn');

    const POLL_MS = 2000;
    let currentUploadedFilename = null;
    let currentReportText = '';
    let currentChatContext = '';
    let currentPromptText = '';
    let currentShotPrompts = [];
    let pollTimer = null;
    let chatHistory = [];
    let currentReel = null;     // shortcode of the Instagram reel on screen, if any
    let reelTimer = null;

    // ---------- helpers ----------
    // All model/OCR text goes through esc() before touching innerHTML.
    const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => (
        { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const has = (v) => v !== undefined && v !== null && String(v).trim() !== '' && v !== '-';
    const fmtTime = (s) => {
        s = Math.max(0, Math.round(s));
        return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
    };
    const renderMarkdown = (text) => (window.marked ? marked.parse(esc(text)) : `<pre>${esc(text)}</pre>`);

    function flashButton(btn, label) {
        const original = btn.textContent;
        btn.textContent = label;
        setTimeout(() => { btn.textContent = original; }, 2000);
    }

    // ---------- 1. upload ----------
    browseBtn.addEventListener('click', () => videoInput.click());
    dropzone.addEventListener('dragover', (e) => { e.preventDefault(); dropzone.classList.add('dragover'); });
    dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));
    dropzone.addEventListener('drop', (e) => {
        e.preventDefault();
        dropzone.classList.remove('dragover');
        if (e.dataTransfer.files && e.dataTransfer.files.length > 0) handleSelectedFile(e.dataTransfer.files[0]);
    });
    videoInput.addEventListener('change', (e) => {
        if (e.target.files && e.target.files.length > 0) handleSelectedFile(e.target.files[0]);
    });

    async function handleSelectedFile(file) {
        if (!file.type.startsWith('video/')) {
            alert('Please select a valid MP4 or video file.');
            return;
        }
        leaveReel();
        dropzonePrompt.classList.add('hidden');
        uploadProgress.classList.remove('hidden');
        uploadStatusText.textContent = `Uploading ${file.name}...`;
        clientLog('info', 'upload started', `${file.name} ${file.size} bytes`);

        const formData = new FormData();
        formData.append('file', file);

        try {
            const res = await fetch('/api/upload-video', { method: 'POST', body: formData });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Upload failed');

            currentUploadedFilename = data.filename;
            clientLog('info', 'upload ok', data.filename);
            selectKey(`upload:${data.filename}`);
            metaFileName.textContent = data.original_name;
            metaFileSize.textContent = `${data.file_size_mb} MB`;
            metaDuration.textContent = `${data.duration_seconds} sec`;
            videoPlayer.src = data.video_url;

            dropzone.classList.add('hidden');
            videoPreviewContainer.classList.remove('hidden');
            analyzeBtn.disabled = false;
            statusBadge.textContent = 'Video Uploaded';
            statusBadge.style.color = '#34d399';
        } catch (err) {
            clientLog('error', 'upload failed', err.message);
            alert(`Upload Error: ${err.message}`);
            dropzonePrompt.classList.remove('hidden');
            uploadProgress.classList.add('hidden');
        }
    }

    removeVideoBtn.addEventListener('click', () => {
        leaveReel();
        stopPolling();
        currentUploadedFilename = null;
        videoPlayer.pause();
        videoPlayer.src = '';
        videoInput.value = '';

        videoPreviewContainer.classList.add('hidden');
        dropzone.classList.remove('hidden');
        dropzonePrompt.classList.remove('hidden');
        uploadProgress.classList.add('hidden');

        analyzeBtn.disabled = true;
        statusBadge.textContent = 'Ready';
        statusBadge.style.color = '';
        resultsContainer.classList.add('hidden');
        emptyState.classList.remove('hidden');
    });

    // ---------- 2. start + poll the shot analysis job ----------
    analyzeBtn.addEventListener('click', async () => {
        clientLog('info', 'analyze clicked', currentUploadedFilename);
        if (!currentUploadedFilename) return;
        // Re-running a reel is an ordinary job; an upload stays selected so its history row updates.
        if ((currentReel || '').startsWith('reel:')) leaveReel();
        else selectKey(`upload:${currentUploadedFilename}`);

        analyzeBtn.disabled = true;
        resetResults();
        emptyState.classList.add('hidden');
        resultsContainer.classList.remove('hidden');
        showProgress({ message: 'Starting…', current: 0, total: 0, elapsed_s: 0 });
        setStatus('Analyzing shots…', '#fbbf24');

        const form = new FormData();
        form.append('filename', currentUploadedFilename);
        form.append('frames_per_shot', framesPerShot.value);
        form.append('force', forceRerun.checked ? 'true' : 'false');

        try {
            const res = await fetch('/api/analyze-shots', { method: 'POST', body: form });
            const job = await res.json();
            if (!res.ok) throw new Error(job.detail || 'Could not start analysis');
            clientLog('info', 'job started', `${job.job_id} status=${job.status} cached=${job.cached}`);
            handleJob(job);
        } catch (err) {
            failAnalysis(err.message);
        }
    });

    function setStatus(text, color) {
        statusBadge.textContent = text;
        statusBadge.style.color = color || '';
    }

    function stopPolling() {
        if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    }

    function handleJob(job) {
        if (job.status === 'error') return failAnalysis(job.error || 'Analysis failed');

        renderShots(job.shots, job.status === 'done' ? job.result : null);
        if (job.status === 'done') {
            stopPolling();
            progressBanner.classList.add('hidden');
            showResult(job);
            analyzeBtn.disabled = false;
            return;
        }
        showProgress(job);
        pollTimer = setTimeout(() => pollJob(job.job_id), POLL_MS);
    }

    async function pollJob(jobId) {
        const reelAtStart = currentReel;
        try {
            const res = await fetch(`/api/analyze-shots/${jobId}`);
            const job = await res.json();
            if (!res.ok) throw new Error(job.detail || 'Lost the analysis job');
            if (reelAtStart !== currentReel) return; // user switched reels meanwhile
            handleJob(job);
        } catch (err) {
            if (reelAtStart !== currentReel) return;
            if (currentReel) {
                // The pipeline restarts a lost job by itself; ask it again shortly.
                showProgress({ message: 'Reconnecting to the analysis…', current: 0, total: 0, elapsed_s: 0 });
                scheduleReelRefresh(4000);
                return;
            }
            failAnalysis(err.message);
        }
    }

    function failAnalysis(message) {
        clientLog('error', 'analysis failed', message);
        stopPolling();
        progressBanner.classList.add('hidden');
        analyzeBtn.disabled = false;
        setStatus('Error', '#f87171');
        warningBox.classList.remove('hidden', 'ok');
        warningBox.textContent = `Analysis failed: ${message}`;
        resultsContainer.classList.remove('hidden');
        emptyState.classList.add('hidden');
    }

    function showProgress(job) {
        progressBanner.classList.remove('hidden');
        const total = job.total || 0;
        const done = job.current || 0;
        const pct = total ? Math.round((done / total) * 100) : 4;
        progressFill.style.width = `${Math.max(pct, 4)}%`;
        progressTitle.textContent = total && job.stage === 'shots'
            ? `Shot ${Math.min(done + 1, total)} of ${total}` : job.message;
        const eta = job.eta_s ? ` · about ${fmtTime(job.eta_s)} left` : '';
        progressTime.textContent = `${fmtTime(job.elapsed_s || 0)} elapsed${eta}`;
        progressSub.textContent = job.message || '';
    }

    // ---------- 3. rendering ----------
    function resetResults() {
        progressBanner.classList.add('hidden');
        [warningBox, summaryGrid, timelineSection, promptBox, chatBox].forEach((el) => el.classList.add('hidden'));
        warningBox.textContent = '';
        shotList.innerHTML = '';
        timeline.innerHTML = '';
        summaryGrid.innerHTML = '';
        reportMarkdown.innerHTML = '';
        chatThread.innerHTML = '';
        chatHistory = [];
        currentReportText = '';
        currentChatContext = '';
        currentPromptText = '';
        currentShotPrompts = [];
    }

    // While running, only append newly finished shots (no flicker). The final render replaces them all,
    // because logo text is consolidated across shots only once the run is complete.
    function renderShots(shots, finalResult) {
        shots = shots || [];
        if (finalResult) {
            shotList.innerHTML = '';
            shots.forEach((rep) => shotList.appendChild(buildShotCard(rep)));
            renderTimeline(shots, finalResult.video.duration_s);
            return;
        }
        for (let i = shotList.children.length; i < shots.length; i++) {
            shotList.appendChild(buildShotCard(shots[i]));
        }
    }

    function showResult(job) {
        const r = job.result;
        clientLog('info', 'result shown', `${r.shots.length} shots, warnings=${(r.warnings || []).length}`);
        const hasWarnings = r.warnings && r.warnings.length > 0;
        if (hasWarnings) setStatus('Complete with warnings', '#fbbf24');
        else setStatus(job.cached ? 'Loaded from cache' : 'Analysis Complete', '#34d399');

        // Overview
        const a = r.audio || {};
        const items = [
            ['Shots', r.shots.length],
            ['Duration', `${r.video.duration_s}s`],
            ['Format', `${r.video.aspect_ratio || ''} · ${r.video.width}×${r.video.height}`],
            ['Frame rate', `${r.video.fps} fps`],
            ['Avg shot', `${(r.video.duration_s / r.shots.length).toFixed(1)}s`],
            ['Audio', a.available ? `${a.energy || ''}${a.tempo_bpm ? ` · ${Math.round(a.tempo_bpm)} BPM` : ''}` : 'none'],
        ];
        summaryGrid.innerHTML = items.map(([k, v]) =>
            `<div class="summary-item"><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`).join('');
        if (r.persistent_text && r.persistent_text.length) {
            summaryGrid.insertAdjacentHTML('beforeend',
                `<div class="summary-item wide"><span>Logos / watermarks throughout</span><strong>${esc(r.persistent_text.join(' · '))}</strong></div>`);
        }
        summaryGrid.classList.remove('hidden');

        // Warnings (quota, truncation ...)
        if (r.warnings && r.warnings.length) {
            warningBox.classList.remove('hidden', 'ok');
            warningBox.innerHTML = r.warnings.map((w) => `⚠️ ${esc(w)}`).join('<br>');
        }
        if (job.cached) {
            warningBox.classList.remove('hidden');
            warningBox.classList.add('ok');
            warningBox.innerHTML = `⚡ This exact video was analyzed before, so the saved result was loaded instantly. Tick “Re-analyze” to run it again.`;
        }

        // Prompt
        currentReportText = r.report_markdown || r.recreation_prompt || '';
        currentChatContext = r.chat_context || currentReportText;
        currentPromptText = extractMasterPrompt(r.recreation_prompt || '');
        currentShotPrompts = r.shots
            .filter((x) => x.description && (x.description.structured_prompt || x.description.video_prompt))
            .map((x) => x.description.structured_prompt || { shot: x.shot.index, ...x.description.video_prompt });
        copyShotPromptsBtn.classList.toggle('hidden', currentShotPrompts.length === 0);
        reportModelTag.textContent = `Model: ${r.model} · Shots: ${r.detector}`;
        if (r.recreation_prompt) {
            reportMarkdown.innerHTML = renderMarkdown(r.recreation_prompt);
            promptBox.classList.remove('hidden');
        }

        // Chat
        chatBox.classList.remove('hidden');
        appendChatMessage('ai', `I have all <strong>${r.shots.length} shots</strong> in memory. Ask about any shot, e.g. <em>"Write a prompt for shot 3 only"</em>.`);
    }

    // The model's report ends with "5. FINAL RECREATION PROMPT"; copy just that part when asked.
    function extractMasterPrompt(text) {
        const m = text.match(/5\.\s*FINAL RECREATION PROMPT[^\n]*\n([\s\S]*)$/i);
        return (m ? m[1] : text).trim();
    }

    function renderTimeline(shots, duration) {
        if (!shots.length || !duration) return;
        timeline.innerHTML = '';
        shots.forEach((rep) => {
            const s = rep.shot;
            const len = Math.max(s.end_s - s.start_s, 0.05);
            const seg = document.createElement('button');
            seg.className = 'timeline-seg';
            seg.style.flex = String(len);
            const color = (rep.measurements.visual.palette || [])[0] || '#334155';
            seg.style.background = color;
            seg.title = `Shot ${s.index} · ${s.start_s}s–${s.end_s}s (${len.toFixed(1)}s)`;
            seg.innerHTML = `<span>${s.index}</span>`;
            seg.addEventListener('click', () => {
                const card = document.getElementById(`shot-${s.index}`);
                if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
            });
            timeline.appendChild(seg);
        });
        timelineSection.classList.remove('hidden');
    }

    function field(label, value) {
        return has(value) ? `<div class="kv"><span>${esc(label)}</span><p>${esc(value)}</p></div>` : '';
    }

    function buildShotCard(rep) {
        const s = rep.shot;
        const m = rep.measurements;
        const d = rep.description || {};
        const j = d.product || d.jewellery || {};
        const dur = (s.end_s - s.start_s).toFixed(2);
        const card = document.createElement('article');
        card.className = 'shot-card';
        card.id = `shot-${s.index}`;

        const frames = (rep.keyframe_urls || []).map((u, i) =>
            `<a href="${esc(u)}" target="_blank" rel="noopener"><img src="${esc(u)}" alt="Shot ${s.index} frame ${i + 1}" loading="lazy"></a>`).join('');

        const swatches = (m.visual.palette || []).slice(0, 5).map((c) =>
            `<i class="swatch" style="background:${esc(c)}" title="${esc(c)}"></i>`).join('');

        const chips = [
            `<span class="chip">🎥 ${esc(m.motion.label)}</span>`,
            `<span class="chip">🌡️ ${esc(m.visual.warmth)}</span>`,
            m.visual.glint_events ? `<span class="chip">✨ ${m.visual.glint_events} glint${m.visual.glint_events > 1 ? 's' : ''}</span>` : '',
            (m.on_screen_text || []).length ? `<span class="chip">🔤 ${esc(m.on_screen_text.join(' · '))}</span>` : '',
            `<span class="chip palette">${swatches}</span>`,
        ].join('');

        const productTitle = d.product ? '🏷️ Product / subject' : '💍 Jewellery';
        const productHtml = Object.keys(j).length ? `
            <div class="jewel">
                <h5>${productTitle}</h5>
                <div class="kv-grid">
                    ${Object.entries(j).map(([k, v]) => field(k.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()), v)).join('')}
                </div>
            </div>` : '';

        const body = rep.error && !Object.keys(d).length
            ? `<p class="shot-error">⚠️ ${esc(rep.error)}</p>`
            : `<p class="shot-summary">${esc(d.summary)}</p>
               <div class="kv-grid">
                   ${field('Camera angle', d.camera_angle)}${field('Distance', d.camera_distance)}
                   ${field('Movement', d.camera_movement)}${field('Lens', d.lens_feel)}
                   ${field('Lighting', d.lighting_setup)}${field('Background', d.background)}
                   ${field('Focus', d.focus)}${field('Subject action', d.subject_action)}
                   ${field('Effects', d.post_effects)}
               </div>
               ${productHtml}`;

        const sp = d.structured_prompt || d.video_prompt;
        const models = d.model_prompts || {};
        const promptBlock = sp ? `
            <details class="vp">
                <summary>🧾 Video prompt <button class="btn btn-secondary btn-sm vp-copy" type="button">📋 Copy</button></summary>
                <div class="vp-tabs">
                    <button type="button" class="vp-tab active" data-tab="json">JSON</button>
                    ${['seedance', 'veo', 'kling', 'runway'].filter((m) => models[m]).map((m) =>
                        `<button type="button" class="vp-tab" data-tab="${m}">${m[0].toUpperCase() + m.slice(1)}</button>`).join('')}
                </div>
                <pre class="vp-body"></pre>
                ${d.structured_prompt ? '<p class="vp-note">provenance in the JSON: <b>measured</b> = computed from the video, <b>ai_estimate</b> = vision model, <b>default</b> = rule.</p>' : ''}
            </details>` : '';

        card.innerHTML = `
            <header class="shot-head">
                <div class="shot-title">
                    <span class="shot-num">Shot ${s.index}</span>
                    <span class="shot-time">${s.start_s}s – ${s.end_s}s</span>
                    <span class="shot-dur">${dur}s</span>
                    <span class="shot-trans">${esc(s.transition_in)}</span>
                </div>
                <button class="btn btn-secondary btn-sm jump-btn" data-t="${s.start_s}">▶ Play shot</button>
            </header>
            <div class="shot-frames">${frames}</div>
            <div class="chip-row">${chips}</div>
            ${body}
            ${promptBlock}`;

        if (sp) wirePromptViewer(card, sp, models);
        card.querySelector('.jump-btn').addEventListener('click', () => playShot(s.start_s, s.end_s));
        return card;
    }

    // Tabs switch between the structured JSON and each model's phrasing; Copy copies what is shown.
    function wirePromptViewer(card, sp, models) {
        const body = card.querySelector('.vp-body');
        const copyBtn = card.querySelector('.vp-copy');
        const show = (tab) => {
            body.textContent = tab === 'json' ? JSON.stringify(sp, null, 2) : models[tab];
            card.querySelectorAll('.vp-tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
        };
        show('json');
        card.querySelectorAll('.vp-tab').forEach((b) => b.addEventListener('click', () => show(b.dataset.tab)));
        copyBtn.addEventListener('click', (ev) => {
            ev.preventDefault();
            navigator.clipboard.writeText(body.textContent);
            flashButton(copyBtn, '✓ Copied!');
        });
    }

    // Play just this shot in the preview player.
    function playShot(start, end) {
        videoPlayer.currentTime = start;
        videoPlayer.play();
        const stopAt = () => {
            if (videoPlayer.currentTime >= end - 0.03) {
                videoPlayer.pause();
                videoPlayer.removeEventListener('timeupdate', stopAt);
            }
        };
        videoPlayer.addEventListener('timeupdate', stopAt);
        // The player is pinned beside the results on wide screens; only scroll when it is off-screen.
        const box = videoPreviewContainer.getBoundingClientRect();
        if (box.top < 0 || box.bottom > window.innerHeight) {
            videoPreviewContainer.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
    }

    copyShotPromptsBtn.addEventListener('click', () => {
        if (!currentShotPrompts.length) return;
        navigator.clipboard.writeText(JSON.stringify(currentShotPrompts, null, 2));
        flashButton(copyShotPromptsBtn, '✓ Copied!');
    });
    copyPromptBtn.addEventListener('click', () => {
        if (!currentPromptText) return;
        navigator.clipboard.writeText(currentPromptText);
        flashButton(copyPromptBtn, '✓ Copied!');
    });
    copyReportBtn.addEventListener('click', () => {
        if (!currentReportText) return;
        navigator.clipboard.writeText(currentReportText);
        flashButton(copyReportBtn, '✓ Copied!');
    });

    // ---------- 0. video history: Instagram DM reels + uploads ----------
    // Every video this UI has seen, newest first. Reels sent by DM are downloaded by the webhook
    // pipeline and analyzed automatically; uploads are recorded when they are uploaded here.
    // Opening an item shows its saved analysis, or follows its job live while it runs.
    // Items are keyed "reel:<shortcode>" or "upload:<filename>".
    const igList = $('igList');
    const igLive = $('igLive');
    const IG_LIST_MS = 4000;
    let knownReels = null;      // reel keys seen so far; null until the first load
    let reelRows = '';          // last rendered list, as JSON

    const keyOf = (it) => `${it.kind}:${it.id}`;
    const splitKey = (key) => {
        const i = key.indexOf(':');
        return { kind: key.slice(0, i), id: key.slice(i + 1) };
    };
    const reelTime = (ts) => {
        if (!ts) return '';
        const d = new Date(String(ts).replace(' ', 'T') + 'Z');
        return isNaN(d) ? ts : d.toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
    };
    const reelProgressText = (r) => {
        if (r.status === 'queued') return 'Queued: waiting for the previous reel to finish';
        if (r.status === 'processing' && !r.message) return r.kind === 'upload' ? 'Analyzing…' : 'Downloading the reel from Instagram…';
        return r.message || '';
    };

    function leaveReel() {
        currentReel = null;
        if (reelTimer) { clearTimeout(reelTimer); reelTimer = null; }
        highlightReel();
    }

    function selectKey(key) {      // highlight without opening (after an upload / a manual analyze)
        if (reelTimer) { clearTimeout(reelTimer); reelTimer = null; }
        currentReel = key;
        highlightReel();
    }

    function scheduleReelRefresh(ms) {
        if (reelTimer) clearTimeout(reelTimer);
        const key = currentReel;
        reelTimer = setTimeout(() => { if (currentReel === key) openReel(key, true); }, ms);
    }

    function highlightReel() {
        igList.querySelectorAll('.ig-item').forEach((el) => el.classList.toggle('active', el.dataset.key === currentReel));
    }

    function renderReelList(rows) {
        const sig = JSON.stringify(rows);
        if (sig === reelRows) return; // unchanged: keep the DOM so clicks never land on a replaced row
        reelRows = sig;
        if (!rows.length) {
            igList.innerHTML = '<p class="ig-empty">No videos yet. Send a reel to the Instagram account by DM, or upload a video below.</p>';
            return;
        }
        igList.innerHTML = rows.map((r) => {
            const when = reelTime(r.created_at);
            let sub;
            if (r.status === 'done') sub = [r.shots ? `${r.shots} shots` : '', r.duration ? `${r.duration}s` : '', when].filter(Boolean).join(' · ');
            else if (r.status === 'failed') sub = r.message || 'Failed';
            else if (r.status === 'new') sub = ['Not analyzed yet', r.duration ? `${r.duration}s` : '', when].filter(Boolean).join(' · ');
            else sub = reelProgressText(r);
            const label = r.status === 'new' ? 'saved' : r.status;
            const thumb = r.thumb
                ? `<img class="ig-thumb" src="${esc(r.thumb)}" alt="" loading="lazy">`
                : `<span class="ig-thumb">${r.kind === 'reel' ? '🎞️' : '🎬'}</span>`;
            const src = r.kind === 'reel'
                ? '<span class="ig-src reel" title="Sent by Instagram DM">Instagram</span>'
                : '<span class="ig-src upload" title="Uploaded here">Upload</span>';
            return `<button type="button" class="ig-item" data-key="${esc(keyOf(r))}">
                ${thumb}
                <span class="ig-body">
                    <span class="ig-title"><span class="ig-name" title="${esc(r.title)}">${esc(r.title)}</span> <span class="ig-status ${esc(r.status)}">${esc(label)}</span></span>
                    <span class="ig-sub" title="${esc(sub)}">${src} ${esc(sub)}</span>
                </span>
            </button>`;
        }).join('');
        igList.querySelectorAll('.ig-item').forEach((el) => el.addEventListener('click', () => openReel(el.dataset.key)));
        highlightReel();
    }

    async function refreshReelList() {
        try {
            const res = await fetch('/api/videos');
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Could not load videos');
            const rows = data.items;
            igLive.classList.toggle('off', !data.pipeline_online);
            igLive.textContent = data.pipeline_online ? '● live' : '● Instagram offline';
            igLive.title = data.pipeline_online ? 'Checks for new reels every few seconds' : 'The Instagram pipeline (port 8010) is not running';
            renderReelList(rows);

            const reelKeys = rows.filter((r) => r.kind === 'reel').map(keyOf);
            if (knownReels === null) {
                knownReels = new Set(reelKeys);
                // First visit: open the newest video so its analysis is on screen straight away.
                if (rows.length && !currentUploadedFilename && !currentReel) openReel(keyOf(rows[0]));
            } else {
                const fresh = reelKeys.filter((k) => !knownReels.has(k));
                fresh.forEach((k) => knownReels.add(k));
                // A new reel arrived: follow it, unless the user is busy with an upload of their own.
                const busyWithUpload = pollTimer && !(currentReel || '').startsWith('reel:');
                if (fresh.length && !busyWithUpload) {
                    clientLog('info', 'new instagram reel', fresh[0]);
                    openReel(fresh[0]);
                }
            }
        } catch (err) {
            igLive.classList.add('off');
            igLive.textContent = '● offline';
            if (knownReels === null) igList.innerHTML = `<p class="ig-empty">${esc(err.message)}</p>`;
        } finally {
            setTimeout(refreshReelList, IG_LIST_MS);
        }
    }

    function showReelVideo(data) {
        const src = data.video_file ? `/uploads/${encodeURIComponent(data.video_file)}` : '';
        if (videoPlayer.getAttribute('src') !== src) {
            if (src) videoPlayer.src = src; else videoPlayer.removeAttribute('src');
            videoPlayer.load();
        }
        currentUploadedFilename = data.video_file || null;
        metaFileName.textContent = data.kind === 'upload' ? data.title : `Instagram reel ${data.shortcode}`;
        metaFileSize.textContent = reelTime(data.created_at) || '-';
        const dur = data.result && data.result.video ? data.result.video.duration_s : null;
        metaDuration.textContent = dur ? `${dur} sec` : (data.video_file ? '…' : 'downloading…');
        dropzone.classList.add('hidden');
        videoPreviewContainer.classList.remove('hidden');
        analyzeBtn.disabled = !data.video_file;
    }

    function showReelNotice(html, withRetry) {
        progressBanner.classList.add('hidden');
        warningBox.classList.remove('hidden', 'ok');
        warningBox.innerHTML = html + (withRetry ? '<br><button type="button" class="btn btn-secondary btn-sm" id="reelRetryBtn">↻ Retry this reel</button>' : '');
        const btn = document.getElementById('reelRetryBtn');
        if (btn) btn.addEventListener('click', () => retryReel(currentReel));
    }

    async function retryReel(key) {
        if (!key || !key.startsWith('reel:')) return;
        const sc = splitKey(key).id;
        try {
            const res = await fetch(`/api/instagram/reels/${encodeURIComponent(sc)}/retry`, { method: 'POST' });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Retry failed');
            clientLog('info', 'reel retry', sc);
            openReel(key);
        } catch (err) {
            showReelNotice(`Retry failed: ${esc(err.message)}`, true);
        }
    }

    // refresh=true: same item, still waiting (no job yet); update the progress text only.
    async function openReel(key, refresh = false) {
        if (!key) return;
        if (!refresh) {
            stopPolling();
            if (reelTimer) { clearTimeout(reelTimer); reelTimer = null; }
        }
        currentReel = key;
        highlightReel();
        const { kind, id } = splitKey(key);
        const url = kind === 'reel'
            ? `/api/instagram/reels/${encodeURIComponent(id)}`
            : `/api/videos/upload/${encodeURIComponent(id)}`;
        let data;
        try {
            const res = await fetch(url);
            data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Could not load the video');
        } catch (err) {
            if (currentReel !== key) return;
            emptyState.classList.add('hidden');
            resultsContainer.classList.remove('hidden');
            showReelNotice(`Could not load ${esc(id)}: ${esc(err.message)}`, false);
            scheduleReelRefresh(5000);
            return;
        }
        if (currentReel !== key) return;
        data.kind = kind;

        showReelVideo(data);
        emptyState.classList.add('hidden');
        resultsContainer.classList.remove('hidden');

        if (data.status === 'done' && data.result) {
            resetResults();
            handleJob({ status: 'done', job_id: data.job_id, shots: data.result.shots, result: data.result, cached: false });
            if (!(data.result.warnings || []).length) setStatus(kind === 'reel' ? 'Instagram reel · Analysis Complete' : 'Analysis Complete', '#34d399');
            if (kind === 'upload' && data.message) {   // an earlier result is shown, but the latest re-run did not finish
                warningBox.classList.remove('hidden', 'ok');
                warningBox.insertAdjacentHTML('beforeend', `${warningBox.innerHTML ? '<br>' : ''}⚠️ ${esc(data.message)}`);
            }
            return;
        }
        if (data.status === 'done' && data.legacy) {
            resetResults();
            setStatus('Older analysis', '#fbbf24');
            showReelNotice('This reel was analyzed before the shot-by-shot breakdown existed. Retry it to get the full shot analysis.', true);
            return;
        }
        if (data.status === 'new') {
            resetResults();
            setStatus('Not analyzed yet', '');
            progressBanner.classList.add('hidden');
            warningBox.classList.remove('hidden');
            warningBox.classList.add('ok');
            warningBox.innerHTML = data.message
                ? `⚠️ ${esc(data.message)}`
                : 'This video is saved but has not been analyzed yet. Press <strong>🎬 Analyze Shots</strong> on the left to break it down.';
            return;
        }
        if (data.status === 'failed') {
            resetResults();
            setStatus('Error', '#f87171');
            showReelNotice(`⚠️ This ${kind === 'reel' ? 'reel' : 'video'} failed: ${esc(data.message || 'unknown error')}`, kind === 'reel');
            return;
        }
        // queued / processing
        setStatus(kind === 'reel' ? 'Analyzing Instagram reel…' : 'Analyzing shots…', '#fbbf24');
        if (data.status === 'processing' && data.job_id) {
            if (!refresh) resetResults();
            showProgress({ message: reelProgressText(data), current: 0, total: 0, elapsed_s: 0 });
            pollJob(data.job_id);
            return;
        }
        if (!refresh) resetResults();
        showProgress({ message: reelProgressText(data), current: 0, total: 0, elapsed_s: 0 });
        scheduleReelRefresh(3000);
    }

    refreshReelList();

    // ---------- 4. chat follow-up ----------
    async function sendFollowupQuestion(questionText) {
        if (!questionText || !currentUploadedFilename || !currentChatContext) return;

        appendChatMessage('user', esc(questionText));
        chatInput.value = '';
        sendChatBtn.disabled = true;
        const loadingMsgId = appendChatMessage('ai', '<em>Thinking with the shot report in memory… ⚡</em>');

        try {
            const res = await fetch('/api/chat-followup', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    filename: currentUploadedFilename,
                    question: questionText,
                    initial_analysis: currentChatContext,
                    history: chatHistory,
                }),
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Follow-up query failed');

            updateChatMessage(loadingMsgId, data.reply);
            chatHistory.push({ role: 'user', content: questionText });
            chatHistory.push({ role: 'assistant', content: data.reply });
        } catch (err) {
            updateChatMessage(loadingMsgId, `<span style="color: #f87171">❌ Error: ${esc(err.message)}</span>`, true);
        } finally {
            sendChatBtn.disabled = false;
        }
    }

    sendChatBtn.addEventListener('click', () => sendFollowupQuestion(chatInput.value.trim()));
    chatInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') sendFollowupQuestion(chatInput.value.trim());
    });
    chipBtns.forEach((btn) => btn.addEventListener('click', () => {
        const q = btn.getAttribute('data-question');
        if (q) sendFollowupQuestion(q);
    }));

    // `html` params are trusted markup built in this file; model replies are escaped via renderMarkdown.
    function appendChatMessage(sender, html) {
        const msgDiv = document.createElement('div');
        const id = `msg-${Date.now()}-${Math.floor(Math.random() * 1000)}`;
        msgDiv.id = id;
        msgDiv.className = `chat-msg ${sender}-msg`;
        msgDiv.innerHTML = `
            <div class="msg-avatar">${sender === 'user' ? '👤' : '⚡'}</div>
            <div class="msg-bubble">${html}</div>`;
        chatThread.appendChild(msgDiv);
        chatThread.scrollTop = chatThread.scrollHeight;
        return id;
    }

    function updateChatMessage(msgId, text, isHtml = false) {
        const bubble = document.querySelector(`#${msgId} .msg-bubble`);
        if (bubble) bubble.innerHTML = isHtml ? text : renderMarkdown(text);
        chatThread.scrollTop = chatThread.scrollHeight;
    }
});
