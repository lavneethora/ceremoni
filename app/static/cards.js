const sessionSelect = document.getElementById('session-select');
const printBtn = document.getElementById('print-btn');
const status = document.getElementById('sheet-status');
const grid = document.getElementById('card-grid');
const undoBtn = document.getElementById('undo-print');
const forgetBtn = document.getElementById('forget-print');

const HONORS_LABELS = {honors: 'With honors', highest_honors: 'With highest honors'};

// Which cards have already been printed, per session, so that a second
// print run on the day can leave out the ones already cut out and handed
// off. Kept in this browser rather than in the database: it is one
// machine's record of what came out of one printer, and the dashboard
// machine on the day is the only one printing.
const PRINTED_KEY = 'ceremoni.printed.';

let cards = [];              // the payload, in the order the server sent it
let picked = new Set();      // student ids currently ticked
let printed = {};            // student id -> when it was printed
let undoable = null;         // what the last print changed, for the undo button

function printedKey() {
    return PRINTED_KEY + sessionSelect.value;
}

function loadPrinted() {
    printed = {};
    if (!sessionSelect.value) return;
    // Storage can be unavailable or cleared, in which case every card simply
    // looks new. That is the safe direction: it reprints rather than skipping.
    try {
        printed = JSON.parse(localStorage.getItem(printedKey()) || '{}') || {};
    } catch (e) {
        printed = {};
    }
}

function savePrinted() {
    try {
        localStorage.setItem(printedKey(), JSON.stringify(printed));
    } catch (e) {
        // Out of quota or blocked. The selection still works for this
        // sitting, so say so rather than failing the print.
        status.textContent = 'Printed, but this browser would not remember it.';
    }
}

async function init() {
    const resp = await fetch('/admin/api/events');
    const events = await resp.json();
    for (const event of events) {
        if (!event.active) continue;  // retired ceremonies stay out of the picker
        for (const session of event.sessions) {
            if (!session.roster) continue;
            const opt = document.createElement('option');
            opt.value = session.id;
            opt.textContent = event.name + ' — ' + session.label;
            sessionSelect.appendChild(opt);
        }
    }

    // Honour ?s= so the dashboard can link straight to a session's cards
    const wanted = new URLSearchParams(location.search).get('s');
    if (wanted && [...sessionSelect.options].some(o => o.value === wanted)) {
        sessionSelect.value = wanted;
    } else if (sessionSelect.options.length === 2) {
        sessionSelect.selectedIndex = 1;
    }
    if (sessionSelect.value) await load();
}

function shortTime(iso) {
    const when = new Date(iso);
    if (isNaN(when)) return 'printed';
    return 'printed ' + when.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
}

function makeCard(card) {
    // A label rather than a div, so a click anywhere on the card ticks it.
    // Hunting for a 16px box sixty times is how a student gets missed.
    const el = document.createElement('label');
    el.className = 'student-card-print' + (card.code ? '' : ' no-audio');
    el.dataset.studentId = card.student_id;

    const pick = document.createElement('input');
    pick.type = 'checkbox';
    pick.className = 'card-pick no-print';
    pick.checked = picked.has(card.student_id);
    pick.addEventListener('change', () => {
        if (pick.checked) picked.add(card.student_id);
        else picked.delete(card.student_id);
        el.classList.toggle('is-picked', pick.checked);
        updateStatus();
    });
    el.appendChild(pick);
    el.classList.toggle('is-picked', pick.checked);

    if (printed[card.student_id]) {
        const note = document.createElement('span');
        note.className = 'printed-note no-print';
        note.textContent = shortTime(printed[card.student_id]);
        el.appendChild(note);
    }

    const name = document.createElement('div');
    name.className = 'name';
    name.textContent = card.typed_name;
    el.appendChild(name);

    if (card.major) {
        const meta = document.createElement('div');
        meta.className = 'meta';
        meta.textContent = card.major;
        el.appendChild(meta);
    }

    // The announcer reads a card with no recording aloud, college included
    if (card.college) {
        const college = document.createElement('div');
        college.className = 'college';
        college.textContent = card.college;
        el.appendChild(college);
    }

    if (card.honors_level) {
        const honors = document.createElement('div');
        honors.className = 'honors';
        honors.textContent = HONORS_LABELS[card.honors_level] || '';
        el.appendChild(honors);
    }

    if (card.code) {
        const box = document.createElement('div');
        box.className = 'qr';
        const qr = qrcode(0, 'M');
        qr.addData(card.code);
        qr.make();
        const svg = new DOMParser().parseFromString(
            qr.createSvgTag({scalable: true, margin: 2}), 'image/svg+xml');
        box.appendChild(svg.documentElement);
        el.appendChild(box);
    } else {
        // No announcement for this student, so there is nothing to scan
        const note = document.createElement('div');
        note.className = 'read-aloud';
        note.textContent = 'No recording, read this name aloud';
        el.appendChild(note);
    }

    return el;
}

function render() {
    grid.replaceChildren(...cards.map(makeCard));
    forgetBtn.hidden = Object.keys(printed).length === 0;
    updateStatus();
}

function updateStatus() {
    const scannable = cards.filter(c => c.code).length;
    const waiting = cards.length - scannable;
    const parts = [`${cards.length} cards`, `${scannable} scannable`];
    if (waiting) parts.push(`${waiting} waiting on a recording`);
    parts.push(`${picked.size} ticked`);
    status.textContent = parts.join(', ');
}

// The four selections. "New" is the one for the day: scannable, and not
// already printed. A card with no recording yet is deliberately left out of
// it, because printing one now wastes the paper and risks the announcer
// reading a name aloud for a student who has audio by then. "All" picks
// those up at the end for whoever never submitted.
function pick(which) {
    picked = new Set(
        cards.filter(c => {
            if (which === 'none') return false;
            if (which === 'all') return true;
            if (which === 'scannable') return !!c.code;
            return c.code && !printed[c.student_id];
        }).map(c => c.student_id)
    );
    render();
}

async function load() {
    const sessionId = sessionSelect.value;
    grid.replaceChildren();
    undoBtn.hidden = true;
    undoable = null;
    cards = [];
    picked = new Set();
    if (!sessionId) {
        status.textContent = 'Pick a session.';
        forgetBtn.hidden = true;
        return;
    }

    status.textContent = 'Loading...';
    try {
        const resp = await fetch(`/admin/api/sessions/${sessionId}/cards`);
        const data = await resp.json();
        if (!resp.ok) {
            status.textContent = data.detail || 'Could not load the cards.';
            return;
        }
        if (sessionSelect.value !== sessionId) return;

        cards = data.cards;
        loadPrinted();
        pick('new');
    } catch (e) {
        status.textContent = 'Connection problem, try again.';
    }
}

printBtn.addEventListener('click', () => {
    if (!picked.size) {
        status.textContent = 'Nothing is ticked, so there is nothing to print.';
        return;
    }
    const ids = [...picked];
    window.print();

    // Marked after the dialog closes rather than before, but the dialog can
    // still have been cancelled and there is no way to tell from here. Hence
    // the undo button: one click puts these cards back to how they were.
    undoable = ids.map(id => [id, printed[id]]);
    const now = new Date().toISOString();
    for (const id of ids) printed[id] = now;
    savePrinted();
    render();
    undoBtn.hidden = false;
});

undoBtn.addEventListener('click', () => {
    if (!undoable) return;
    for (const [id, was] of undoable) {
        if (was) printed[id] = was;
        else delete printed[id];
    }
    undoable = null;
    undoBtn.hidden = true;
    savePrinted();
    render();
});

forgetBtn.addEventListener('click', () => {
    if (!confirm('Forget which cards have been printed for this session?')) return;
    printed = {};
    undoable = null;
    undoBtn.hidden = true;
    savePrinted();
    pick('new');
});

sessionSelect.addEventListener('change', load);
document.getElementById('pick-new').addEventListener('click', () => pick('new'));
document.getElementById('pick-scannable').addEventListener('click', () => pick('scannable'));
document.getElementById('pick-all').addEventListener('click', () => pick('all'));
document.getElementById('pick-none').addEventListener('click', () => pick('none'));

init();
