const APP_VERSION = 'shots-ui-14-download';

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
    const headerUploadBtn = $('headerUploadBtn');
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
    // Progress text from the server, without engine names (e.g. "with TransNetV2").
    const plainMsg = (m) => String(m || '')
        .replace(/Detecting shot boundaries with [^…]*…?/i, 'Finding the cuts…')
        .replace(/\b(TransNetV2|Groq|Qwen|Whisper|EasyOCR|librosa)\b\s*/gi, '')
        .trim();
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
    const uploading = () => !uploadProgress.classList.contains('hidden');
    const openPicker = () => { if (!uploading()) videoInput.click(); };

    // The whole dropzone opens the file picker, not just the Browse button.
    browseBtn.addEventListener('click', (e) => { e.stopPropagation(); openPicker(); });
    headerUploadBtn.addEventListener('click', openPicker);
    dropzone.addEventListener('click', (e) => {
        if (e.target.closest('button') || e.target.closest('input')) return;
        openPicker();
    });
    dropzone.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openPicker(); }
    });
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

    // Accept a dropped video anywhere on the page. Without preventDefault the browser
    // navigates to the local file instead of analysing it (the old, confusing behaviour).
    const hasFiles = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files');
    ['dragenter', 'dragover'].forEach((ev) => document.addEventListener(ev, (e) => {
        if (hasFiles(e)) e.preventDefault();
    }));
    document.addEventListener('drop', (e) => {
        if (!hasFiles(e) || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
        if (e.defaultPrevented) return;  // already handled by the dropzone below
        e.preventDefault();
        handleSelectedFile(e.dataTransfer.files[0]);
    });

    async function handleSelectedFile(file) {
        const isVideo = (file.type && file.type.startsWith('video/')) || /\.(mp4|mov|avi|webm|mkv)$/i.test(file.name);
        if (!isVideo) {
            alert('Please select a valid MP4 or video file.');
            return;
        }
        videoInput.value = '';  // allow choosing the same file again
        leaveReel();
        dropzone.classList.remove('hidden');  // show progress even when a preview was open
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
            setFullVideo(data.video_url);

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

    // ---------- layout helpers: hero, tabs, stepper ----------
    const resultTabs = $('resultTabs');
    const shotCount = $('shotCount');
    const storyBox = $('storyBox');
    const storyList = $('storyList');
    const timelineScale = $('timelineScale');
    const promptEmpty = $('promptEmpty');
    const chatEmpty = $('chatEmpty');
    const heroSrc = $('heroSrc');
    const heroTitle = $('heroTitle');
    const heroLine = $('heroLine');
    const heroState = $('heroState');
    const stepper = $('stepper');
    const STEPS = ['audio', 'detect', 'shots', 'synthesis'];

    function setHero(src, title, line) {
        heroSrc.textContent = src;
        heroSrc.className = `hero-src ${src === 'Instagram reel' ? 'reel' : 'upload'}`;
        heroTitle.textContent = title || '-';
        heroLine.textContent = line || '';
    }
    function setHeroState(text, kind) {
        heroState.textContent = text || '';
        heroState.className = `hero-state ${kind || ''}`;
    }
    // Uploads made from the dropzone (not opened from the list) get a hero too.
    function heroForCurrentFile() {
        if (!(currentReel || '').startsWith('reel:') && currentUploadedFilename) setHero('Upload', metaFileName.textContent, '');
    }

    function showTab(name) {
        resultTabs.querySelectorAll('.result-tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
        resultsContainer.querySelectorAll('.tab-panel').forEach((p) => p.classList.toggle('hidden', p.dataset.panel !== name));
    }
    resultTabs.querySelectorAll('.result-tab').forEach((b) => b.addEventListener('click', () => showTab(b.dataset.tab)));

    function openShot(index) {
        showTab('shots');
        const card = document.getElementById(`shot-${index}`);
        if (!card) return;
        card.open = true;
        card.scrollIntoView({ behavior: 'smooth', block: 'start' });
        card.classList.add('flash');
        setTimeout(() => card.classList.remove('flash'), 1200);
    }

    $('expandAllBtn').addEventListener('click', () => shotList.querySelectorAll('.shot-card').forEach((c) => { c.open = true; }));
    $('collapseAllBtn').addEventListener('click', () => shotList.querySelectorAll('.shot-card').forEach((c) => { c.open = false; }));

    function setStep(stage) {
        const at = STEPS.indexOf(stage);
        stepper.querySelectorAll('li').forEach((li) => {
            const i = STEPS.indexOf(li.dataset.step);
            li.classList.toggle('done', at > i || stage === 'done');
            li.classList.toggle('now', at === i);
        });
    }

    // Turn raw pipeline warnings into one plain sentence each.
    function friendlyWarnings(list) {
        const out = [];
        const quota = list.some((w) => /quota|rate limit|429/i.test(w));
        if (quota) out.push('Some AI descriptions are missing because the daily AI limit was reached. Cuts, motion, colours and on-screen text are still measured. Press <strong>Resume</strong> below once the limit resets to fill in just the missing shots.');
        list.filter((w) => !/quota|rate limit|429|final prompt not generated/i.test(w)).forEach((w) => out.push(esc(w)));
        return out;
    }

    function failAnalysis(message) {
        clientLog('error', 'analysis failed', message);
        stopPolling();
        progressBanner.classList.add('hidden');
        analyzeBtn.disabled = false;
        setStatus('Error', '#f87171');
        setHeroState('Failed', 'bad');
        warningBox.classList.remove('hidden', 'ok');
        warningBox.textContent = `The analysis stopped: ${message}`;
        resultsContainer.classList.remove('hidden');
        emptyState.classList.add('hidden');
    }

    function showProgress(job) {
        heroForCurrentFile();
        progressBanner.classList.remove('hidden');
        resultTabs.classList.remove('hidden');
        setHeroState('Analyzing…', 'busy');
        const total = job.total || 0;
        const done = job.current || 0;
        progressBanner.classList.toggle('paused', !!job.paused);
        if (job.paused) {
            setHeroState('Paused', 'warn');
            setStep(job.stage);
            progressTitle.textContent = total && job.stage === 'shots' ? `Paused after shot ${done} of ${total}` : `Paused (${plainMsg(job.message) || job.stage})`;
            progressTime.textContent = `${fmtTime(job.elapsed_s || 0)} elapsed`;
            progressSub.textContent = 'Progress is kept. Press ▶ Resume Preprocessing at the top to continue from this point.';
            return;
        }
        const stage = job.stage || (job.message && /cut|boundar/i.test(job.message) ? 'detect' : '');
        setStep(stage);
        // detect/audio are quick; shots are most of the work; the prompt is the last stretch
        let pct = 4;
        if (stage === 'detect') pct = 8;
        if (stage === 'shots' && total) pct = 10 + Math.round((done / total) * 80);
        if (stage === 'synthesis') pct = 94;
        progressFill.style.width = `${pct}%`;
        progressTitle.textContent = total && stage === 'shots'
            ? `Describing shot ${Math.min(done + 1, total)} of ${total}` : (plainMsg(job.message) || 'Working…');
        const eta = job.eta_s ? ` · about ${fmtTime(job.eta_s)} left` : '';
        progressTime.textContent = `${fmtTime(job.elapsed_s || 0)} elapsed${eta}`;
        progressSub.textContent = done ? `${done} shot${done > 1 ? 's' : ''} ready below. You can open them while the rest are analyzed.` : '';
    }

    // ---------- 3. rendering ----------
    function resetResults() {
        progressBanner.classList.add('hidden');
        [warningBox, summaryGrid, timelineSection, promptBox, chatBox, storyBox, resultTabs].forEach((el) => el.classList.add('hidden'));
        promptEmpty.classList.remove('hidden');
        chatEmpty.classList.remove('hidden');
        warningBox.textContent = '';
        shotList.innerHTML = '';
        renderedShotSigs = [];
        timeline.innerHTML = '';
        timelineScale.innerHTML = '';
        storyList.innerHTML = '';
        summaryGrid.innerHTML = '';
        reportMarkdown.innerHTML = '';
        chatThread.innerHTML = '';
        shotCount.textContent = '0';
        setHeroState('', '');
        chatHistory = [];
        currentReportText = '';
        currentChatContext = '';
        currentPromptText = '';
        currentShotPrompts = [];
        currentShots = [];
        renderNowPlaying(true);
        showTab('overview');
    }

    // While running, only append newly finished shots (no flicker). The final render replaces them all,
    // because logo text is consolidated across shots only once the run is complete.
    // One entry per shot number, in film order (a resumed job fills gaps in the middle, so the
    // list does not only grow at the end; a repeated report replaces the earlier one).
    const shotKey = (rep) => (rep && rep.shot ? rep.shot.index : -1);
    const shotSig = (rep) => `${shotKey(rep)}:${has((rep.description || {}).summary) ? 1 : 0}:${rep.error ? 1 : 0}`;
    function uniqueShots(list) {
        const byIndex = new Map();
        (list || []).forEach((rep) => byIndex.set(shotKey(rep), rep));
        return [...byIndex.values()].sort((a, b) => shotKey(a) - shotKey(b));
    }
    var renderedShotSigs = [];

    function renderShots(shots, finalResult) {
        shots = uniqueShots(shots);
        const sigs = shots.map(shotSig);
        const extendsRendered = renderedShotSigs.length <= sigs.length
            && renderedShotSigs.every((sg, i) => sg === sigs[i])
            && shotList.children.length === renderedShotSigs.length;
        if (finalResult || !extendsRendered) {
            shotList.innerHTML = '';
            storyList.innerHTML = '';
            shots.forEach((rep) => { shotList.appendChild(buildShotCard(rep)); storyList.appendChild(buildStoryRow(rep)); });
            if (finalResult) renderTimeline(shots, finalResult.video.duration_s);
        } else {
            for (let i = renderedShotSigs.length; i < shots.length; i++) {
                shotList.appendChild(buildShotCard(shots[i]));
                storyList.appendChild(buildStoryRow(shots[i]));
            }
        }
        renderedShotSigs = sigs;
        shotCount.textContent = String(shots.length);
        storyBox.classList.toggle('hidden', shots.length === 0);
        const grew = shots.length !== currentShots.length;
        currentShots = shots;
        if (grew || finalResult) renderNowPlaying(true);
    }

    const shotThumb = (rep) => {
        const urls = rep.keyframe_urls || [];
        return urls[Math.floor(urls.length / 2)] || urls[0] || '';
    };
    // One line per shot for the overview: what happens, or what was measured if the AI text is missing.
    const shotLine = (rep) => {
        const d = rep.description || {};
        if (has(d.summary)) return d.summary;
        const m = rep.measurements || {};
        const bits = [m.motion && m.motion.label, m.visual && m.visual.warmth && `${m.visual.warmth} tones`,
            (m.on_screen_text || []).length ? `text: ${m.on_screen_text.join(' · ')}` : ''].filter(Boolean);
        return bits.length ? `${bits.join(', ')} (no AI description)` : 'No description';
    };

    function buildStoryRow(rep) {
        const s = rep.shot;
        const row = document.createElement('button');
        row.type = 'button';
        row.className = 'story-row';
        const thumb = shotThumb(rep);
        row.innerHTML = `
            ${thumb ? `<img src="${esc(thumb)}" alt="" loading="lazy">` : '<span class="story-noimg">🎞️</span>'}
            <span class="story-num">${s.index}</span>
            <span class="story-text"><b>${s.start_s}s – ${s.end_s}s</b> · ${(s.end_s - s.start_s).toFixed(1)}s<br>${esc(shotLine(rep))}</span>`;
        row.addEventListener('click', () => openShot(s.index));
        return row;
    }

    function showResult(job) {
        const r = job.result;
        clientLog('info', 'result shown', `${r.shots.length} shots, warnings=${(r.warnings || []).length}`);
        const hasWarnings = r.warnings && r.warnings.length > 0;
        if (hasWarnings) setStatus('Complete with warnings', '#fbbf24');
        else setStatus(job.cached ? 'Loaded from cache' : 'Analysis Complete', '#34d399');
        heroForCurrentFile();
        resultTabs.classList.remove('hidden');
        setStep('done');

        // Overview
        const a = r.audio || {};
        const avg = r.video.duration_s / Math.max(r.shots.length, 1);
        const cap = (t) => String(t).replace(/^./, (c) => c.toUpperCase());
        const pace = avg < 1.2 ? 'Very fast cuts' : avg < 2.5 ? 'Fast cuts' : avg < 5 ? 'Steady pace' : 'Slow, lingering shots';
        const described = r.shots.filter((x) => x.description && has(x.description.summary)).length;
        heroLine.textContent = `${r.shots.length} shots in ${r.video.duration_s}s · ${pace.toLowerCase()}${a.available && a.tempo_bpm ? ` · ${Math.round(a.tempo_bpm)} BPM music` : ''}`;
        if (described < r.shots.length) setHeroState(`${described}/${r.shots.length} shots described`, 'warn');
        else setHeroState('Complete', 'ok');

        const items = [
            ['🎬', 'Shots', r.shots.length, `${described} described by AI`],
            ['⏱️', 'Length', `${r.video.duration_s}s`, `${r.video.fps} fps`],
            ['✂️', 'Avg shot', `${avg.toFixed(1)}s`, pace],
            ['📐', 'Format', r.video.aspect_ratio || '-', `${r.video.width}×${r.video.height} ${r.video.orientation || ''}`],
            ['🎵', 'Audio', a.available ? (a.energy ? cap(/energy/i.test(a.energy) ? a.energy : `${a.energy} energy`) : 'Yes') : 'None', a.available && a.tempo_bpm ? `${Math.round(a.tempo_bpm)} BPM` : ''],
        ];
        summaryGrid.innerHTML = items.map(([icon, k, v, sub]) =>
            `<div class="summary-item"><span>${icon} ${esc(k)}</span><strong>${esc(v)}</strong>${sub ? `<em>${esc(sub)}</em>` : ''}</div>`).join('');
        if (r.persistent_text && r.persistent_text.length) {
            summaryGrid.insertAdjacentHTML('beforeend',
                `<div class="summary-item wide"><span>🔤 Logos / text seen throughout</span><strong>${esc(r.persistent_text.join(' · '))}</strong></div>`);
        }
        if (a.available && has(a.transcript)) {
            summaryGrid.insertAdjacentHTML('beforeend',
                `<div class="summary-item wide"><span>🗣️ What is said</span><strong class="transcript">${esc(a.transcript)}</strong></div>`);
        }
        summaryGrid.classList.remove('hidden');

        // Warnings, in plain words
        const notes = friendlyWarnings(r.warnings || []);
        if (notes.length) {
            warningBox.classList.remove('hidden', 'ok');
            warningBox.innerHTML = notes.map((w) => `⚠️ ${w}`).join('<br>');
        }
        // Descriptions still pending: offer Resume / Restart right here, for this reel.
        const pendKey = currentReel || (currentUploadedFilename ? `upload:${currentUploadedFilename}` : null);
        if (pendKey && (described < r.shots.length || !r.recreation_prompt)) {
            const missing = r.shots.length - described;
            warningBox.classList.remove('hidden', 'ok');
            warningBox.insertAdjacentHTML('beforeend', `${warningBox.innerHTML ? '<br>' : ''}<div class="pend-panel" data-key="${esc(pendKey)}">
                <span class="pend-text"><strong>Description pending</strong> · ${missing ? `${missing} of ${r.shots.length} shots still need a description` : 'the final prompt is still missing'}.</span>
                ${pendButtonsHTML(pendKey)}</div>`);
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
        reportModelTag.textContent = '';
        if (r.recreation_prompt) {
            reportMarkdown.innerHTML = renderMarkdown(r.recreation_prompt);
            promptBox.classList.remove('hidden');
            promptEmpty.classList.add('hidden');
        } else {
            promptEmpty.textContent = 'No recreation prompt for this video yet, because the AI limit was reached before it could be written. Press 🎬 Analyze Shots later to create it.';
            promptEmpty.classList.remove('hidden');
        }

        // Chat
        chatBox.classList.remove('hidden');
        chatEmpty.classList.add('hidden');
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
            const thumb = shotThumb(rep);
            const color = (rep.measurements.visual.palette || [])[0] || '#334155';
            seg.style.background = thumb ? `center / cover no-repeat url("${thumb}"), ${color}` : color;
            seg.title = `Shot ${s.index} · ${s.start_s}s–${s.end_s}s (${len.toFixed(1)}s)\n${shotLine(rep)}`;
            seg.innerHTML = `<span>${s.index}</span>`;
            seg.addEventListener('click', () => openShot(s.index));
            timeline.appendChild(seg);
        });
        const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => `<span>${(duration * f).toFixed(f === 0 ? 0 : 1)}s</span>`);
        timelineScale.innerHTML = ticks.join('');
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
        const card = document.createElement('details');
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

        const noAi = !Object.keys(d).length;
        const body = noAi
            ? `<p class="shot-error">${rep.error && !/quota|rate limit|429/i.test(rep.error)
                ? `⚠️ ${esc(rep.error)}` : 'No AI description for this shot (the daily AI limit was reached). The measurements above are still accurate.'}</p>`
            : `<div class="kv-grid">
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
                <summary>🧾 Generation prompt for this shot <button class="btn btn-secondary btn-sm vp-copy" type="button">📋 Copy</button></summary>
                <div class="vp-tabs">
                    <button type="button" class="vp-tab active" data-tab="json">JSON</button>
                    ${['seedance', 'veo', 'kling', 'runway'].filter((x) => models[x]).map((x) =>
                        `<button type="button" class="vp-tab" data-tab="${x}">${x[0].toUpperCase() + x.slice(1)}</button>`).join('')}
                </div>
                <pre class="vp-body"></pre>
                ${d.structured_prompt ? '<p class="vp-note">provenance in the JSON: <b>measured</b> = computed from the video, <b>ai_estimate</b> = AI estimate, <b>default</b> = rule.</p>' : ''}
            </details>` : '';

        const thumb = shotThumb(rep);
        card.innerHTML = `
            <summary class="shot-head">
                ${thumb ? `<img class="shot-thumb" src="${esc(thumb)}" alt="" loading="lazy">` : ''}
                <div class="shot-headtext">
                    <div class="shot-title">
                        <span class="shot-num">Shot ${s.index}</span>
                        <span class="shot-time">${s.start_s}s – ${s.end_s}s</span>
                        <span class="shot-dur">${dur}s</span>
                        ${has(s.transition_in) ? `<span class="shot-trans">${esc(s.transition_in)}</span>` : ''}
                        ${noAi ? '<span class="shot-flag">measured only</span>' : ''}
                    </div>
                    <p class="shot-summary">${esc(shotLine(rep))}</p>
                </div>
                <div class="shot-actions">
                    <button class="btn btn-secondary btn-sm jump-btn" type="button" data-t="${s.start_s}">▶ Play</button>
                    <span class="shot-caret" aria-hidden="true">▾</span>
                </div>
            </summary>
            <div class="shot-body">
                <div class="shot-frames">${frames}</div>
                <div class="chip-row">${chips}</div>
                ${body}
                ${promptBlock}
            </div>`;

        if (sp) wirePromptViewer(card, sp, models);
        card.querySelector('.jump-btn').addEventListener('click', (ev) => {
            ev.preventDefault();      // don't toggle the card
            ev.stopPropagation();
            playShot(s.start_s, s.end_s);
        });
        return card;
    }

    // ---------- full reel view (complete video + what is on screen now) ----------
    const fullPlayer = $('fullPlayer');
    const reelSelect = $('reelSelect');
    const nowPlaying = $('nowPlaying');
    let currentShots = [];
    let npIndex = -1;

    const reelDownload = $('reelDownload');

    // The video on screen can be saved with one click (reels are named after their shortcode).
    function setDownload(src) {
        reelDownload.hidden = !src;
        if (!src) { reelDownload.removeAttribute('href'); return; }
        reelDownload.href = src;
        const file = decodeURIComponent(src.split('/').pop().split('?')[0]);
        const sc = (currentReel || '').startsWith('reel:') ? currentReel.slice(5) : null;
        reelDownload.download = sc ? `${sc}.mp4` : file.replace(/^video_\d{8}_\d{6}_/, '');
    }

    function setFullVideo(src) {
        setDownload(src);
        if ((fullPlayer.getAttribute('src') || '') === (src || '')) return;
        fullPlayer.pause();
        if (src) fullPlayer.src = src; else fullPlayer.removeAttribute('src');
        fullPlayer.load();
        npIndex = -1;
    }

    function shotAt(t) {
        return currentShots.findIndex((rep) => t >= rep.shot.start_s && t < rep.shot.end_s + 0.001);
    }

    function renderNowPlaying(force) {
        if (!currentShots.length) {
            nowPlaying.innerHTML = `<p class="np-empty">${fullPlayer.getAttribute('src')
                ? 'Press play to watch the whole reel. Shots are described here as they are analyzed.'
                : 'The video is not available yet.'}</p>`;
            npIndex = -1;
            return;
        }
        const i = Math.max(0, shotAt(fullPlayer.currentTime || 0));
        if (i === npIndex && !force) return;
        npIndex = i;
        const rep = currentShots[i];
        const s = rep.shot;
        const m = rep.measurements || {};
        const strip = currentShots.map((r, k) =>
            `<button type="button" class="np-seg${k === i ? ' on' : ''}" style="flex:${Math.max(r.shot.end_s - r.shot.start_s, 0.05)}" data-k="${k}" title="Shot ${r.shot.index}"></button>`).join('');
        nowPlaying.innerHTML = `
            <div class="np-top"><span class="np-label">On screen now</span><span class="np-count">Shot ${s.index} of ${currentShots.length}</span></div>
            <h5>Shot ${s.index} <span>${s.start_s}s – ${s.end_s}s · ${(s.end_s - s.start_s).toFixed(1)}s</span></h5>
            <p class="np-text">${esc(shotLine(rep))}</p>
            <div class="chip-row">
                ${m.motion ? `<span class="chip">🎥 ${esc(m.motion.label)}</span>` : ''}
                ${m.visual ? `<span class="chip">🌡️ ${esc(m.visual.warmth)}</span>` : ''}
            </div>
            <div class="np-strip">${strip}</div>
            <div class="np-actions">
                <button type="button" class="btn btn-secondary btn-sm" id="npPrev">◀ Prev</button>
                <button type="button" class="btn btn-secondary btn-sm" id="npNext">Next ▶</button>
                <button type="button" class="btn btn-secondary btn-sm" id="npOpen">Open shot details</button>
            </div>`;
        nowPlaying.querySelectorAll('.np-seg').forEach((b) => b.addEventListener('click', () => seekShot(Number(b.dataset.k))));
        $('npPrev').addEventListener('click', () => seekShot(Math.max(0, npIndex - 1)));
        $('npNext').addEventListener('click', () => seekShot(Math.min(currentShots.length - 1, npIndex + 1)));
        $('npOpen').addEventListener('click', () => openShot(s.index));
        timeline.querySelectorAll('.timeline-seg').forEach((seg, k) => seg.classList.toggle('playing', k === i));
    }

    function seekShot(k) {
        const rep = currentShots[k];
        if (!rep) return;
        fullPlayer.currentTime = rep.shot.start_s + 0.01;
        renderNowPlaying(true);
    }

    fullPlayer.addEventListener('timeupdate', () => renderNowPlaying(false));
    fullPlayer.addEventListener('seeked', () => renderNowPlaying(true));
    fullPlayer.addEventListener('loadedmetadata', () => renderNowPlaying(true));

    // Every video in the history, so the full reel can be switched from here too.
    function fillReelSelect(rows) {
        const opts = rows.map((r) => {
            const key = `${r.kind}:${r.id}`;
            const icon = r.kind === 'reel' ? '📥' : '⬆️';
            const extra = r.status === 'done' && r.shots ? ` · ${r.shots} shots` : r.status === 'new' ? ' · not analyzed' : ` · ${r.status}`;
            return `<option value="${esc(key)}">${icon} ${esc(r.title)}${esc(extra)}</option>`;
        });
        reelSelect.innerHTML = opts.join('');
        syncReelSelect();
    }
    function syncReelSelect() {
        const has_ = [...reelSelect.options].some((o) => o.value === currentReel);
        if (!has_ && currentReel === null && currentUploadedFilename) {
            reelSelect.insertAdjacentHTML('afterbegin', '<option value="" data-tmp="1">⬆️ Current upload</option>');
        }
        reelSelect.querySelectorAll('option[data-tmp]').forEach((o) => { if (currentReel !== null) o.remove(); });
        reelSelect.value = has_ ? currentReel : '';
    }
    reelSelect.addEventListener('change', () => { if (reelSelect.value) openReel(reelSelect.value); });

    // ---------- pause / resume preprocessing ----------
    const procState = $('procState');
    const procLabel = $('procLabel');
    const procToggle = $('procToggle');
    const procDetail = $('procDetail');
    const PROC_MS = 2000;
    let procPaused = false;
    let procBusy = false;

    function renderProc(st) {
        procPaused = !!st.paused;
        procLabel.textContent = st.label;
        procState.className = `proc-state ${st.state}`;
        procToggle.textContent = procPaused ? '▶ Resume Preprocessing' : '⏸ Pause Preprocessing';
        procToggle.classList.toggle('resume', procPaused);
        const parts = [];
        const j = st.job;
        if (j) {
            const where = j.stage === 'shots' && j.total ? `shot ${Math.min(j.current + (j.paused ? 0 : 1), j.total)} of ${j.total}`
                : j.stage === 'detect' ? 'finding cuts' : j.stage === 'audio' ? 'audio' : j.stage === 'synthesis' ? 'writing prompt' : j.stage;
            const name = j.video.replace(/^video_\d{8}_\d{6}_/, '').replace(/\.\w+$/, '');
            parts.push(j.paused ? `Paused at ${where} · ${name}` : st.state === 'pausing' ? `Finishing ${where}, then pausing` : `${name} · ${where}`);
        }
        const waiting = (st.queue || []).filter((q) => !j || !j.video.includes(q.shortcode)).length;
        if (waiting) parts.push(`${waiting} reel${waiting > 1 ? 's' : ''} waiting`);
        procDetail.textContent = parts.join(' · ');
        renderQueue(st.queue || [], st.paused);
    }

    // ---------- Instagram DM delivery health (tunnel + Meta webhook) ----------
    const dmAlert = $('dmAlert');
    const dmProblems = $('dmProblems');
    const dmMeta = $('dmMeta');
    const dmRecheck = $('dmRecheck');
    const DM_MS = 30000;
    let dmOk = null;

    function ago(iso) {
        if (!iso) return 'never';
        const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
        if (s < 90) return 'just now';
        if (s < 5400) return `${Math.round(s / 60)} min ago`;
        if (s < 129600) return `${Math.round(s / 3600)} h ago`;
        return `${Math.round(s / 86400)} days ago`;
    }

    function renderDelivery(d) {
        dmOk = !!d.ok;
        dmAlert.hidden = dmOk || !d.checked_at;
        dmProblems.replaceChildren(...(d.problems || []).map((t) => {
            const li = document.createElement('li');
            li.textContent = t;
            return li;
        }));
        dmMeta.textContent = `Last DM received: ${ago(d.last_webhook_at)} · checked ${ago(d.checked_at)}`;
        if (dmOk) {
            igLive.title = `Instagram DMs are arriving. Last DM received ${ago(d.last_webhook_at)}.`;
        }
    }

    async function refreshDelivery() {
        try {
            const res = await fetch('/api/instagram/delivery');
            if (res.ok) renderDelivery(await res.json());
        } catch (_) { /* pipeline restarting */ }
        finally { setTimeout(refreshDelivery, DM_MS); }
    }

    dmRecheck.addEventListener('click', async () => {
        dmRecheck.disabled = true;
        dmRecheck.textContent = 'Checking…';
        try {
            const res = await fetch('/api/instagram/delivery/check', { method: 'POST' });
            if (res.ok) renderDelivery(await res.json());
        } catch (err) {
            showUiError(`Could not check DM delivery: ${err.message}`);
        } finally {
            dmRecheck.disabled = false;
            dmRecheck.textContent = 'Check again';
        }
    });

    // ---------- processing queue: renumber and pause single reels ----------
    const qPanel = $('qPanel');
    const qList = $('qList');
    const qCount = $('qCount');
    let qSig = '';
    let qBusy = false;

    function renderQueue(queue, allPaused) {
        if (qBusy || (qList.contains(document.activeElement) && document.activeElement.tagName === 'INPUT')) return;
        const sig = JSON.stringify([queue, allPaused]);
        if (sig === qSig) return;
        qSig = sig;
        qPanel.hidden = !queue.length;
        const waiting = queue.filter((q) => q.status === 'queued');
        qCount.textContent = waiting.length ? `${waiting.length} waiting` : '';
        qList.replaceChildren(...queue.map((q) => {
            const li = document.createElement('li');
            li.className = `q-item ${q.status}${q.held ? ' held' : ''}`;
            const name = document.createElement('button');
            name.type = 'button';
            name.className = 'q-name';
            name.textContent = q.shortcode;
            name.title = 'Open this reel';
            name.addEventListener('click', () => openReel(`reel:${q.shortcode}`));
            const state = document.createElement('span');
            state.className = 'q-state';
            if (q.status === 'processing') {
                const num = document.createElement('span');
                num.className = 'q-now'; num.title = allPaused ? 'Paused: press Resume at the top to continue' : 'This reel is being analysed right now';
                num.textContent = allPaused ? '⏸' : '▶';
                state.textContent = allPaused ? 'Paused (top button)' : 'Processing now';
                const del = document.createElement('button');
                del.type = 'button'; del.className = 'q-btn q-del'; del.textContent = '🗑'; del.title = 'Stop analysing this reel and delete it';
                del.addEventListener('click', () => deleteVideo(`reel:${q.shortcode}`, q.shortcode, q.status, del));
                li.append(num, name, state, del);
                return li;
            }
            const num = document.createElement('input');
            num.type = 'number';
            num.min = 1;
            num.max = waiting.length;
            num.value = q.position || '';
            num.className = 'q-pos';
            num.title = 'Queue number: type a new one and press Enter';
            num.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); num.blur(); } });
            num.addEventListener('change', () => {
                const v = parseInt(num.value, 10);
                if (v && v !== q.position) queueAction(q.shortcode, 'move', v);
                else num.value = q.position || '';
            });
            num.addEventListener('blur', () => { qSig = ''; });
            state.textContent = q.held ? 'Paused' : allPaused ? 'Waiting (all paused)' : 'Waiting';
            const up = document.createElement('button');
            up.type = 'button'; up.className = 'q-btn'; up.textContent = '▲'; up.title = 'Move up: run this reel sooner';
            up.disabled = q.position <= 1;
            up.addEventListener('click', () => queueAction(q.shortcode, 'move', q.position - 1));
            const down = document.createElement('button');
            down.type = 'button'; down.className = 'q-btn'; down.textContent = '▼'; down.title = 'Move down: run this reel later';
            down.disabled = q.position >= waiting.length;
            down.addEventListener('click', () => queueAction(q.shortcode, 'move', q.position + 1));
            const hold = document.createElement('button');
            hold.type = 'button';
            hold.className = `q-btn q-hold${q.held ? ' resume' : ''}`;
            hold.textContent = q.held ? '▶ Resume' : '⏸ Pause';
            hold.title = q.held ? 'Let this reel run when its turn comes' : 'Skip this reel until you resume it';
            hold.addEventListener('click', () => queueAction(q.shortcode, q.held ? 'release' : 'hold'));
            const del = document.createElement('button');
            del.type = 'button'; del.className = 'q-btn q-del'; del.textContent = '🗑'; del.title = 'Remove this reel from the queue and delete it';
            del.addEventListener('click', () => deleteVideo(`reel:${q.shortcode}`, q.shortcode, q.status, del));
            li.append(num, name, state, up, down, hold, del);
            return li;
        }));
    }

    async function queueAction(shortcode, action, position) {
        if (qBusy) return;
        qBusy = true;
        try {
            const qs = action === 'move' ? `?position=${position}` : '';
            const res = await fetch(`/api/instagram/reels/${encodeURIComponent(shortcode)}/${action}${qs}`, { method: 'POST' });
            const body = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(body.detail || 'Request failed');
            clientLog('info', `queue ${action} ${shortcode}${position ? ' -> ' + position : ''}`);
        } catch (err) {
            showUiError(`Could not change the queue: ${err.message}`);
        } finally {
            qBusy = false;
            qSig = '';
            try {
                const res = await fetch('/api/processing');
                if (res.ok) renderProc(await res.json());
            } catch (_) { /* the next poll catches up */ }
        }
    }

    async function refreshProc() {
        try {
            const res = await fetch('/api/processing');
            if (res.ok) renderProc(await res.json());
        } catch (_) { /* server restarting; try again */ }
        finally { setTimeout(refreshProc, PROC_MS); }
    }

    procToggle.addEventListener('click', async () => {
        if (procBusy) return;
        procBusy = true;
        procToggle.disabled = true;
        try {
            const res = await fetch(`/api/processing/${procPaused ? 'resume' : 'pause'}`, { method: 'POST' });
            const st = await res.json();
            if (!res.ok) throw new Error(st.detail || 'Request failed');
            clientLog('info', `processing ${st.paused ? 'paused' : 'resumed'}`);
            renderProc(st);
        } catch (err) {
            showUiError(`Could not change preprocessing: ${err.message}`);
        } finally {
            procBusy = false;
            procToggle.disabled = false;
        }
    });

    refreshProc();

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
        const player = fullPlayer.getAttribute('src') ? fullPlayer : videoPlayer;
        player.currentTime = start;
        player.play();
        const stopAt = () => {
            if (player.currentTime >= end - 0.03) {
                player.pause();
                player.removeEventListener('timeupdate', stopAt);
            }
        };
        player.addEventListener('timeupdate', stopAt);
        // Only scroll when the player is off-screen.
        const box = player.getBoundingClientRect();
        if (box.top < 0 || box.bottom > window.innerHeight) {
            player.scrollIntoView({ behavior: 'smooth', block: 'center' });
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
    refreshDelivery();
    const IG_LIST_MS = 4000;
    let knownReels = null;      // reel keys seen so far; null until the first load
    let reelRows = '';          // last rendered list, as JSON

    const keyOf = (it) => `${it.kind}:${it.id}`;
    let deepLinkKey = (() => {
        const k = new URLSearchParams(location.search).get('open') || '';
        return /^(reel|upload):[^/\\]+$/.test(k) ? k : null;
    })();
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

    // ---------- Resume / Restart for reels whose descriptions are pending ----------
    const describeBusy = new Map();   // key -> 'resume' | 'restart' while the request is in flight / queued
    const describeWatch = new Map();  // key -> title, until the re-run finishes (then a toast)

    function pendButtonsHTML(key, compact = false) {
        const busy = describeBusy.get(key);
        const btn = (mode, icon, label, busyLabel, cls, tip) => {
            const on = busy === mode;
            return `<button type="button" class="pend-btn ${cls}${on ? ' loading' : ''}" data-key="${esc(key)}" data-mode="${mode}"
                ${busy ? 'disabled aria-disabled="true"' : ''} title="${tip}">
                ${on ? '<span class="pend-spin" aria-hidden="true"></span>' : `<span aria-hidden="true">${icon}</span>`}
                <span>${on ? busyLabel : label}</span></button>`;
        };
        return `<span class="pend-actions${compact ? ' compact' : ''}">`
            + btn('resume', '▶', 'Resume', 'Resuming…', 'pend-resume', 'Describe only the shots that are still missing, then write the final prompt')
            + btn('restart', '↻', 'Restart', 'Restarting…', 'pend-restart', 'Analyse this reel again from scratch')
            + '</span>';
    }

    function paintPendButtons(key) {
        document.querySelectorAll('.pend-actions').forEach((el) => {
            const b = el.querySelector('.pend-btn');
            if (b && b.dataset.key === key) el.outerHTML = pendButtonsHTML(key, el.classList.contains('compact'));
        });
    }

    async function startDescribe(key, mode) {
        if (!key || describeBusy.has(key)) return;   // one request per reel at a time
        const { kind, id } = splitKey(key);
        describeBusy.set(key, mode);
        paintPendButtons(key);
        try {
            const res = await fetch(`/api/videos/${kind}/${encodeURIComponent(id)}/describe?mode=${mode}`, { method: 'POST' });
            const body = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(res.status === 429 ? 'Another video is being analysed right now. Try again when it finishes.' : (body.detail || 'Could not start'));
            clientLog('info', `describe ${mode}`, key);
            describeWatch.set(key, id);
            showToast(body.already ? 'Already running for this reel' : (mode === 'resume' ? 'Resuming the missing descriptions…' : 'Restarting the analysis…'));
            reelRows = '';
            if (currentReel === key) openReel(key);
        } catch (err) {
            describeBusy.delete(key);
            paintPendButtons(key);
            showUiError(`${mode === 'resume' ? 'Resume' : 'Restart'} failed: ${err.message}`);
        }
    }

    // Keep the loading state until the list shows the reel running, then announce when it is done.
    function trackDescribe(rows) {
        for (const r of rows) {
            const key = keyOf(r);
            if (describeBusy.has(key) && (r.status === 'queued' || r.status === 'processing' || (r.status === 'done' && !r.pending))) describeBusy.delete(key);
            if (describeWatch.has(key) && (r.status === 'done' || r.status === 'failed') && !describeBusy.has(key)) {
                describeWatch.delete(key);
                if (r.status === 'failed') showToast(`${r.title}: the re-run stopped`);
                else if (r.pending) showToast(`${r.title}: still ${r.shots - (r.described || 0)} shot(s) pending (daily AI limit)`);
                else showToast(`✓ ${r.title}: all descriptions are done`);
                if (currentReel === key) openReel(key);
            }
        }
    }

    document.addEventListener('click', (e) => {
        const b = e.target.closest('.pend-btn');
        if (!b) return;
        e.preventDefault();
        e.stopPropagation();
        if (b.disabled) return;
        startDescribe(b.dataset.key, b.dataset.mode);
    });

    function highlightReel() {
        igList.querySelectorAll('.ig-item').forEach((el) => el.classList.toggle('active', el.dataset.key === currentReel));
        syncReelSelect();
    }

    function renderReelList(rows) {
        trackDescribe(rows);
        const sig = JSON.stringify(rows) + JSON.stringify([...describeBusy]);
        if (sig === reelRows) return; // unchanged: keep the DOM so clicks never land on a replaced row
        reelRows = sig;
        fillReelSelect(rows);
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
            const pendingRow = r.status === 'done' && r.pending;
            if (pendingRow) sub = [`${r.described ?? 0}/${r.shots} described`, r.duration ? `${r.duration}s` : '', when].filter(Boolean).join(' · ');
            const label = pendingRow ? 'pending' : (r.status === 'new' ? 'saved' : r.status);
            const thumb = r.thumb
                ? `<img class="ig-thumb" src="${esc(r.thumb)}" alt="" loading="lazy">`
                : `<span class="ig-thumb">${r.kind === 'reel' ? '🎞️' : '🎬'}</span>`;
            const tags = (r.buckets || []).map((b) => '#' + b).join(' ');
            const src = r.kind !== 'reel'
                ? '<span class="ig-src upload" title="Source: uploaded on this page">Upload</span>'
                : r.source === 'hashtag'
                    ? `<span class="ig-src reel" title="Source: found by hashtag on 8020 and approved there${r.category ? ' · ' + esc(r.category) : ''}">${esc(tags || 'Hashtag')}</span>`
                    : '<span class="ig-src reel" title="Source: sent to your Instagram account by DM">Instagram DM</span>';
            const statusTip = pendingRow ? `Description pending: ${r.described ?? 0} of ${r.shots} shots are described. Use Resume to finish it`
                : ({ done: 'Done: fully analysed. Click the reel to see it', failed: 'Failed: the analysis stopped. Open the reel to see why',
                    new: 'Saved: not analysed yet', queued: 'Queued: waiting for its turn', processing: 'Analysing now',
                    downloading: 'Downloading the reel from Instagram' }[r.status] || r.status);
            return `<div class="ig-row"><button type="button" class="ig-item" data-key="${esc(keyOf(r))}">
                ${thumb}
                <span class="ig-body">
                    <span class="ig-title"><span class="ig-name" title="${esc(r.title)}">${esc(r.title)}</span> <span class="ig-status ${esc(pendingRow ? 'pending' : r.status)}" title="${esc(statusTip)}">${esc(label)}</span></span>
                    <span class="ig-sub" title="${esc(sub)}">${src} ${esc(sub)}</span>
                </span>
            </button><button type="button" class="ig-del" data-key="${esc(keyOf(r))}" data-title="${esc(r.title)}" data-status="${esc(r.status)}" title="Delete this video, its analysis and its files">🗑</button></div>`
                + (pendingRow ? `<div class="ig-pend">${pendButtonsHTML(keyOf(r), true)}</div>` : '');
        }).join('');
        igList.querySelectorAll('.ig-item').forEach((el) => el.addEventListener('click', () => openReel(el.dataset.key)));
        igList.querySelectorAll('.ig-del').forEach((el) => el.addEventListener('click', (e) => {
            e.stopPropagation();
            deleteVideo(el.dataset.key, el.dataset.title, el.dataset.status, el);
        }));
        highlightReel();
    }

    // Delete a reel or upload for good (finished or not): stops it if running, frees its files.
    async function deleteVideo(key, title, status, btn) {
        const running = status === 'processing' || status === 'queued';
        const msg = `Delete "${title}"?\n\n` + (running ? 'It will be stopped and removed from the queue. ' : '')
            + 'Its video, keyframes and analysis will be removed from this PC. This cannot be undone.';
        if (!window.confirm(msg)) return;
        const [kind, ...rest] = key.split(':');
        const id = rest.join(':');
        if (btn) { btn.disabled = true; btn.textContent = '…'; }
        try {
            const res = await fetch(`/api/videos/${kind}/${encodeURIComponent(id)}`, { method: 'DELETE' });
            const body = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(body.detail || 'Delete failed');
            clientLog('info', `deleted ${key}`, `${body.freed_mb} MB`);
            showToast(`Deleted ${title} · ${body.freed_mb} MB freed`);
            if (currentReel === key || (kind === 'upload' && currentUploadedFilename === id)) {
                leaveReel();
                resetResults();
                setFullVideo('');
                openAfterDelete = true;
            }
            reelRows = '';
            qSig = '';
        } catch (err) {
            showUiError(`Could not delete ${title}: ${err.message}`);
            if (btn) { btn.disabled = false; btn.textContent = '🗑'; }
        }
    }
    let openAfterDelete = false;

    function showToast(text, ms = 2600) {
        const t = document.createElement('div');
        t.className = 'toast-msg';
        t.textContent = text;
        document.body.appendChild(t);
        setTimeout(() => t.classList.add('out'), ms);
        setTimeout(() => t.remove(), ms + 600);
    }

    async function refreshReelList() {
        try {
            const res = await fetch('/api/videos');
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Could not load videos');
            const rows = data.items;
            igLive.classList.toggle('off', !data.pipeline_online);
            igLive.textContent = data.pipeline_online ? '● live' : '● Instagram offline';
            igLive.title = data.pipeline_online ? 'Checks for new reels every few seconds' : 'Instagram is not connected right now';
            renderReelList(rows);
            if (openAfterDelete) {
                openAfterDelete = false;
                if (rows.length) openReel(keyOf(rows[0]));
            }

            const reelKeys = rows.filter((r) => r.kind === 'reel').map(keyOf);
            if (knownReels === null) {
                knownReels = new Set(reelKeys);
                // A link from the mood board (?open=reel:<shortcode> or ?open=upload:<file>) opens that reel;
                // otherwise open the newest video so its analysis is on screen straight away.
                if (deepLinkKey) {
                    openReel(deepLinkKey);
                    setTimeout(() => document.querySelector('.results-container, #resultsContainer')
                        ?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 400);
                    deepLinkKey = null;
                } else if (rows.length && !currentUploadedFilename && !currentReel) openReel(keyOf(rows[0]));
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
        setFullVideo(src);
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
    // "Sent again by DM" popup (resent.js): Show opens that reel here and highlights it in the list.
    document.addEventListener('resent:show', (e) => {
        e.preventDefault();
        openReel(e.detail.key);
        const row = document.querySelector(`.ig-item[data-key="${CSS.escape(e.detail.key)}"]`);
        if (row) {
            window.resentHighlight(row);
            setTimeout(() => document.querySelector('.results-container, #resultsContainer')
                ?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 1200);
        }
    });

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
        setHero(kind === 'reel' ? 'Instagram reel' : 'Upload', kind === 'reel' ? data.shortcode : data.title,
            reelTime(data.created_at) ? `Received ${reelTime(data.created_at)}` : '');

        if ((data.status === 'done' || data.status === 'failed') && data.result) {
            resetResults();
            handleJob({ status: 'done', job_id: data.job_id, shots: data.result.shots, result: data.result, cached: false });
            if (!(data.result.warnings || []).length) setStatus(kind === 'reel' ? 'Instagram reel · Analysis Complete' : 'Analysis Complete', '#34d399');
            if (data.status === 'failed') {   // the latest re-run stopped; the earlier result is still valid
                setHeroState('Last re-run stopped', 'warn');
                warningBox.classList.remove('hidden', 'ok');
                warningBox.insertAdjacentHTML('beforeend', `${warningBox.innerHTML ? '<br>' : ''}⚠️ The latest re-run did not finish (${esc(data.message || 'stopped')}). Showing the earlier analysis.`);
            }
            if (kind === 'upload' && data.message) {   // an earlier result is shown, but the latest re-run did not finish
                warningBox.classList.remove('hidden', 'ok');
                warningBox.insertAdjacentHTML('beforeend', `${warningBox.innerHTML ? '<br>' : ''}⚠️ ${esc(data.message)}`);
            }
            return;
        }
        if (data.status === 'done' && data.legacy) {
            resetResults();
            setStatus('Older analysis', '#fbbf24');
            setHeroState('Needs a re-run', 'warn');
            showReelNotice('This reel was analyzed before the shot-by-shot breakdown existed. Retry it to get the full shot analysis.', true);
            return;
        }
        if (data.status === 'new') {
            resetResults();
            setStatus('Not analyzed yet', '');
            setHeroState('Not analyzed yet', '');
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
            setHeroState('Failed', 'bad');
            showReelNotice(`⚠️ This ${kind === 'reel' ? 'reel' : 'video'} failed: ${esc(data.message || 'unknown error')}`, kind === 'reel');
            return;
        }
        // Waiting in line to resume: keep showing what the earlier run already finished.
        if (data.status === 'queued' && data.result && (data.result.shots || []).length) {
            if (!refresh) {
                resetResults();
                handleJob({ status: 'done', job_id: data.job_id, shots: data.result.shots, result: data.result, cached: false });
                warningBox.classList.remove('hidden', 'ok');
                warningBox.insertAdjacentHTML('afterbegin', '⏳ Waiting in the queue to continue. The descriptions finished earlier are kept and shown below; only the missing ones will be added.<br>');
                warningBox.querySelectorAll('.pend-panel').forEach((el) => el.remove());
                setHeroState('Queued to resume', 'warn');
            }
            scheduleReelRefresh(4000);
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
