let currentSessionId = null;
let students = [];
let sortableInstance = null;
const sessionOptions = {};

const HONORS_LABELS = {honors: 'With honors', highest_honors: 'With highest honors'};

const sessionSelect = document.getElementById('session-select');
const playNextBtn = document.getElementById('play-next-btn');
const syncBtn = document.getElementById('sync-btn');
const resetBtn = document.getElementById('reset-btn');
const studentList = document.getElementById('student-list');
const nowPlaying = document.getElementById('now-playing');
const nowPlayingName = document.getElementById('now-playing-name');
const nowPlayingMeta = document.getElementById('now-playing-meta');
const audioPlayer = document.getElementById('audio-player');
const rosterTools = document.getElementById('roster-tools');
const announceStatus = document.getElementById('announce-status');
const importBtn = document.getElementById('import-btn');
const generateBtn = document.getElementById('generate-btn');
const clearRosterBtn = document.getElementById('clear-roster-btn');
const cardsLink = document.getElementById('cards-link');
clearRosterBtn.hidden = true;
const rosterFile = document.getElementById('roster-file');

let statusTimer = null;
let statusFailures = 0;
const MAX_STATUS_FAILURES = 20;  // about a minute of retries at 3s

// Load events and sessions on page load
async function init() {
    const resp = await fetch('/admin/api/events');
    const events = await resp.json();

    // Clear options
    while (sessionSelect.options.length > 1) sessionSelect.remove(1);

    for (const event of events) {
        // A retired ceremony keeps its data and stays reachable by id, it just
        // stops cluttering the picker
        if (!event.active) continue;
        for (const session of event.sessions) {
            // Keep the whole session, not a hand-picked few fields. Copying
            // them one by one meant adding a per-session option server side
            // and having it silently never arrive here.
            sessionOptions[session.id] = session;
            const opt = document.createElement('option');
            opt.value = session.id;
            opt.textContent = event.name + ' — ' + session.label;
            sessionSelect.appendChild(opt);
        }
    }
}

function isSeatingSession() {
    return (sessionOptions[currentSessionId] || {}).order === 'seating';
}

function isRosterSession() {
    return (sessionOptions[currentSessionId] || {}).roster === true;
}

// A session that enrols whoever submitted its form has no roster to import,
// so the import control would only invite someone to overwrite it with a CSV.
function enrolsFromForm() {
    return (sessionOptions[currentSessionId] || {}).enroll === 'form';
}

sessionSelect.addEventListener('change', async () => {
    currentSessionId = sessionSelect.value;
    clearTimeout(statusTimer);
    rosterTools.hidden = !isRosterSession();
    // Only the import control goes: this group also holds Generate
    // announcements and Clear roster, which a form-enrolled session needs.
    importBtn.hidden = enrolsFromForm();
    announceStatus.textContent = '';
    if (currentSessionId) {
        await loadStudents();
        playNextBtn.disabled = false;
    } else {
        studentList.replaceChildren(createEmptyState('Select a session to view students'));
        playNextBtn.disabled = true;
    }
});

async function loadStudents() {
    const resp = await fetch('/admin/api/students?session_id=' + currentSessionId);
    students = await resp.json();
    renderStudents();
    if (isRosterSession()) await refreshAnnounceStatus();
}

// Announcement clip progress for roster sessions; polls while a generation run is going
async function refreshAnnounceStatus() {
    clearTimeout(statusTimer);
    const sessionId = currentSessionId;

    let resp;
    try {
        resp = await fetch(`/admin/api/sessions/${sessionId}/announcements/status`);
    } catch (e) {
        resp = null;
    }
    if (sessionId !== currentSessionId) return;
    if (!resp || !resp.ok) {
        // One failed poll must not end the polling. A blip or a cold start used
        // to stop it for good, leaving every row on "Outdated" long after the
        // run had finished, with nothing short of a reload to recover. Bounded,
        // so a genuinely dead endpoint does not get polled forever.
        if (++statusFailures <= MAX_STATUS_FAILURES) {
            statusTimer = setTimeout(() => refreshAnnounceStatus(), 3000);
        } else {
            announceStatus.textContent = 'Cannot reach the server, reload to retry';
        }
        return;
    }
    statusFailures = 0;
    const st = await resp.json();

    const needs = st.stale + st.missing;
    let text;
    if (st.total === 0) {
        text = 'No roster yet';
    } else if (st.running) {
        text = `Generating: ${st.ready} of ${st.total} ready`;
    } else if (needs === 0) {
        text = `All ${st.total} announcements ready`;
    } else {
        text = `${st.ready} of ${st.total} ready, ${needs} need generating`;
    }
    if (st.failed.length > 0) text += `, ${st.failed.length} failed`;
    if (st.no_recording > 0) text += `, ${st.no_recording} without a recording`;
    announceStatus.textContent = text;
    announceStatus.title = st.failed.map(f => `${f.name}: ${f.message}`).join('\n');
    generateBtn.disabled = st.running || st.total === 0;

    if (st.running) {
        statusTimer = setTimeout(async () => {
            await refreshAnnounceStatus();
            if (!generateBtn.disabled && currentSessionId === sessionId) await loadStudents();
        }, 3000);
    }
}

function createEmptyState(text) {
    const div = document.createElement('div');
    div.className = 'empty-state';
    div.textContent = text;
    return div;
}

function createHeader(text) {
    const header = document.createElement('div');
    header.className = 'student-group-header';
    header.textContent = text;
    return header;
}

function renderStudents() {
    // Nothing imported means nothing to clear, and a destructive button with
    // nothing behind it is only a way to make a mistake
    clearRosterBtn.hidden = !isRosterSession() || students.length === 0;

    // Carry the chosen session through, so Cards opens on the right one
    // instead of making you pick it again
    cardsLink.href = isRosterSession() && currentSessionId
        ? `/admin/cards?s=${currentSessionId}`
        : '/admin/cards';

    studentList.replaceChildren();
    if (sortableInstance) {
        sortableInstance.destroy();
        sortableInstance = null;
    }

    if (students.length === 0) {
        studentList.appendChild(createEmptyState('No students in this session'));
        return;
    }

    const seating = isSeatingSession();
    const roster = isRosterSession();
    let currentCollege = '';
    let sawSeated = false;
    let sawUnseated = false;
    let seatedBox = null; // its own container so dragging cannot cross into the unseated rows

    for (const s of students) {
        const unseated = seating && s.seat_position === null;

        if (seating) {
            if (!unseated && !sawSeated) {
                sawSeated = true;
                studentList.appendChild(createHeader('Seating order'));
                seatedBox = document.createElement('div');
                studentList.appendChild(seatedBox);
            } else if (unseated && !sawUnseated) {
                sawUnseated = true;
                studentList.appendChild(createHeader('Not yet seated'));
            }
        } else if (!roster && s.college && s.college !== currentCollege) {
            // Only a college session groups by college. Everyone in a roster
            // session comes from the one college that gave us the roster, and
            // the Form no longer asks, so grouping there is a header with the
            // whole list under it, or an empty one.
            currentCollege = s.college;
            studentList.appendChild(createHeader(currentCollege));
        }

        const row = document.createElement('div');
        row.className = 'student-row' + (s.played ? ' played' : '')
            + (seating ? ' seating' : '') + (unseated ? ' unseated' : '');
        row.dataset.id = s.id;

        const lead = document.createElement('span');
        if (seating) {
            lead.className = 'seat-number';
            lead.textContent = unseated ? '' : String(s.seat_position);
            if (!unseated) {
                const grip = document.createElement('span');
                grip.className = 'drag-handle';
                grip.textContent = '::';
                row.appendChild(grip);
            }
        } else {
            lead.className = 'drag-handle';
            lead.textContent = '::';
        }

        const name = document.createElement('span');
        name.className = 'name';
        name.textContent = s.typed_name;
        if (roster && s.has_recording === false) {
            const tag = document.createElement('span');
            tag.className = 'no-recording';
            tag.title = 'No voice recording, so no announcement is produced';
            tag.textContent = 'No recording';
            name.appendChild(tag);
        }

        const major = document.createElement('span');
        major.className = 'major';
        major.textContent = s.major || '';

        const status = document.createElement('span');
        let statusClass;
        let statusText;
        if (roster) {
            statusClass = s.announcement === 'ready' ? 'ready' : (s.announcement === 'stale' ? 'processing' : 'pending');
            statusText = s.announcement === 'ready' ? 'Ready' : (s.announcement === 'stale' ? 'Outdated' : 'Pending');
        } else {
            statusClass = s.has_audio ? 'ready' : (s.status === 'processing' ? 'processing' : 'pending');
            statusText = s.has_audio ? 'Ready' : (s.status === 'processing' ? 'Processing' : 'Pending');
        }
        status.className = 'status ' + statusClass;
        status.textContent = statusText;

        // Checking a name before the ceremony has nothing to do with seating
        // or the queue: it plays the clip and changes nothing.
        const previewBtn = document.createElement('button');
        previewBtn.className = 'btn-icon preview-btn';
        previewBtn.type = 'button';
        previewBtn.textContent = '\u25B6';
        if (s.entry_id && s.announcement === 'ready') {
            previewBtn.title = 'Play this announcement to check it';
            previewBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                audioPlayer.src = `/audio/announcement/${s.entry_id}?t=${Date.now()}`;
                audioPlayer.play().catch(err => alert('Could not play: ' + err.message));
            });
        } else {
            previewBtn.disabled = true;
            previewBtn.title = 'Generate announcements first';
        }

        const reprocessBtn = document.createElement('button');
        reprocessBtn.className = 'btn-icon reprocess-btn';
        reprocessBtn.type = 'button';
        reprocessBtn.textContent = '↻';
        reprocessBtn.title = "Re-download and re-process this student's audio";
        reprocessBtn.addEventListener('click', async (e) => {
            e.stopPropagation();
            if (reprocessBtn.disabled) return;
            reprocessBtn.disabled = true;
            const prevStatusText = status.textContent;
            const prevStatusClass = status.className;
            status.className = 'status processing';
            status.textContent = 'Processing';
            try {
                const resp = await fetch(`/admin/api/students/${s.id}/reprocess`, {method: 'POST'});
                const data = await resp.json();
                if (data.status === 'ok') {
                    if (currentSessionId) await loadStudents();
                } else {
                    alert('Re-process failed: ' + (data.message || 'Unknown error'));
                    status.className = prevStatusClass;
                    status.textContent = prevStatusText;
                    reprocessBtn.disabled = false;
                }
            } catch (err) {
                alert('Re-process error: ' + err.message);
                status.className = prevStatusClass;
                status.textContent = prevStatusText;
                reprocessBtn.disabled = false;
            }
        });

        row.appendChild(lead);
        row.appendChild(name);
        row.appendChild(major);
        if (s.honors_level) {
            const honors = document.createElement('span');
            honors.className = 'honors-tag';
            honors.textContent = s.honors_level === 'highest_honors' ? 'Highest honors' : 'Honors';
            row.appendChild(honors);
        }
        row.appendChild(previewBtn);
        row.appendChild(reprocessBtn);
        row.appendChild(status);
        (seating && !unseated ? seatedBox : studentList).appendChild(row);
    }

    if (seating) {
        // Seated students are reordered within the session, never through the global sort order
        if (seatedBox) {
            sortableInstance = new Sortable(seatedBox, {
                handle: '.drag-handle',
                ghostClass: 'sortable-ghost',
                onEnd: saveSeatingOrder,
            });
        }
    } else {
        sortableInstance = new Sortable(studentList, {
            handle: '.drag-handle',
            ghostClass: 'sortable-ghost',
            filter: '.student-group-header',
            onEnd: saveOrder,
        });
    }
}

async function saveSeatingOrder() {
    const sessionId = currentSessionId;
    const order = Array.from(studentList.querySelectorAll('.student-row.seating:not(.unseated)'))
        .map(row => row.dataset.id);
    const resp = await fetch(`/admin/api/sessions/${sessionId}/seating/order`, {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({order}),
    });
    if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        alert('Could not save the order: ' + (err.detail || 'Unknown error'));
    }
    if (sessionId === currentSessionId) await loadStudents();
}

async function saveOrder() {
    const rows = studentList.querySelectorAll('.student-row');
    const order = Array.from(rows).map((row, i) => ({
        id: row.dataset.id,
        sort_order: i + 1,
    }));

    await fetch('/admin/api/students/reorder', {
        method: 'PATCH',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({order}),
    });
}

playNextBtn.addEventListener('click', async () => {
    const resp = await fetch('/admin/api/ceremony/next?session_id=' + currentSessionId);
    const data = await resp.json();

    if (data.done) {
        nowPlaying.style.display = 'block';
        const started = document.querySelector('.student-row.played');
        if (isSeatingSession() && !started) {
            nowPlayingName.textContent = 'No students to play';
            nowPlayingMeta.textContent = '';
            return;
        }
        nowPlayingName.textContent = 'Ceremony complete';
        nowPlayingMeta.textContent = '';
        playNextBtn.disabled = true;
        return;
    }

    // Mark as played and get audio
    const playResp = await fetch('/admin/api/ceremony/play/' + data.id + '?session_id=' + currentSessionId, {method: 'POST'});
    if (!playResp.ok) {
        const err = await playResp.json().catch(() => ({}));
        alert(err.detail || 'Could not play this student');
        return;
    }
    const playData = await playResp.json();

    // Show now playing
    nowPlaying.style.display = 'block';
    nowPlayingName.textContent = data.typed_name;
    // Joined from whatever is present, the way the Reader does it, so a
    // student with no college does not read as a leading separator.
    const nowPlayingParts = [data.college, data.major, HONORS_LABELS[data.honors_level]];
    nowPlayingMeta.textContent = nowPlayingParts.filter(Boolean).join(' — ');

    // Highlight active row
    document.querySelectorAll('.student-row').forEach(row => row.classList.remove('active'));
    const activeRow = document.querySelector('.student-row[data-id="' + data.id + '"]');
    if (activeRow) {
        activeRow.classList.add('active');
        activeRow.classList.add('played');
    }

    // Play audio
    if (playData.audio_url) {
        audioPlayer.src = playData.audio_url;
        audioPlayer.play();
    }
});

syncBtn.addEventListener('click', async () => {
    syncBtn.disabled = true;
    syncBtn.textContent = 'Syncing...';
    try {
        // Sync the Form this session collects from, not whichever one the
        // environment happens to name.
        const url = currentSessionId
            ? `/admin/api/sync?s=${encodeURIComponent(currentSessionId)}`
            : '/admin/api/sync';
        const resp = await fetch(url, {method: 'POST'});
        const data = await resp.json();
        if (data.status === 'ok') {
            // A session that enrols from its form adds people the sync did not
            // have to create, so counting only new students called that "no new
            // responses" and skipped the redraw, leaving a list that looked
            // empty when it was not.
            const added = data.added_to_roster || 0;
            if (data.synced > 0) {
                syncBtn.textContent = `Synced ${data.synced} new`;
            } else if (added > 0) {
                syncBtn.textContent = `Added ${added} to roster`;
            } else {
                syncBtn.textContent = 'No new responses';
            }
            if ((data.synced > 0 || added > 0) && currentSessionId) {
                await loadStudents();
            }
        } else {
            syncBtn.textContent = 'Sync failed';
            // detail is what FastAPI puts an HTTPException's text in; message
            // is what the sync itself returns. Showing only one hid real errors.
            alert('Sync error: ' + (data.message || data.detail || `HTTP ${resp.status}`));
        }
    } catch (e) {
        syncBtn.textContent = 'Sync error';
    }
    setTimeout(() => {
        syncBtn.textContent = 'Sync Forms';
        syncBtn.disabled = false;
    }, 2000);
});

resetBtn.addEventListener('click', async () => {
    if (!currentSessionId) return;
    if (!confirm('Reset all played states for this session?')) return;

    await fetch('/admin/api/ceremony/reset?session_id=' + currentSessionId, {method: 'POST'});
    await loadStudents();
    nowPlaying.style.display = 'none';
    playNextBtn.disabled = false;
});

function describeImport(r) {
    const lines = [
        `Rows read: ${r.rows}`,
        `Added to the roster: ${r.added}, updated: ${r.updated}`,
        `Matched existing students: ${r.matched_existing}`,
    ];
    if (r.created_stubs.length > 0) {
        lines.push(`Created ${r.created_stubs.length} student(s) with no form submission (no recording): ${r.created_stubs.slice(0, 10).join(', ')}${r.created_stubs.length > 10 ? ', ...' : ''}`);
    }
    if (r.duplicates.length > 0) {
        lines.push(`Duplicate rows (the later row won): ${r.duplicates.map(d => `${d.row} repeats ${d.same_as_row}`).join('; ')}`);
    }
    if (r.rejected.length > 0) {
        lines.push(`Skipped ${r.rejected.length} row(s):`);
        for (const x of r.rejected.slice(0, 10)) lines.push(`  row ${x.row}: ${x.reason}`);
        if (r.rejected.length > 10) lines.push(`  and ${r.rejected.length - 10} more`);
    }
    return lines.join('\n');
}

importBtn.addEventListener('click', () => {
    if (currentSessionId) rosterFile.click();
});

rosterFile.addEventListener('change', async () => {
    const file = rosterFile.files[0];
    rosterFile.value = '';
    if (!file || !currentSessionId) return;

    importBtn.disabled = true;
    importBtn.textContent = 'Importing...';
    try {
        const body = new FormData();
        body.append('file', file);
        const resp = await fetch(`/admin/api/sessions/${currentSessionId}/roster/import`, {method: 'POST', body});
        const data = await resp.json();
        if (!resp.ok) {
            alert('Import failed: ' + (data.detail || 'Unknown error'));
        } else {
            alert(describeImport(data));
            await loadStudents();
        }
    } catch (e) {
        alert('Import error: ' + e.message);
    }
    importBtn.textContent = 'Import roster';
    importBtn.disabled = false;
});

clearRosterBtn.addEventListener('click', async () => {
    if (!currentSessionId) return;
    const count = students.length;
    if (!confirm(
        `Remove all ${count} student(s) from this session's roster?\n\n`
        + 'Their recordings and pronunciations are kept, so re-importing finds them again. '
        + 'Announcement clips are deleted and will need generating after the next import.'
    )) return;

    clearRosterBtn.disabled = true;
    const previous = clearRosterBtn.textContent;
    clearRosterBtn.textContent = 'Clearing...';
    try {
        const resp = await fetch(`/admin/api/sessions/${currentSessionId}/roster`, {method: 'DELETE'});
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            alert('Could not clear the roster: ' + (data.detail || 'Unknown error'));
        } else {
            await loadStudents();
        }
    } catch (e) {
        alert('Clear roster error: ' + e.message);
    }
    clearRosterBtn.textContent = previous;
    clearRosterBtn.disabled = false;
});

generateBtn.addEventListener('click', async () => {
    if (!currentSessionId) return;
    generateBtn.disabled = true;
    try {
        const resp = await fetch(`/admin/api/sessions/${currentSessionId}/announcements/generate`, {method: 'POST'});
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            alert('Could not start generation: ' + (err.detail || 'Unknown error'));
        }
    } catch (e) {
        alert('Generate error: ' + e.message);
    }
    await refreshAnnounceStatus();
});

init();
