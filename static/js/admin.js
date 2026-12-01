/* DITC staff exam admin — wired to /api/admin/*.
   Separate token from the student portal (sessionStorage: ditc_admin_token),
   so a student session can never call these endpoints and vice versa.
   The answer key (correct_index) IS loaded here — staff only. */

(function () {
    'use strict';

    const TOKEN_KEY = 'ditc_admin_token';

    let staff = null;            // {id, name, email, role}
    let permissions = new Set(); // granted by the signed-in staff role
    let exams = [];              // dashboard rows
    let currentExam = null;      // exam being edited (null while creating)
    let editingQuestionId = null; // question being edited (null = adding)
    let timetableSlots = [];      // weekly class meetings
    let timetableCourses = [];    // course picker
    let timetableHalls = [];      // lecture-hall register
    let invigilations = [];       // exam invigilation roster
    let invigilationExams = [];
    let invigilationStaff = [];
    let invigilationHalls = [];

    /* ---------- tiny helpers (self-contained: site.js is not loaded here) ---------- */
    function escapeHtml(str) {
        return String(str)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    function showToast(message, type) {
        const container = document.getElementById('toastContainer');
        if (!container) return;
        const toast = document.createElement('div');
        toast.className = 'toast' + (type ? ' toast-' + type : '');
        toast.textContent = message;
        container.appendChild(toast);
        setTimeout(() => toast.remove(), 4500);
    }

    /* Non-blocking confirmation.
       window.confirm() stops the page's main thread until the dialog is
       dismissed, so repeated destructive actions could look like the portal
       had frozen. Ask through an in-page dialog instead. */
    function confirmDialog(message, confirmLabel, danger) {
        return new Promise((resolve) => {
            const overlay = document.createElement('div');
            overlay.className = 'admin-confirm-overlay';
            overlay.innerHTML = `
                <div class="admin-confirm" role="alertdialog" aria-modal="true"
                     aria-labelledby="adminConfirmText">
                    <p class="admin-confirm-text" id="adminConfirmText"></p>
                    <div class="admin-confirm-actions">
                        <button type="button" class="admin-btn" data-confirm="cancel">Cancel</button>
                        <button type="button" class="admin-btn ${danger ? 'admin-btn-danger-solid' : 'admin-btn-primary'}"
                                data-confirm="ok"></button>
                    </div>
                </div>`;
            overlay.querySelector('.admin-confirm-text').textContent = message;
            const okBtn = overlay.querySelector('[data-confirm="ok"]');
            const cancelBtn = overlay.querySelector('[data-confirm="cancel"]');
            okBtn.textContent = confirmLabel || 'Confirm';

            const previousFocus = document.activeElement;
            let done = false;
            const close = (result) => {
                if (done) return;
                done = true;
                document.removeEventListener('keydown', onKey, true);
                overlay.remove();
                if (previousFocus && typeof previousFocus.focus === 'function') previousFocus.focus();
                resolve(result);
            };
            function onKey(e) {
                if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(false); }
                else if (e.key === 'Tab') {
                    e.preventDefault();
                    (document.activeElement === okBtn ? cancelBtn : okBtn).focus();
                }
            }
            overlay.addEventListener('click', (e) => {
                const btn = e.target.closest('[data-confirm]');
                if (btn) close(btn.dataset.confirm === 'ok');
                else if (e.target === overlay) close(false);
            });
            document.addEventListener('keydown', onKey, true);
            document.body.appendChild(overlay);
            okBtn.focus();
        });
    }

    async function adminApi(path, method, data) {
        const options = {
            method: method || 'GET',
            headers: { 'Content-Type': 'application/json' }
        };
        const token = sessionStorage.getItem(TOKEN_KEY);
        if (token) options.headers['Authorization'] = 'Bearer ' + token;
        if (data) options.body = JSON.stringify(data);

        const res = await fetch(path, options);
        let payload = null;
        try { payload = await res.json(); } catch (e) { /* non-JSON response */ }
        return { ok: res.ok, status: res.status, data: payload };
    }

    const $ = (id) => document.getElementById(id);
    const VIEW_IDS = ['loginView', 'resetView', 'overviewView', 'studentsView',
                      'admissionsView', 'attendanceView', 'marksView', 'coursesView',
                      'timetableView', 'invigilationView',
                      'feesView', 'examsView', 'contentView', 'editorView'];
    const NAV_FOR_VIEW = {
        overviewView: 'overview',
        studentsView: 'students',
        admissionsView: 'admissions',
        attendanceView: 'attendance',
        marksView: 'marks',
        coursesView: 'courses',
        timetableView: 'timetable',
        invigilationView: 'invigilation',
        feesView: 'fees',
        examsView: 'exams',
        editorView: 'exams',
        contentView: 'content'
    };

    const VIEW_PERMISSION = {
        studentsView: 'students:view',
        admissionsView: 'admissions:view',
        attendanceView: 'attendance:view',
        marksView: 'grades:view',
        coursesView: 'courses:view',
        timetableView: 'timetable:view',
        invigilationView: 'invigilation:view',
        feesView: 'fees:view',
        examsView: 'exams:view',
        editorView: 'exams:manage',
        contentView: 'content:manage'
    };

    // Keep the sidebar link in step with the visible screen.
    function syncNav(viewId) {
        const active = NAV_FOR_VIEW[viewId];
        document.querySelectorAll('[data-nav]').forEach((btn) => {
            const on = btn.dataset.nav === active;
            btn.classList.toggle('is-active', on);
            if (on) btn.setAttribute('aria-current', 'page');
            else btn.removeAttribute('aria-current');
        });
    }

    function showView(id) {
        const needed = VIEW_PERMISSION[id];
        if (needed && !can(needed)) {
            showToast('Your role does not allow that section.', 'error');
            return;
        }
        VIEW_IDS.forEach((v) => {
            const el = $(v);
            if (el) el.hidden = (v !== id);
        });
        const signedIn = id !== 'loginView' && id !== 'resetView';
        $('portalShell').hidden = !signedIn;
        if (signedIn) syncNav(id);
        window.scrollTo(0, 0);
    }

    function messageOf(res, fallback) {
        return (res.data && res.data.message) || fallback;
    }

    // Session died (expired / revoked): drop the token and show login.
    function sessionExpired() {
        sessionStorage.removeItem(TOKEN_KEY);
        setStaff(null);
        resetNewsForm();
        resetEventForm();
        ['studentFormCard', 'feeFormCard', 'paymentCard', 'hallFormCard',
         'slotFormCard', 'invigilationFormCard'].forEach((id) => {
            const card = $(id);
            if (card) card.hidden = true;
        });
        const gradeForm = $('gradeForm');
        if (gradeForm) gradeForm.hidden = true;
        showView('loginView');
    }

    /* ---------- boot ---------- */
    async function boot() {
        if (sessionStorage.getItem(TOKEN_KEY)) {
            const res = await adminApi('/api/admin/me');
            if (res.ok) {
                setStaff(res.data.staff);
                showOverview();
                return;
            }
            sessionExpired();
        } else {
            showView('loginView');
        }
    }

    /* ---------- login / logout ---------- */
    $('loginForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const email = $('adminEmail').value.trim();
        const password = $('adminPassword').value;
        if (!email || !password) {
            showToast('Please enter your email and password.', 'error');
            return;
        }
        const res = await adminApi('/api/admin/login', 'POST', { email, password });
        if (!res.ok) {
            showToast(messageOf(res, 'Invalid email or password.'), 'error');
            return;
        }
        sessionStorage.setItem(TOKEN_KEY, res.data.token);
        setStaff(res.data.staff);
        $('loginForm').reset();
        showToast('Welcome, ' + staff.name + '.', 'success');
        showOverview();
    });

    $('logoutBtn').addEventListener('click', async () => {
        await adminApi('/api/admin/logout', 'POST');
        sessionExpired();
        showToast('You have been signed out.', 'success');
    });

    /* ---------- forgot / reset password (staff) ---------- */
    $('adminForgotLink').addEventListener('click', (e) => {
        e.preventDefault();
        $('adminResetForm').reset();
        showView('resetView');
    });
    $('resetBackLogin').addEventListener('click', (e) => {
        e.preventDefault();
        showView('loginView');
    });

    $('adminResetForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const email = $('resetStaffEmail').value.trim();
        const name = $('resetStaffName').value.trim();
        const password = $('resetStaffPassword').value;
        const confirm = $('resetStaffConfirm').value;
        if (!email || !name || !password || !confirm) {
            showToast('Please fill in all fields.', 'error');
            return;
        }
        if (password.length < 6) {
            showToast('Password must be at least 6 characters.', 'error');
            return;
        }
        if (password !== confirm) {
            showToast('Passwords do not match.', 'error');
            return;
        }
        const btn = $('adminResetBtn');
        const original = btn.textContent;
        btn.textContent = 'Resetting...';
        btn.disabled = true;
        const res = await adminApi('/api/admin/reset-password', 'POST', {
            email: email, name: name,
            password: password, confirm_password: confirm
        });
        btn.textContent = original;
        btn.disabled = false;
        if (!res.ok) {
            showToast(messageOf(res, 'Could not reset the password.'), 'error');
            return;
        }
        // The server invalidated any existing staff session for this account.
        sessionStorage.removeItem(TOKEN_KEY);
        setStaff(null);
        showToast('Password reset! Sign in with your new password.', 'success');
        $('adminResetForm').reset();
        showView('loginView');
    });

    /* ---------- staff dashboard ---------- */
    const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                    'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

    function setText(id, value) {
        const el = $(id);
        if (el) el.textContent = value;
    }

    function can(permission) {
        return !permission || permissions.has(permission);
    }

    // Hide every control this role cannot use. Navigation items and write
    // buttons carry data-permission in the page; action buttons rendered into
    // tables are gated with can() where they are built. The server enforces
    // the same rules on every request, so hiding is only a usability nicety.
    function applyPermissionUi() {
        document.querySelectorAll('[data-permission]').forEach((el) => {
            const allowed = can(el.dataset.permission);
            el.hidden = !allowed;
            if (!allowed) el.classList.remove('is-active');
        });
    }

    function setStaff(next) {
        staff = next || null;
        permissions = new Set((staff && staff.permissions) || []);
        applyPermissionUi();
        setStaffWho();
    }

    function setStaffWho() {
        setText('staffWho', staff ? staff.name + ' · ' + staff.role : '');
    }

    function formatDate(value) {
        if (!value) return '—';
        const d = new Date(value);
        if (isNaN(d.getTime())) return String(value).slice(0, 10);
        return d.getDate() + ' ' + MONTHS[d.getMonth()] + ' ' + d.getFullYear();
    }

    function timeAgo(value) {
        const then = new Date(value);
        if (isNaN(then.getTime())) return '';
        const mins = Math.round((Date.now() - then.getTime()) / 60000);
        if (mins < 1) return 'just now';
        if (mins < 60) return mins + 'm ago';
        const hours = Math.round(mins / 60);
        if (hours < 24) return hours + 'h ago';
        const days = Math.round(hours / 24);
        if (days < 7) return days + 'd ago';
        return formatDate(value);
    }

    function barsHtml(rows) {
        const max = Math.max(1, ...rows.map((r) => r.value));
        return rows.map((r) => `
            <div class="admin-bar-row">
                <span class="admin-bar-label">${escapeHtml(r.label)}</span>
                <span class="admin-bar-track"><span class="admin-bar-fill ${r.className || ''}" style="width:${Math.round((r.value / max) * 100)}%"></span></span>
                <span class="admin-bar-value">${escapeHtml(r.display == null ? r.value : r.display)}</span>
            </div>`).join('');
    }

    function renderGreeting() {
        const now = new Date();
        const hour = now.getHours();
        const part = hour < 12 ? 'morning' : (hour < 17 ? 'afternoon' : 'evening');
        setText('dashGreeting', 'Good ' + part + ', ' + (staff ? staff.name : 'there') +
            '. Here is how the college is doing today.');
        setText('dashDate', now.toLocaleDateString('en-GB', {
            weekday: 'long', day: 'numeric', month: 'long', year: 'numeric'
        }));
    }

    function renderDashboard(data) {
        const students = data.students || {};
        const exams = data.exams || {};
        const results = data.results || {};
        const content = data.content || {};
        const inbox = data.inbox || {};

        setText('statStudents', students.total || 0);
        setText('statStudentsNote',
            (students.active || 0) + ' active · ' +
            (students.new_this_month || 0) + ' new this month');
        setText('statExams', exams.total || 0);
        setText('statExamsNote',
            (exams.available || 0) + ' open · ' +
            (exams.scheduled || 0) + ' scheduled · ' +
            (exams.questions || 0) + ' questions');
        setText('statSubmissions', results.submissions || 0);
        setText('statSubmissionsNote', results.submissions
            ? 'Graded automatically on the server'
            : 'No attempts yet');
        setText('statAverage', results.average == null ? '—' : results.average + '%');
        setText('statAverageNote', results.submissions
            ? 'Average across all submissions'
            : 'Waiting for the first exam');

        setText('statPassRate', results.pass_rate == null ? '—' : results.pass_rate + '%');
        setText('statPassRateNote', results.submissions
            ? (results.passed || 0) + ' of ' + results.submissions + ' at 70% or above'
            : 'No results yet');
        setText('statApplications', inbox.applications || 0);
        setText('statApplicationsNote',
            (inbox.applications_this_month || 0) + ' this month');
        setText('statBookings', inbox.bookings || 0);
        setText('statBookingsNote', (inbox.seats || 0) + ' seat(s) reserved');
        setText('statMessages', inbox.messages || 0);
        setText('statMessagesNote', (inbox.messages_this_month || 0) + ' this month');

        const distribution = results.distribution || [];
        if (results.submissions) {
            setText('distNote', results.submissions + ' submission(s)');
            $('scoreBars').innerHTML = barsHtml(distribution.map((d) => ({
                label: d.label, value: d.count
            })));
        } else {
            setText('distNote', 'No submissions yet');
            $('scoreBars').innerHTML =
                '<p class="admin-empty">Scores appear here once students sit an exam.</p>';
        }

        const programmes = students.by_programme || [];
        if (programmes.length) {
            setText('programmeNote', (students.total || 0) + ' student(s)');
            $('programmeBars').innerHTML = barsHtml(programmes.map((p) => ({
                label: p.programme, value: p.count, className: 'is-alt'
            })));
        } else {
            setText('programmeNote', 'No students yet');
            $('programmeBars').innerHTML =
                '<p class="admin-empty">Student sign-ups will appear here.</p>';
        }

        const upcoming = exams.upcoming || [];
        $('upcomingEmpty').hidden = upcoming.length > 0;
        $('upcomingExams').innerHTML = upcoming.map((ex) => `
            <li class="admin-list-item">
                <div>
                    <div class="admin-list-title">${escapeHtml(ex.title)}</div>
                    <div class="admin-list-meta">${escapeHtml(ex.course_code)} · ${escapeHtml(formatDate(ex.exam_date))} · ${escapeHtml(ex.exam_time)} · ${ex.question_count} question(s)</div>
                </div>
                <span class="admin-badge admin-badge-${escapeHtml(ex.status)}">${escapeHtml(ex.status)}</span>
            </li>`).join('');

        const activity = data.activity || [];
        $('activityEmpty').hidden = activity.length > 0;
        $('activityFeed').innerHTML = activity.map((item) => `
            <li class="admin-feed-item">
                <span class="admin-feed-dot ${escapeHtml(item.kind)}" aria-hidden="true"></span>
                <div>
                    <div class="admin-list-title">${escapeHtml(item.title)}</div>
                    <div class="admin-list-meta">${escapeHtml(item.detail || '')}</div>
                </div>
                <span class="admin-feed-time">${escapeHtml(timeAgo(item.at))}</span>
            </li>`).join('');

        const recent = results.recent || [];
        $('recentEmpty').hidden = recent.length > 0;
        $('recentTable').hidden = recent.length === 0;
        $('recentSubmissions').innerHTML = recent.map((row) => {
            const passed = row.percentage >= 70;
            return `
            <tr>
                <td>
                    <div class="admin-cell-strong">${escapeHtml(row.student_name)}</div>
                    <div class="admin-cell-sub">${escapeHtml(row.student_id)}</div>
                </td>
                <td>
                    <div class="admin-cell-strong">${escapeHtml(row.exam_title)}</div>
                    <div class="admin-cell-sub">${escapeHtml(row.course_code)}</div>
                </td>
                <td>${escapeHtml(row.percentage)}% <span class="admin-cell-sub">(${escapeHtml(row.score)}/${escapeHtml(row.total)})</span></td>
                <td><span class="admin-badge ${passed ? 'admin-badge-pass' : 'admin-badge-fail'}">${passed ? 'pass' : 'below 70%'}</span></td>
                <td>${escapeHtml(formatDate(row.submitted_at))}</td>
            </tr>`;
        }).join('');

        setText('examStatusNote', (exams.total || 0) + ' exam(s)');
        $('examStatusList').innerHTML = ['available', 'scheduled', 'completed'].map((status) => `
            <li class="admin-bar-row">
                <span class="admin-bar-label">${status.charAt(0).toUpperCase() + status.slice(1)}</span>
                <span class="admin-bar-track"><span class="admin-bar-fill status-${status}" style="width:${Math.round(((exams[status] || 0) / Math.max(1, exams.total || 0)) * 100)}%"></span></span>
                <span class="admin-bar-value">${exams[status] || 0}</span>
            </li>`).join('');

        $('contentSummary').innerHTML = [
            ['News published', content.news_published || 0],
            ['News drafts', content.news_draft || 0],
            ['Events published', content.events_published || 0],
            ['Upcoming events', content.events_upcoming || 0]
        ].map(([label, value]) => `
            <li class="admin-list-item">
                <span class="admin-list-title">${escapeHtml(label)}</span>
                <strong class="admin-summary-value">${value}</strong>
            </li>`).join('');
    }

    async function loadDashboard() {
        $('dashLoading').hidden = false;
        $('dashLoading').textContent = 'Loading dashboard…';
        const res = await adminApi('/api/admin/dashboard');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            $('dashLoading').textContent = 'The dashboard could not be loaded. Try Refresh.';
            showToast(messageOf(res, 'Could not load the dashboard.'), 'error');
            return;
        }
        $('dashLoading').hidden = true;
        renderDashboard(res.data);
    }

    async function showOverview() {
        setStaffWho();
        renderGreeting();
        showView('overviewView');
        await loadDashboard();
    }

    async function showExams() {
        setStaffWho();
        showView('examsView');
        await loadExams();
    }

    $('refreshDashBtn').addEventListener('click', loadDashboard);
    $('dashNewExamBtn').addEventListener('click', () => openEditor(null));
    $('dashViewExamsBtn').addEventListener('click', showExams);
    $('dashContentBtn').addEventListener('click', showContent);

    async function loadExams() {
        const res = await adminApi('/api/admin/exams');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load exams.'), 'error');
            return;
        }
        exams = res.data.exams || [];
        renderExams();
    }

    function renderExams() {
        const body = $('examsBody');
        $('examsEmpty').hidden = exams.length > 0;
        $('examsTable').hidden = exams.length === 0;
        body.innerHTML = exams.map((ex) => `
            <tr>
                <td>${escapeHtml(ex.course_code)}</td>
                <td class="admin-title-cell">${escapeHtml(ex.title)}</td>
                <td>${escapeHtml(ex.exam_date)}</td>
                <td>${escapeHtml(ex.exam_time)}</td>
                <td>${escapeHtml(ex.duration_min)}</td>
                <td><span class="admin-badge admin-badge-${escapeHtml(ex.status)}">${escapeHtml(ex.status)}</span></td>
                <td>${ex.question_count}</td>
                <td>${ex.submission_count}</td>
                <td>${ex.avg_score == null ? '—' : escapeHtml(ex.avg_score) + '%'}</td>
                <td>
                    <div class="admin-actions">
                        ${can('exams:manage') ? `
                        <button type="button" class="admin-btn admin-btn-sm" data-action="edit" data-id="${ex.id}">Edit</button>
                        <button type="button" class="admin-btn admin-btn-sm admin-btn-danger" data-action="delete" data-id="${ex.id}">Delete</button>` : '<span class="admin-cell-sub">—</span>'}
                    </div>
                </td>
            </tr>`).join('');
    }

    $('examsBody').addEventListener('click', async (e) => {
        const btn = e.target.closest('button[data-action]');
        if (!btn) return;
        const id = parseInt(btn.dataset.id, 10);
        if (btn.dataset.action === 'edit') {
            const exam = exams.find((x) => x.id === id);
            if (exam) openEditor(exam);
        } else if (btn.dataset.action === 'delete') {
            const exam = exams.find((x) => x.id === id);
            if (!exam) return;
            if (!(await confirmDialog(`Delete "${exam.title}"? Its questions and student submissions will be removed too.`, 'Delete exam', true))) return;
            const res = await adminApi('/api/admin/exams/' + id, 'DELETE');
            if (res.status === 401) { sessionExpired(); return; }
            if (!res.ok) {
                showToast(messageOf(res, 'Could not delete the exam.'), 'error');
                return;
            }
            showToast('Exam deleted.', 'success');
            loadExams();
        }
    });

    $('newExamBtn').addEventListener('click', () => openEditor(null));

    /* ---------- exam editor ---------- */
    async function openEditor(exam) {
        currentExam = exam;
        editingQuestionId = null;
        resetQuestionForm();
        $('editorHeading').textContent = exam ? 'Edit exam — ' + exam.title : 'New exam';
        $('examCourse').value = exam ? exam.course_code : '';
        $('examTitle').value = exam ? exam.title : '';
        $('examDate').value = exam ? exam.exam_date : '';
        $('examTime').value = exam ? exam.exam_time : '';
        $('examDuration').value = exam ? exam.duration_min : 60;
        $('examStatus').value = exam ? exam.status : 'available';
        $('saveExamBtn').textContent = exam ? 'Save changes' : 'Create exam';
        $('createHint').hidden = !!exam;
        $('questionsCard').hidden = !exam;
        showView('editorView');
        if (exam) await loadQuestions(exam.id);
    }

    async function loadQuestions(examId) {
        const res = await adminApi('/api/admin/exams/' + examId);
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load questions.'), 'error');
            return;
        }
        currentExam = res.data.exam;
        renderQuestions(currentExam.questions || []);
    }

    function renderQuestions(questions) {
        $('questionCount').textContent = questions.length + ' question(s)';
        $('questionsEmpty').hidden = questions.length > 0;
        $('questionsList').innerHTML = questions.map((q) => `
            <li class="admin-q-item">
                <div class="admin-q-body">
                    <div class="admin-q-text">${escapeHtml(q.question)}</div>
                    <ul class="admin-q-options">
                        ${q.options.map((opt, i) => `
                            <li class="${i === q.correct_index ? 'is-correct' : ''}">
                                ${i === q.correct_index ? '✓ ' : ''}${escapeHtml(opt)}
                            </li>`).join('')}
                    </ul>
                </div>
                <div class="admin-q-actions">
                    <button type="button" class="admin-btn admin-btn-sm" data-q-action="edit" data-qid="${q.id}">Edit</button>
                    <button type="button" class="admin-btn admin-btn-sm admin-btn-danger" data-q-action="delete" data-qid="${q.id}">Delete</button>
                </div>
            </li>`).join('');
    }

    $('examForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const payload = {
            course_code: $('examCourse').value.trim(),
            title: $('examTitle').value.trim(),
            exam_date: $('examDate').value,
            exam_time: $('examTime').value.trim(),
            duration_min: $('examDuration').value,
            status: $('examStatus').value
        };
        if (!payload.course_code || !payload.title || !payload.exam_date || !payload.exam_time) {
            showToast('Please fill in all exam fields.', 'error');
            return;
        }

        let res;
        if (currentExam) {
            res = await adminApi('/api/admin/exams/' + currentExam.id, 'PUT', payload);
        } else {
            res = await adminApi('/api/admin/exams', 'POST', payload);
        }
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the exam.'), 'error');
            return;
        }

        const saved = res.data.exam;
        showToast(currentExam ? 'Exam updated.' : 'Exam created — now add its questions.', 'success');
        // First save switches the view into edit mode so questions unlock.
        if (!currentExam) {
            currentExam = saved;
            $('editorHeading').textContent = 'Edit exam — ' + saved.title;
            $('saveExamBtn').textContent = 'Save changes';
            $('createHint').hidden = true;
            $('questionsCard').hidden = false;
            renderQuestions([]);
        } else {
            currentExam = saved;
            $('editorHeading').textContent = 'Edit exam — ' + saved.title;
        }
    });

    $('backBtn').addEventListener('click', showExams);

    /* ---------- questions ---------- */
    function resetQuestionForm() {
        editingQuestionId = null;
        $('questionForm').reset();
        $('opt0').checked = true;
        $('saveQuestionBtn').textContent = 'Add question';
        $('cancelQuestionBtn').hidden = true;
    }

    $('questionsList').addEventListener('click', async (e) => {
        const btn = e.target.closest('button[data-q-action]');
        if (!btn || !currentExam) return;
        const qid = parseInt(btn.dataset.qid, 10);
        const question = (currentExam.questions || []).find((q) => q.id === qid);
        if (!question) return;

        if (btn.dataset.qAction === 'edit') {
            editingQuestionId = qid;
            $('qText').value = question.question;
            question.options.forEach((opt, i) => {
                const input = $('opt' + i + 'Text');
                if (input) input.value = opt;
            });
            const radio = $('opt' + question.correct_index);
            if (radio) radio.checked = true;
            $('saveQuestionBtn').textContent = 'Update question';
            $('cancelQuestionBtn').hidden = false;
            $('qText').focus();
        } else if (btn.dataset.qAction === 'delete') {
            if (!(await confirmDialog('Delete this question?', 'Delete question', true))) return;
            const res = await adminApi(
                `/api/admin/exams/${currentExam.id}/questions/${qid}`, 'DELETE');
            if (res.status === 401) { sessionExpired(); return; }
            if (!res.ok) {
                showToast(messageOf(res, 'Could not delete the question.'), 'error');
                return;
            }
            if (editingQuestionId === qid) resetQuestionForm();
            showToast('Question deleted.', 'success');
            loadQuestions(currentExam.id);
        }
    });

    $('questionForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        if (!currentExam) return;

        const options = [0, 1, 2, 3].map((i) => $('opt' + i + 'Text').value.trim());
        const checked = document.querySelector('input[name="correctOption"]:checked');
        const payload = {
            question: $('qText').value.trim(),
            options: options,
            correct_index: checked ? parseInt(checked.value, 10) : 0
        };
        if (!payload.question) {
            showToast('Please enter the question text.', 'error');
            return;
        }
        if (options.some((o) => !o)) {
            showToast('Please fill in all four options.', 'error');
            return;
        }

        let res;
        if (editingQuestionId) {
            res = await adminApi(
                `/api/admin/exams/${currentExam.id}/questions/${editingQuestionId}`,
                'PUT', payload);
        } else {
            res = await adminApi(
                `/api/admin/exams/${currentExam.id}/questions`, 'POST', payload);
        }
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the question.'), 'error');
            return;
        }

        showToast(editingQuestionId ? 'Question updated.' : 'Question added.', 'success');
        resetQuestionForm();
        loadQuestions(currentExam.id);
    });

    $('cancelQuestionBtn').addEventListener('click', resetQuestionForm);

    /* ---------- news & events ---------- */
    let newsItems = [];
    let eventItems = [];

    async function showContent() {
        setStaffWho();
        showView('contentView');
        await Promise.all([loadNews(), loadEvents()]);
    }

    /* ----- news ----- */
    async function loadNews() {
        const res = await adminApi('/api/admin/news');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load news.'), 'error');
            return;
        }
        newsItems = res.data.news || [];
        renderNewsRows();
    }

    function renderNewsRows() {
        $('newsEmpty').hidden = newsItems.length > 0;
        $('newsTable').hidden = newsItems.length === 0;
        $('newsBodyRows').innerHTML = newsItems.map((n) => `
            <tr>
                <td class="admin-title-cell">${escapeHtml(n.title)}</td>
                <td><span class="admin-badge admin-badge-${escapeHtml(n.status)}">${escapeHtml(n.status)}</span></td>
                <td>${escapeHtml(String(n.created_at).slice(0, 10))}</td>
                <td>
                    <div class="admin-actions">
                        <button type="button" class="admin-btn admin-btn-sm" data-news-action="edit" data-id="${n.id}">Edit</button>
                        <button type="button" class="admin-btn admin-btn-sm admin-btn-danger" data-news-action="delete" data-id="${n.id}">Delete</button>
                    </div>
                </td>
            </tr>`).join('');
    }

    $('newsBodyRows').addEventListener('click', async (e) => {
        const btn = e.target.closest('button[data-news-action]');
        if (!btn) return;
        const id = parseInt(btn.dataset.id, 10);
        if (btn.dataset.newsAction === 'edit') {
            const item = newsItems.find((n) => n.id === id);
            if (!item) return;
            $('newsId').value = item.id;
            $('newsTitle').value = item.title;
            $('newsBody').value = item.body;
            $('newsImage').value = item.image || '';
            $('newsStatus').value = item.status;
            $('saveNewsBtn').textContent = 'Save changes';
            $('newsForm').hidden = false;
            $('newsTitle').focus();
        } else if (btn.dataset.newsAction === 'delete') {
            const item = newsItems.find((n) => n.id === id);
            if (!item) return;
            if (!(await confirmDialog(`Delete the news post "${item.title}"?`, 'Delete post', true))) return;
            const res = await adminApi('/api/admin/news/' + id, 'DELETE');
            if (res.status === 401) { sessionExpired(); return; }
            if (!res.ok) {
                showToast(messageOf(res, 'Could not delete the post.'), 'error');
                return;
            }
            showToast('News post deleted.', 'success');
            loadNews();
        }
    });

    function resetNewsForm() {
        $('newsForm').reset();
        $('newsId').value = '';
        $('saveNewsBtn').textContent = 'Save post';
        $('newsForm').hidden = true;
    }

    $('newNewsBtn').addEventListener('click', () => {
        resetNewsForm();
        $('newsForm').hidden = false;
        $('newsTitle').focus();
    });
    $('cancelNewsBtn').addEventListener('click', resetNewsForm);

    $('newsForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const payload = {
            title: $('newsTitle').value.trim(),
            body: $('newsBody').value.trim(),
            image: $('newsImage').value.trim(),
            status: $('newsStatus').value
        };
        if (!payload.title || !payload.body) {
            showToast('Please fill in the title and body.', 'error');
            return;
        }
        const id = $('newsId').value;
        const res = id
            ? await adminApi('/api/admin/news/' + id, 'PUT', payload)
            : await adminApi('/api/admin/news', 'POST', payload);
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the post.'), 'error');
            return;
        }
        showToast(id ? 'News post updated.' : 'News post created.', 'success');
        resetNewsForm();
        loadNews();
    });

    /* ----- events ----- */
    async function loadEvents() {
        const res = await adminApi('/api/admin/events');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load events.'), 'error');
            return;
        }
        eventItems = res.data.events || [];
        renderEventRows();
    }

    function renderEventRows() {
        $('eventsEmpty').hidden = eventItems.length > 0;
        $('eventsTable').hidden = eventItems.length === 0;
        $('eventsBodyRows').innerHTML = eventItems.map((ev) => `
            <tr>
                <td class="admin-title-cell">${escapeHtml(ev.title)}</td>
                <td>${escapeHtml(ev.event_date)}</td>
                <td>${escapeHtml(ev.location || '—')}</td>
                <td><span class="admin-badge admin-badge-${escapeHtml(ev.status)}">${escapeHtml(ev.status)}</span></td>
                <td>
                    <div class="admin-actions">
                        <button type="button" class="admin-btn admin-btn-sm" data-event-action="edit" data-id="${ev.id}">Edit</button>
                        <button type="button" class="admin-btn admin-btn-sm admin-btn-danger" data-event-action="delete" data-id="${ev.id}">Delete</button>
                    </div>
                </td>
            </tr>`).join('');
    }

    $('eventsBodyRows').addEventListener('click', async (e) => {
        const btn = e.target.closest('button[data-event-action]');
        if (!btn) return;
        const id = parseInt(btn.dataset.id, 10);
        if (btn.dataset.eventAction === 'edit') {
            const item = eventItems.find((ev) => ev.id === id);
            if (!item) return;
            $('eventId').value = item.id;
            $('eventTitle').value = item.title;
            $('eventDate').value = item.event_date;
            $('eventTime').value = item.event_time || '';
            $('eventLocation').value = item.location || '';
            $('eventDescription').value = item.description || '';
            $('eventImage').value = item.image || '';
            $('eventStatus').value = item.status;
            $('saveEventBtn').textContent = 'Save changes';
            $('eventForm').hidden = false;
            $('eventTitle').focus();
        } else if (btn.dataset.eventAction === 'delete') {
            const item = eventItems.find((ev) => ev.id === id);
            if (!item) return;
            if (!(await confirmDialog(`Delete the event "${item.title}"?`, 'Delete event', true))) return;
            const res = await adminApi('/api/admin/events/' + id, 'DELETE');
            if (res.status === 401) { sessionExpired(); return; }
            if (!res.ok) {
                showToast(messageOf(res, 'Could not delete the event.'), 'error');
                return;
            }
            showToast('Event deleted.', 'success');
            loadEvents();
        }
    });

    function resetEventForm() {
        $('eventForm').reset();
        $('eventId').value = '';
        $('saveEventBtn').textContent = 'Save event';
        $('eventForm').hidden = true;
    }

    $('newEventBtn').addEventListener('click', () => {
        resetEventForm();
        $('eventForm').hidden = false;
        $('eventTitle').focus();
    });
    $('cancelEventBtn').addEventListener('click', resetEventForm);

    $('eventForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const payload = {
            title: $('eventTitle').value.trim(),
            event_date: $('eventDate').value,
            event_time: $('eventTime').value.trim(),
            location: $('eventLocation').value.trim(),
            description: $('eventDescription').value.trim(),
            image: $('eventImage').value.trim(),
            status: $('eventStatus').value
        };
        if (!payload.title || !payload.event_date) {
            showToast('Please fill in the title and date.', 'error');
            return;
        }
        const id = $('eventId').value;
        const res = id
            ? await adminApi('/api/admin/events/' + id, 'PUT', payload)
            : await adminApi('/api/admin/events', 'POST', payload);
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the event.'), 'error');
            return;
        }
        showToast(id ? 'Event updated.' : 'Event created.', 'success');
        resetEventForm();
        loadEvents();
    });

    /* ---------- management modules: students, admissions, attendance,
       marks & reports, fees & payments ---------- */
    let studentItems = [];
    let applicationItems = [];
    let gradeItems = [];
    let feeInvoiceItems = [];
    let attendanceRoster = [];
    let rosterCourse = '';
    let rosterDate = '';
    let lastReport = null;

    function money(value) {
        return 'KES ' + Number(value || 0).toLocaleString('en-KE', {
            minimumFractionDigits: 2, maximumFractionDigits: 2
        });
    }

    function todayISO() {
        const d = new Date();
        return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, '0'),
                String(d.getDate()).padStart(2, '0')].join('-');
    }

    function statusClass(value) {
        return String(value || '').toLowerCase().replace(/[^a-z]/g, '');
    }

    async function loadStudents() {
        const res = await adminApi('/api/admin/students');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load students.'), 'error');
            return;
        }
        studentItems = res.data.students || [];
        fillStudentPickers();
        renderStudents();
    }

    function fillStudentPickers() {
        const options = studentItems.map((s) =>
            `<option value="${escapeHtml(s.student_id)}">${escapeHtml(s.name)} — ${escapeHtml(s.student_id)}</option>`
        ).join('');
        [['marksStudent', 'Choose a student'], ['feeStudent', 'All students']].forEach(([id, blank]) => {
            const select = $(id);
            if (!select) return;
            const current = select.value;
            select.innerHTML = `<option value="">${blank}</option>` + options;
            if (current) select.value = current;
        });
    }

    function renderStudents() {
        const q = ($('studentSearch') ? $('studentSearch').value : '').trim().toLowerCase();
        const programme = $('studentProgrammeFilter') ? $('studentProgrammeFilter').value : '';
        const status = $('studentStatusFilter') ? $('studentStatusFilter').value : '';
        const rows = studentItems.filter((s) => {
            const haystack = (s.name + ' ' + s.email + ' ' + s.student_id).toLowerCase();
            return (!q || haystack.indexOf(q) !== -1)
                && (!programme || s.programme === programme)
                && (!status || s.status === status);
        });
        setText('studentCount', rows.length + ' of ' + studentItems.length + ' student(s)');
        $('studentsEmpty').hidden = rows.length > 0;
        $('studentsTable').hidden = rows.length === 0;
        $('studentsBody').innerHTML = rows.map((s) => `
            <tr>
                <td>
                    <div class="admin-cell-strong">${escapeHtml(s.name)}</div>
                    <div class="admin-cell-sub">${escapeHtml(s.student_id)} · ${escapeHtml(s.email)}</div>
                </td>
                <td>${escapeHtml(s.programme)}</td>
                <td>${escapeHtml(s.level)}</td>
                <td><span class="admin-badge admin-badge-${statusClass(s.status)}">${escapeHtml(s.status)}</span></td>
                <td>${s.average_mark == null ? '—' : escapeHtml(s.average_mark) + '%'}</td>
                <td>${s.attendance_rate == null ? '—' : escapeHtml(s.attendance_rate) + '%'}</td>
                <td>${s.balance > 0 ? escapeHtml(money(s.balance)) : (s.billed ? 'Settled' : '—')}</td>
                <td>${s.id_issued_on ? escapeHtml(s.id_issued_on) : '<span class="admin-cell-sub">Not issued</span>'}</td>
                <td>
                    <div class="admin-actions">
                        ${can('students:manage') ? `
                        <button type="button" class="admin-btn admin-btn-sm" data-student-action="edit" data-id="${escapeHtml(s.student_id)}">Edit</button>` : ''}
                        ${can('grades:view') ? `
                        <button type="button" class="admin-btn admin-btn-sm" data-student-action="marks" data-id="${escapeHtml(s.student_id)}">Marks</button>
                        <button type="button" class="admin-btn admin-btn-sm" data-student-action="report" data-id="${escapeHtml(s.student_id)}">Report</button>` : ''}
                        ${can('students:manage') ? `
                        <button type="button" class="admin-btn admin-btn-sm" data-student-action="issue" data-id="${escapeHtml(s.student_id)}">Issue ID</button>
                        <button type="button" class="admin-btn admin-btn-sm admin-btn-danger" data-student-action="delete" data-id="${escapeHtml(s.student_id)}">Delete</button>` : ''}
                        ${can('students:manage') || can('grades:view') ? '' : '<span class="admin-cell-sub">—</span>'}
                    </div>
                </td>
            </tr>`).join('');
    }

    async function showStudents() {
        setStaffWho();
        showView('studentsView');
        await loadStudents();
    }

    $('newStudentBtn').addEventListener('click', () => openStudentForm(null));
    $('newStudentFromAdmissionsBtn').addEventListener('click', () => {
        showView('studentsView');
        openStudentForm(null);
    });
    $('cancelStudentBtn').addEventListener('click', () => { $('studentFormCard').hidden = true; });
    $('refreshStudentsBtn').addEventListener('click', loadStudents);
    ['studentSearch', 'studentProgrammeFilter', 'studentStatusFilter'].forEach((id) => {
        const el = $(id);
        if (!el) return;
        el.addEventListener(id === 'studentSearch' ? 'input' : 'change', renderStudents);
    });

    function openStudentForm(student) {
        $('studentForm').reset();
        $('studentTempWrap').hidden = true;
        $('studentOriginalId').value = student ? student.student_id : '';
        $('stuId').value = student ? student.student_id : '';
        $('stuFirst').value = student ? student.first_name : '';
        $('stuLast').value = student ? student.last_name : '';
        $('stuEmail').value = student ? student.email : '';
        $('stuPhone').value = student ? (student.phone || '') : '';
        $('stuProgramme').value = student ? student.programme : 'Business';
        $('stuLevel').value = student ? student.level : 'Year 1';
        $('stuStatus').value = student ? student.status : 'Active';
        $('stuEnrollment').value = student ? student.enrollment_date : todayISO();
        $('stuPassword').value = '';
        $('stuPassword').placeholder = student
            ? 'Leave blank to keep the current password'
            : 'Leave blank to generate one';
        $('studentFormTitle').textContent = student ? 'Edit student — ' + student.name : 'New student';
        $('saveStudentBtn').textContent = student ? 'Save changes' : 'Create student';
        $('studentFormCard').hidden = false;
        $('studentFormCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
        $('stuFirst').focus();
    }

    $('studentForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const original = $('studentOriginalId').value;
        const payload = {
            student_id: $('stuId').value.trim().toUpperCase(),
            first_name: $('stuFirst').value.trim(),
            last_name: $('stuLast').value.trim(),
            email: $('stuEmail').value.trim(),
            phone: $('stuPhone').value.trim(),
            programme: $('stuProgramme').value,
            level: $('stuLevel').value,
            status: $('stuStatus').value,
            enrollment_date: $('stuEnrollment').value
        };
        if (!payload.first_name || !payload.last_name || !payload.email) {
            showToast('Please enter the name and email address.', 'error');
            return;
        }
        const password = $('stuPassword').value;
        if (password) payload.password = password;

        const res = original
            ? await adminApi('/api/admin/students/' + encodeURIComponent(original), 'PUT', payload)
            : await adminApi('/api/admin/students', 'POST', payload);
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the student.'), 'error');
            return;
        }
        showToast(original ? 'Student updated.' : 'Student admitted.', 'success');
        if (res.data.temp_password) {
            $('studentTempPassword').textContent = res.data.temp_password;
            $('studentTempWrap').hidden = false;
        }
        $('studentOriginalId').value = res.data.student.student_id;
        $('stuId').value = res.data.student.student_id;
        $('saveStudentBtn').textContent = 'Save changes';
        $('studentFormTitle').textContent = 'Edit student — ' + res.data.student.name;
        await loadStudents();
    });

    $('studentsBody').addEventListener('click', async (e) => {
        const btn = e.target.closest('button[data-student-action]');
        if (!btn) return;
        const id = btn.dataset.id;
        const student = studentItems.find((s) => s.student_id === id);
        if (!student) return;

        if (btn.dataset.studentAction === 'edit') {
            openStudentForm(student);
        } else if (btn.dataset.studentAction === 'marks') {
            await showMarks();
            $('marksStudent').value = id;
            loadMarks();
        } else if (btn.dataset.studentAction === 'report') {
            printReport(id);
        } else if (btn.dataset.studentAction === 'issue') {
            const res = await adminApi(
                '/api/admin/students/' + encodeURIComponent(id) + '/issue-id', 'POST', {});
            if (res.status === 401) { sessionExpired(); return; }
            if (!res.ok) {
                showToast(messageOf(res, 'Could not issue the ID.'), 'error');
                return;
            }
            showToast('Student ID issued to ' + student.name + '.', 'success');
            loadStudents();
        } else if (btn.dataset.studentAction === 'delete') {
            if (!(await confirmDialog(`Delete ${student.name} (${id})? Their marks, attendance and fee records are removed too.`, 'Delete student', true))) return;
            const res = await adminApi('/api/admin/students/' + encodeURIComponent(id), 'DELETE');
            if (res.status === 401) { sessionExpired(); return; }
            if (!res.ok) {
                showToast(messageOf(res, 'Could not delete the student.'), 'error');
                return;
            }
            showToast('Student record deleted.', 'success');
            loadStudents();
        }
    });

    /* ---------- admissions ---------- */
    async function showAdmissions() {
        setStaffWho();
        showView('admissionsView');
        $('enrollNote').hidden = true;
        await loadApplications();
    }

    async function loadApplications() {
        const status = $('applicationStatusFilter').value;
        const res = await adminApi('/api/admin/applications'
            + (status ? '?status=' + encodeURIComponent(status) : ''));
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load applications.'), 'error');
            return;
        }
        applicationItems = res.data.applications || [];
        renderApplications();
    }

    function renderApplications() {
        $('applicationsEmpty').hidden = applicationItems.length > 0;
        $('applicationsTable').hidden = applicationItems.length === 0;
        const statuses = ['received', 'reviewing', 'admitted', 'enrolled', 'rejected'];
        $('applicationsBody').innerHTML = applicationItems.map((a) => {
            const options = statuses.map((st) =>
                `<option value="${st}"${a.status === st ? ' selected' : ''}>${st}</option>`).join('');
            const enrolled = !!a.enrolled_student_id;
            return `
            <tr>
                <td>
                    <div class="admin-cell-strong">${escapeHtml(a.first_name)} ${escapeHtml(a.last_name)}</div>
                    <div class="admin-cell-sub">${escapeHtml(a.email)}</div>
                </td>
                <td>${escapeHtml(a.programme)}</td>
                <td>
                    <div class="admin-cell-sub">${escapeHtml(a.phone)}</div>
                    <div class="admin-cell-sub">${escapeHtml(a.country)}</div>
                </td>
                <td>${escapeHtml(formatDate(a.submitted_at))}</td>
                <td>
                    ${can('admissions:manage') ? `
                    <select class="admin-status-select" data-app-status="${a.id}" aria-label="Application status for ${escapeHtml(a.first_name)} ${escapeHtml(a.last_name)}">
                        ${options}
                    </select>` : `<span class="admin-cell-sub">${escapeHtml(a.status)}</span>`}
                </td>
                <td>
                    <div class="admin-actions">
                        ${enrolled
                            ? `<span class="admin-cell-sub">Enrolled · ${escapeHtml(a.enrolled_student_id)}</span>`
                            : can('admissions:manage')
                                ? `<button type="button" class="admin-btn admin-btn-sm admin-btn-primary" data-app-action="enroll" data-id="${a.id}">Enrol</button>`
                                : '<span class="admin-cell-sub">—</span>'}
                    </div>
                </td>
            </tr>`;
        }).join('');
    }

    $('refreshApplicationsBtn').addEventListener('click', loadApplications);
    $('applicationStatusFilter').addEventListener('change', loadApplications);

    $('applicationsBody').addEventListener('change', async (e) => {
        const select = e.target.closest('select[data-app-status]');
        if (!select) return;
        const res = await adminApi('/api/admin/applications/' + select.dataset.appStatus,
            'PUT', { status: select.value });
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not update the application.'), 'error');
            return;
        }
        showToast('Application marked ' + select.value + '.', 'success');
    });

    $('applicationsBody').addEventListener('click', async (e) => {
        const btn = e.target.closest('button[data-app-action="enroll"]');
        if (!btn) return;
        const application = applicationItems.find((a) => String(a.id) === btn.dataset.id);
        if (!application) return;
        const name = application.first_name + ' ' + application.last_name;
        if (!(await confirmDialog(`Enrol ${name} in ${application.programme}? A student account will be created.`, 'Enrol applicant', false))) return;
        const res = await adminApi('/api/admin/applications/' + btn.dataset.id + '/enroll',
            'POST', { level: 'Year 1' });
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not enrol the applicant.'), 'error');
            return;
        }
        if (res.data.temp_password) {
            $('enrollNote').innerHTML = 'Enrolled <strong>' + escapeHtml(name) + '</strong> as '
                + escapeHtml(res.data.student.student_id) + ' — initial password: <code>'
                + escapeHtml(res.data.temp_password) + '</code> (shown once).';
            $('enrollNote').hidden = false;
        }
        showToast(name + ' enrolled.', 'success');
        await Promise.all([loadApplications(), loadStudents()]);
    });

    /* ---------- attendance ---------- */
    async function showAttendance() {
        setStaffWho();
        showView('attendanceView');
        if (!$('attDate').value) $('attDate').value = todayISO();
        await loadCourseOptions();
        if ($('attCourse').value.trim()) loadRoster();
    }

    async function loadCourseOptions() {
        const res = await adminApi('/api/admin/exams');
        if (res.status === 401) { sessionExpired(); return; }
        const codes = new Set();
        (res.ok ? res.data.exams || [] : []).forEach((ex) => codes.add(ex.course_code));
        const list = $('courseOptions');
        if (list) list.innerHTML = [...codes].sort().map((c) =>
            `<option value="${escapeHtml(c)}"></option>`).join('');
    }

    async function loadRoster() {
        const course = $('attCourse').value.trim().toUpperCase();
        const date = $('attDate').value || todayISO();
        if (!course) {
            showToast('Enter the course code first.', 'error');
            return;
        }
        const params = new URLSearchParams({ course_code: course, session_date: date });
        if ($('attProgramme').value) params.set('programme', $('attProgramme').value);
        const res = await adminApi('/api/admin/attendance?' + params.toString());
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load the register.'), 'error');
            return;
        }
        attendanceRoster = res.data.roster || [];
        rosterCourse = res.data.course_code;
        rosterDate = res.data.session_date;
        renderRoster(res.data.counts || {});
    }

    function renderRoster(counts) {
        const statuses = [['', 'Not marked'], ['present', 'Present'], ['late', 'Late'],
                          ['absent', 'Absent'], ['excused', 'Excused']];
        const editable = can('attendance:manage');
        setText('attendanceSummary', rosterCourse + ' · ' + rosterDate + ' · '
            + (counts.present || 0) + ' present, ' + (counts.late || 0) + ' late, '
            + (counts.absent || 0) + ' absent, ' + (counts.unmarked || 0) + ' unmarked');
        $('attendanceEmpty').hidden = attendanceRoster.length > 0;
        $('attendanceTable').hidden = attendanceRoster.length === 0;
        $('attendanceBody').innerHTML = attendanceRoster.map((s) => {
            const options = statuses.map(([value, label]) =>
                `<option value="${value}"${s.status === value ? ' selected' : ''}>${label}</option>`).join('');
            return `
            <tr>
                <td>
                    <div class="admin-cell-strong">${escapeHtml(s.name)}</div>
                    <div class="admin-cell-sub">${escapeHtml(s.student_id)}</div>
                </td>
                <td>${escapeHtml(s.programme)}<div class="admin-cell-sub">${escapeHtml(s.level)}</div></td>
                <td>
                    ${editable ? `<select class="admin-status-select" data-attendance-student="${escapeHtml(s.student_id)}" aria-label="Attendance for ${escapeHtml(s.name)}">
                        ${options}
                    </select>`
                        : `<span class="admin-cell-sub">${escapeHtml((statuses.find(([value]) => value === s.status) || ['', 'Not marked'])[1])}</span>`}
                </td>
                <td>${editable
                    ? `<input type="text" class="admin-inline-input" maxlength="120" data-attendance-note="${escapeHtml(s.student_id)}" value="${escapeHtml(s.notes)}" placeholder="Optional note">`
                    : escapeHtml(s.notes || '—')}</td>
                <td>${s.attendance_rate == null ? '—' : escapeHtml(s.attendance_rate) + '%'}</td>
            </tr>`;
        }).join('');
    }

    $('loadAttendanceBtn').addEventListener('click', loadRoster);
    $('attCourse').addEventListener('change', () => { if ($('attCourse').value.trim()) loadRoster(); });
    $('attDate').addEventListener('change', () => { if ($('attCourse').value.trim()) loadRoster(); });

    $('saveAttendanceBtn').addEventListener('click', async () => {
        if (!attendanceRoster.length) {
            showToast('Load a register before saving.', 'error');
            return;
        }
        const records = attendanceRoster.map((s) => {
            const select = document.querySelector(`[data-attendance-student="${s.student_id}"]`);
            const note = document.querySelector(`[data-attendance-note="${s.student_id}"]`);
            return {
                student_id: s.student_id,
                status: select ? select.value : '',
                notes: note ? note.value.trim() : ''
            };
        });
        const res = await adminApi('/api/admin/attendance', 'POST', {
            course_code: rosterCourse, session_date: rosterDate, records
        });
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the register.'), 'error');
            return;
        }
        showToast(res.data.message || 'Attendance saved.', 'success');
        loadRoster();
    });

    $('printRegisterBtn').addEventListener('click', async () => {
        if (!attendanceRoster.length) {
            await loadRoster();
            if (!attendanceRoster.length) {
                showToast('Load a register first.', 'error');
                return;
            }
        }
        const rows = attendanceRoster.map((s) => {
            const select = document.querySelector(`[data-attendance-student="${s.student_id}"]`);
            return `<tr><td>${escapeHtml(s.student_id)}</td><td>${escapeHtml(s.name)}</td>
                <td>${escapeHtml(s.programme)}</td>
                <td>${escapeHtml(select && select.value ? select.value : '—')}</td>
                <td class="cell-line"></td></tr>`;
        }).join('');
        printDocument('Attendance register — ' + rosterCourse, `
            ${printHeader('Attendance register')}
            <div class="meta">
                <div><span>Course</span><strong>${escapeHtml(rosterCourse)}</strong></div>
                <div><span>Session date</span><strong>${escapeHtml(rosterDate)}</strong></div>
                <div><span>Students</span><strong>${attendanceRoster.length}</strong></div>
            </div>
            <table>
                <thead><tr><th>Student ID</th><th>Name</th><th>Programme</th><th>Status</th><th>Signature</th></tr></thead>
                <tbody>${rows}</tbody>
            </table>
            <div class="sign"><div>Lecturer signature</div><div>Date</div></div>
            ${printFooter()}`);
    });

    /* ---------- marks & reports ---------- */
    async function showMarks() {
        setStaffWho();
        showView('marksView');
        if (!studentItems.length) await loadStudents();
        await loadMarks();
    }

    async function loadMarks() {
        const studentId = $('marksStudent').value;
        if (!studentId) {
            gradeItems = [];
            renderGrades();
            setText('marksSummary', 'Choose a student to see their marks.');
            return;
        }
        const res = await adminApi('/api/admin/grades?student_id=' + encodeURIComponent(studentId));
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load the marks.'), 'error');
            return;
        }
        gradeItems = res.data.grades || [];
        renderGrades();
    }

    function renderGrades() {
        const studentId = $('marksStudent').value;
        $('gradesEmpty').hidden = gradeItems.length > 0;
        $('gradesTable').hidden = gradeItems.length === 0;
        $('gradesBody').innerHTML = gradeItems.map((g) => `
            <tr>
                <td>${escapeHtml(g.course_code)}</td>
                <td class="admin-title-cell">${escapeHtml(g.course_name)}</td>
                <td>${escapeHtml(g.percentage)}%</td>
                <td>${escapeHtml(g.grade)}</td>
                <td><span class="admin-badge ${g.status === 'Pass' ? 'admin-badge-pass' : 'admin-badge-fail'}">${escapeHtml(g.status)}</span></td>
                <td>
                    <div class="admin-actions">
                        ${can('grades:enter') ? `
                        <button type="button" class="admin-btn admin-btn-sm" data-grade-action="edit" data-id="${g.id}">Edit</button>
                        <button type="button" class="admin-btn admin-btn-sm admin-btn-danger" data-grade-action="delete" data-id="${g.id}">Delete</button>` : '<span class="admin-cell-sub">—</span>'}
                    </div>
                </td>
            </tr>`).join('');
        if (gradeItems.length) {
            const average = Math.round(gradeItems.reduce((sum, g) => sum + g.percentage, 0) / gradeItems.length);
            const passed = gradeItems.filter((g) => g.status === 'Pass').length;
            const student = studentItems.find((s) => s.student_id === studentId);
            setText('marksSummary', (student ? student.name + ' · ' : '')
                + gradeItems.length + ' course(s) · average ' + average + '% · '
                + passed + ' passed · ' + (gradeItems.length - passed) + ' failed');
        } else if (studentId) {
            const student = studentItems.find((s) => s.student_id === studentId);
            setText('marksSummary', (student ? student.name : 'This student') + ' has no marks yet.');
        }
    }

    $('loadMarksBtn').addEventListener('click', loadMarks);
    $('marksStudent').addEventListener('change', loadMarks);
    $('newGradeBtn').addEventListener('click', () => openGradeForm(null));
    $('cancelGradeBtn').addEventListener('click', () => { $('gradeForm').hidden = true; });
    $('printReportBtn').addEventListener('click', () => {
        const studentId = $('marksStudent').value;
        if (!studentId) {
            showToast('Choose a student first.', 'error');
            return;
        }
        printReport(studentId);
    });

    function openGradeForm(grade) {
        if (!$('marksStudent').value) {
            showToast('Choose a student first.', 'error');
            return;
        }
        $('gradeForm').reset();
        $('gradeId').value = grade ? grade.id : '';
        $('gradeCourse').value = grade ? grade.course_code : '';
        $('gradeCourseName').value = grade ? grade.course_name : '';
        $('gradePercentage').value = grade ? grade.percentage : '';
        $('gradeLetter').value = grade ? grade.grade : '';
        $('gradeLetter').dataset.original = grade ? grade.grade : '';
        $('gradeLetter').dataset.originalPercentage = grade ? String(grade.percentage) : '';
        $('saveGradeBtn').textContent = grade ? 'Save changes' : 'Add mark';
        $('gradeForm').hidden = false;
        $('gradeCourse').focus();
    }

    $('gradeForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const studentId = $('marksStudent').value;
        const payload = {
            student_id: studentId,
            course_code: $('gradeCourse').value.trim().toUpperCase(),
            course_name: $('gradeCourseName').value.trim(),
            percentage: Number($('gradePercentage').value)
        };
        const letterSelect = $('gradeLetter');
        const letter = letterSelect.value;
        // Only send a letter staff picked deliberately. A pre-filled letter must
        // not survive a change to the mark, or the grade stops following it.
        const picked = letter && letter !== (letterSelect.dataset.original || '');
        const markChanged = $('gradeId').value
            && Number($('gradePercentage').value) !== Number(letterSelect.dataset.originalPercentage);
        if (letter && (picked || !markChanged)) payload.grade = letter;
        if (!payload.course_code || !payload.course_name) {
            showToast('Enter the course code and name.', 'error');
            return;
        }
        const id = $('gradeId').value;
        const res = id
            ? await adminApi('/api/admin/grades/' + id, 'PUT', payload)
            : await adminApi('/api/admin/grades', 'POST', payload);
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the mark.'), 'error');
            return;
        }
        showToast(id ? 'Mark updated.' : 'Mark recorded.', 'success');
        $('gradeForm').hidden = true;
        loadMarks();
    });

    $('gradesBody').addEventListener('click', async (e) => {
        const btn = e.target.closest('button[data-grade-action]');
        if (!btn) return;
        const id = parseInt(btn.dataset.id, 10);
        const grade = gradeItems.find((g) => g.id === id);
        if (!grade) return;
        if (btn.dataset.gradeAction === 'edit') {
            openGradeForm(grade);
            return;
        }
        if (!(await confirmDialog(`Delete the mark for ${grade.course_code}?`, 'Delete mark', true))) return;
        const res = await adminApi('/api/admin/grades/' + id, 'DELETE');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not delete the mark.'), 'error');
            return;
        }
        showToast('Mark deleted.', 'success');
        loadMarks();
    });

    /* ---------- fees & payments ---------- */
    async function showFees() {
        setStaffWho();
        showView('feesView');
        if (!studentItems.length) await loadStudents();
        await loadFees();
    }

    async function loadFees() {
        const studentId = $('feeStudent').value;
        const res = await adminApi('/api/admin/fees'
            + (studentId ? '?student_id=' + encodeURIComponent(studentId) : ''));
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load the fee ledger.'), 'error');
            return;
        }
        feeInvoiceItems = res.data.invoices || [];
        renderFees(res.data.summary || {});
    }

    function invoiceState(invoice) {
        if (invoice.status === 'waived') return 'waived';
        if (invoice.balance <= 0) return 'paid';
        if (invoice.paid > 0) return 'partial';
        return 'unpaid';
    }

    function renderFees(summary) {
        setText('feeStatInvoices', summary.invoices || 0);
        setText('feeStatBilled', money(summary.billed || 0));
        setText('feeStatPaid', money(summary.paid || 0));
        setText('feeStatBalance', money(summary.balance || 0));

        $('feesEmpty').hidden = feeInvoiceItems.length > 0;
        $('feesTable').hidden = feeInvoiceItems.length === 0;
        $('feesBody').innerHTML = feeInvoiceItems.map((inv) => {
            const state = invoiceState(inv);
            return `
            <tr>
                <td>
                    <div class="admin-cell-strong">${escapeHtml(inv.student_name)}</div>
                    <div class="admin-cell-sub">${escapeHtml(inv.student_id)}</div>
                </td>
                <td class="admin-title-cell">${escapeHtml(inv.description)}</td>
                <td>${escapeHtml(inv.term || '—')}</td>
                <td>${escapeHtml(money(inv.amount))}</td>
                <td>${escapeHtml(money(inv.paid))}</td>
                <td>${escapeHtml(money(inv.balance))}</td>
                <td><span class="admin-badge admin-badge-${state}">${state}</span></td>
                <td>
                    <div class="admin-actions">
                        ${can('fees:manage') ? `
                        <button type="button" class="admin-btn admin-btn-sm" data-fee-action="edit" data-id="${inv.id}">Edit</button>
                        ${inv.status === 'waived' || inv.balance <= 0 ? '' :
                            `<button type="button" class="admin-btn admin-btn-sm" data-fee-action="pay" data-id="${inv.id}">Pay</button>`}
                        <button type="button" class="admin-btn admin-btn-sm admin-btn-danger" data-fee-action="delete" data-id="${inv.id}">Delete</button>` : '<span class="admin-cell-sub">—</span>'}
                    </div>
                </td>
            </tr>`;
        }).join('');

        const receipts = [];
        feeInvoiceItems.forEach((inv) => (inv.payments || []).forEach((p) => {
            receipts.push({ ...p, student_name: inv.student_name, student_id: inv.student_id,
                            description: inv.description });
        }));
        receipts.sort((a, b) => String(b.paid_at).localeCompare(String(a.paid_at)));
        $('receiptsEmpty').hidden = receipts.length > 0;
        $('receiptsTable').hidden = receipts.length === 0;
        $('receiptsBody').innerHTML = receipts.map((p) => `
            <tr>
                <td>${escapeHtml(formatDate(p.paid_at))}</td>
                <td>
                    <div class="admin-cell-strong">${escapeHtml(p.student_name)}</div>
                    <div class="admin-cell-sub">${escapeHtml(p.student_id)}</div>
                </td>
                <td class="admin-title-cell">${escapeHtml(p.description)}</td>
                <td>${escapeHtml(money(p.amount))}</td>
                <td>${escapeHtml(p.method)}</td>
                <td>${escapeHtml(p.reference || '—')}</td>
                <td>${escapeHtml(p.recorded_by || '—')}</td>
                <td>
                    ${can('fees:manage')
                        ? `<button type="button" class="admin-btn admin-btn-sm admin-btn-danger" data-payment-action="delete" data-id="${p.id}">Reverse</button>`
                        : '<span class="admin-cell-sub">—</span>'}
                </td>
            </tr>`).join('');
    }

    $('feeStudent').addEventListener('change', loadFees);
    $('cancelFeeBtn').addEventListener('click', () => { $('feeFormCard').hidden = true; });
    $('cancelPaymentBtn').addEventListener('click', () => { $('paymentCard').hidden = true; });

    $('newInvoiceBtn').addEventListener('click', () => {
        if (!studentItems.length) {
            showToast('Add a student before invoicing.', 'error');
            return;
        }
        if (!$('feeStudent').value && studentItems.length === 1) {
            $('feeStudent').value = studentItems[0].student_id;
            loadFees();
        }
        if (!$('feeStudent').value) {
            showToast('Choose one student in the filter above to invoice.', 'error');
            return;
        }
        $('feeForm').reset();
        $('feeInvoiceId').value = '';
        $('feeStatus').value = 'unpaid';
        $('feeDueDate').value = '';
        $('feeFormTitle').innerHTML = 'New invoice — ' + escapeHtml(studentName($('feeStudent').value));
        $('saveFeeBtn').textContent = 'Save invoice';
        $('feeFormCard').hidden = false;
        $('feeFormCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
        $('feeDescription').focus();
    });

    function studentName(studentId) {
        const student = studentItems.find((s) => s.student_id === studentId);
        return student ? student.name : studentId;
    }

    $('feeForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const id = $('feeInvoiceId').value;
        const payload = {
            student_id: $('feeStudent').value,
            description: $('feeDescription').value.trim(),
            term: $('feeTerm').value.trim(),
            amount: Number($('feeAmount').value),
            due_date: $('feeDueDate').value,
            status: $('feeStatus').value
        };
        if (!payload.student_id || !payload.description || !(payload.amount > 0)) {
            showToast('Choose a student, describe the fee and enter an amount.', 'error');
            return;
        }
        const res = id
            ? await adminApi('/api/admin/fees/' + id, 'PUT', payload)
            : await adminApi('/api/admin/fees', 'POST', payload);
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the invoice.'), 'error');
            return;
        }
        showToast(id ? 'Invoice updated.' : 'Invoice created.', 'success');
        $('feeFormCard').hidden = true;
        loadFees();
    });

    $('feesBody').addEventListener('click', async (e) => {
        const btn = e.target.closest('button[data-fee-action]');
        if (!btn) return;
        const id = parseInt(btn.dataset.id, 10);
        const invoice = feeInvoiceItems.find((i) => i.id === id);
        if (!invoice) return;
        if (btn.dataset.feeAction === 'edit') {
            $('feeInvoiceId').value = invoice.id;
            $('feeDescription').value = invoice.description;
            $('feeTerm').value = invoice.term || '';
            $('feeAmount').value = invoice.amount;
            $('feeDueDate').value = invoice.due_date || '';
            $('feeStatus').value = invoice.status;
            $('feeFormTitle').textContent = 'Edit invoice — ' + invoice.student_name;
            $('saveFeeBtn').textContent = 'Save changes';
            $('feeFormCard').hidden = false;
            $('feeFormCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
        } else if (btn.dataset.feeAction === 'pay') {
            $('paymentForm').reset();
            $('paymentInvoiceId').value = invoice.id;
            $('paymentInvoiceLabel').textContent = 'Record payment — ' + invoice.description
                + ' · balance ' + money(invoice.balance);
            $('paymentAmount').value = invoice.balance;
            $('paymentAmount').max = invoice.balance;
            $('paymentDate').value = todayISO();
            $('paymentMethod').value = 'cash';
            $('paymentCard').hidden = false;
            $('paymentCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
            $('paymentAmount').focus();
        } else if (btn.dataset.feeAction === 'delete') {
            if (!(await confirmDialog(`Delete the invoice "${invoice.description}" and its payments?`, 'Delete invoice', true))) return;
            const res = await adminApi('/api/admin/fees/' + id, 'DELETE');
            if (res.status === 401) { sessionExpired(); return; }
            if (!res.ok) {
                showToast(messageOf(res, 'Could not delete the invoice.'), 'error');
                return;
            }
            showToast('Invoice deleted.', 'success');
            loadFees();
        }
    });

    $('paymentForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const invoiceId = $('paymentInvoiceId').value;
        const payload = {
            amount: Number($('paymentAmount').value),
            method: $('paymentMethod').value,
            reference: $('paymentReference').value.trim(),
            paid_at: $('paymentDate').value
        };
        if (!(payload.amount > 0)) {
            showToast('Enter the amount received.', 'error');
            return;
        }
        const res = await adminApi('/api/admin/fees/' + invoiceId + '/payments', 'POST', payload);
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not record the payment.'), 'error');
            return;
        }
        showToast('Payment of ' + money(payload.amount) + ' recorded.', 'success');
        $('paymentCard').hidden = true;
        loadFees();
    });

    $('receiptsBody').addEventListener('click', async (e) => {
        const btn = e.target.closest('button[data-payment-action="delete"]');
        if (!btn) return;
        if (!(await confirmDialog('Reverse this payment? The invoice balance will increase again.', 'Reverse payment', true))) return;
        const res = await adminApi('/api/admin/fees/payments/' + btn.dataset.id, 'DELETE');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not reverse the payment.'), 'error');
            return;
        }
        showToast('Payment reversed.', 'success');
        loadFees();
    });

    $('printStatementBtn').addEventListener('click', () => {
        if (!feeInvoiceItems.length) {
            showToast('There are no invoices to print.', 'error');
            return;
        }
        const studentId = $('feeStudent').value;
        const title = 'Fee statement — ' + (studentId ? studentName(studentId) : 'All students');
        const rows = feeInvoiceItems.map((inv) => `
            <tr>
                <td>${escapeHtml(inv.student_name)}<div class="sub">${escapeHtml(inv.student_id)}</div></td>
                <td>${escapeHtml(inv.description)}</td>
                <td>${escapeHtml(inv.term || '—')}</td>
                <td class="num">${escapeHtml(money(inv.amount))}</td>
                <td class="num">${escapeHtml(money(inv.paid))}</td>
                <td class="num">${escapeHtml(money(inv.balance))}</td>
            </tr>`).join('');
        const billed = feeInvoiceItems.filter((i) => i.status !== 'waived')
            .reduce((sum, i) => sum + i.amount, 0);
        const paid = feeInvoiceItems.filter((i) => i.status !== 'waived')
            .reduce((sum, i) => sum + i.paid, 0);
        printDocument(title, `
            ${printHeader('Fee statement')}
            <div class="meta">
                <div><span>Student</span><strong>${escapeHtml(studentId ? studentName(studentId) : 'All students')}</strong></div>
                <div><span>Invoices</span><strong>${feeInvoiceItems.length}</strong></div>
                <div><span>Printed</span><strong>${escapeHtml(formatDate(todayISO()))}</strong></div>
            </div>
            <table>
                <thead><tr><th>Student</th><th>Fee</th><th>Term</th><th class="num">Amount</th><th class="num">Paid</th><th class="num">Balance</th></tr></thead>
                <tbody>${rows}</tbody>
            </table>
            <div class="totals">
                <div><span>Billed</span><strong>${escapeHtml(money(billed))}</strong></div>
                <div><span>Paid</span><strong>${escapeHtml(money(paid))}</strong></div>
                <div><span>Outstanding</span><strong>${escapeHtml(money(billed - paid))}</strong></div>
            </div>
            <div class="sign"><div>Bursar signature</div><div>Date</div></div>
            ${printFooter()}`);
    });

    /* ---------- printing ---------- */
    const PRINT_STYLE = `
        * { box-sizing: border-box; }
        body { font-family: Georgia, 'Times New Roman', serif; color: #17222b; margin: 0; padding: 28px 34px; font-size: 12px; line-height: 1.5; }
        .brand { display: flex; justify-content: space-between; align-items: flex-end; border-bottom: 2px solid #0f2431; padding-bottom: 10px; margin-bottom: 18px; }
        .brand h1 { font-size: 19px; margin: 0; letter-spacing: 0.01em; }
        .brand p { margin: 3px 0 0; font-size: 9px; letter-spacing: 0.2em; text-transform: uppercase; color: #5c6670; }
        .brand .stamp { font-size: 9px; text-transform: uppercase; letter-spacing: 0.14em; color: #5c6670; text-align: right; }
        .doc-title { font-size: 14px; text-transform: uppercase; letter-spacing: 0.14em; margin: 0 0 14px; }
        .meta { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px 20px; margin-bottom: 16px; }
        .meta span { display: block; font-size: 8px; text-transform: uppercase; letter-spacing: 0.12em; color: #5c6670; }
        .meta strong { font-size: 12px; font-weight: 600; }
        h2 { font-size: 10px; text-transform: uppercase; letter-spacing: 0.14em; border-bottom: 1px solid #b9b2a4; padding-bottom: 4px; margin: 20px 0 8px; }
        table { width: 100%; border-collapse: collapse; font-size: 11px; }
        th, td { text-align: left; padding: 5px 6px; border-bottom: 1px solid #e3ded2; vertical-align: top; }
        th { font-size: 8px; text-transform: uppercase; letter-spacing: 0.1em; background: #f4f0e7; }
        td.num, th.num { text-align: right; }
        td .sub, .sub { font-size: 9px; color: #5c6670; }
        .cell-line { border-bottom: 1px solid #aaa; min-width: 120px; }
        .totals { display: flex; justify-content: flex-end; gap: 28px; margin-top: 12px; }
        .totals span { display: block; font-size: 8px; text-transform: uppercase; letter-spacing: 0.12em; color: #5c6670; }
        .totals strong { font-size: 13px; }
        .sign { margin-top: 40px; display: grid; grid-template-columns: 1fr 1fr; gap: 48px; font-size: 9px; text-transform: uppercase; letter-spacing: 0.1em; }
        .sign div { border-top: 1px solid #0f2431; padding-top: 6px; }
        .foot { margin-top: 26px; font-size: 8px; color: #7a828a; text-align: center; letter-spacing: 0.06em; }
        .remark { border: 1px solid #d8d1c2; padding: 8px 10px; font-size: 11px; margin-top: 8px; }
        @page { margin: 14mm; }
        @media print { body { padding: 0; } }
    `;

    function printHeader(documentTitle) {
        return `
            <div class="brand">
                <div>
                    <h1>Dominion Impact Training College</h1>
                    <p>Training for impact · Nairobi · Kampala</p>
                </div>
                <div class="stamp">${escapeHtml(documentTitle)}</div>
            </div>
            <h2 class="doc-title">${escapeHtml(documentTitle)}</h2>`;
    }

    function printFooter() {
        return `<p class="foot">Generated by the DITC staff portal on `
            + escapeHtml(new Date().toLocaleString('en-GB')) + ` · This document is valid without a stamp.</p>`;
    }

    function printDocument(title, bodyHtml) {
        const win = window.open('', '_blank');
        if (!win) {
            showToast('Allow pop-ups for this site to print.', 'error');
            return;
        }
        win.document.write('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            + '<title>' + escapeHtml(title) + '</title><style>' + PRINT_STYLE + '</style></head>'
            + '<body>' + bodyHtml
            + '<scr' + 'ipt>window.addEventListener("load",function(){setTimeout(function(){window.print();},250);});</scr' + 'ipt>'
            + '</body></html>');
        win.document.close();
    }

    async function printReport(studentId) {
        const res = await adminApi('/api/admin/reports/' + encodeURIComponent(studentId));
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not build the report card.'), 'error');
            return;
        }
        const d = res.data;
        lastReport = d;
        const student = d.student;
        const gradeRows = d.grades.map((g) => `
            <tr><td>${escapeHtml(g.course_code)}</td><td>${escapeHtml(g.course_name)}</td>
                <td class="num">${escapeHtml(g.percentage)}%</td><td>${escapeHtml(g.grade)}</td>
                <td>${escapeHtml(g.status)}</td></tr>`).join('');
        const attendanceRows = d.attendance.by_course.map((c) => `
            <tr><td>${escapeHtml(c.course_code)}</td><td class="num">${c.sessions}</td>
                <td class="num">${c.present || 0}</td><td class="num">${c.late || 0}</td>
                <td class="num">${c.absent || 0}</td><td class="num">${c.excused || 0}</td>
                <td class="num">${c.rate == null ? '—' : c.rate + '%'}</td></tr>`).join('');
        const feeRows = d.fees.invoices.map((i) => `
            <tr><td>${escapeHtml(i.description)}</td><td>${escapeHtml(i.term || '—')}</td>
                <td class="num">${escapeHtml(money(i.amount))}</td>
                <td class="num">${escapeHtml(money(i.paid))}</td>
                <td class="num">${escapeHtml(money(i.balance))}</td></tr>`).join('');
        const examRows = d.exams.map((x) => `
            <tr><td>${escapeHtml(x.course_code)}</td><td>${escapeHtml(x.title)}</td>
                <td class="num">${escapeHtml(x.score)}/${escapeHtml(x.total)}</td>
                <td class="num">${escapeHtml(x.percentage)}%</td>
                <td>${escapeHtml(formatDate(x.submitted_at))}</td></tr>`).join('');

        printDocument('Academic report — ' + student.name, `
            ${printHeader('Academic report')}
            <div class="meta">
                <div><span>Student</span><strong>${escapeHtml(student.name)}</strong></div>
                <div><span>Student ID</span><strong>${escapeHtml(student.student_id)}</strong></div>
                <div><span>Programme</span><strong>${escapeHtml(student.programme)}</strong></div>
                <div><span>Level</span><strong>${escapeHtml(student.level)}</strong></div>
                <div><span>Status</span><strong>${escapeHtml(student.status)}</strong></div>
                <div><span>Enrolled</span><strong>${escapeHtml(formatDate(student.enrollment_date))}</strong></div>
            </div>

            <h2>Course marks</h2>
            ${d.grades.length ? `<table>
                <thead><tr><th>Course</th><th>Course name</th><th class="num">Mark</th><th>Grade</th><th>Result</th></tr></thead>
                <tbody>${gradeRows}</tbody>
            </table>
            <div class="totals">
                <div><span>Courses</span><strong>${d.grades.length}</strong></div>
                <div><span>Average</span><strong>${d.average == null ? '—' : d.average + '%'}</strong></div>
            </div>` : '<p>No course marks recorded yet.</p>'}

            <h2>Attendance</h2>
            ${d.attendance.by_course.length ? `<table>
                <thead><tr><th>Course</th><th class="num">Sessions</th><th class="num">Present</th><th class="num">Late</th><th class="num">Absent</th><th class="num">Excused</th><th class="num">Rate</th></tr></thead>
                <tbody>${attendanceRows}</tbody>
            </table>
            <div class="totals">
                <div><span>Sessions</span><strong>${d.attendance.sessions}</strong></div>
                <div><span>Attendance rate</span><strong>${d.attendance.rate == null ? '—' : d.attendance.rate + '%'}</strong></div>
            </div>` : '<p>No attendance recorded yet.</p>'}

            <h2>Fees</h2>
            ${d.fees.invoices.length ? `<table>
                <thead><tr><th>Fee</th><th>Term</th><th class="num">Amount</th><th class="num">Paid</th><th class="num">Balance</th></tr></thead>
                <tbody>${feeRows}</tbody>
            </table>
            <div class="totals">
                <div><span>Billed</span><strong>${escapeHtml(money(d.fees.billed))}</strong></div>
                <div><span>Paid</span><strong>${escapeHtml(money(d.fees.paid))}</strong></div>
                <div><span>Balance</span><strong>${escapeHtml(money(d.fees.balance))}</strong></div>
            </div>` : '<p>No fee records yet.</p>'}

            <h2>Examination results</h2>
            ${d.exams.length ? `<table>
                <thead><tr><th>Course</th><th>Exam</th><th class="num">Score</th><th class="num">%</th><th>Submitted</th></tr></thead>
                <tbody>${examRows}</tbody>
            </table>` : '<p>No online examination attempts yet.</p>'}

            <div class="sign"><div>Class teacher</div><div>Registrar</div></div>
            ${printFooter()}`);
    }

    /* ---------- courses & units ---------- */
    let courses = [];
    let courseLecturers = [];
    let editingCourseId = null;

    function fillLecturerOptions() {
        const select = $('courseLecturer');
        if (!select) return;
        const current = select.value;
        select.innerHTML = '<option value="">Unassigned</option>' + courseLecturers.map((s) =>
            `<option value="${s.id}">${escapeHtml(s.name)} — ${escapeHtml(s.role)}</option>`).join('');
        if (current) select.value = current;
    }

    function renderCourses() {
        $('coursesEmpty').hidden = courses.length > 0;
        $('coursesTable').hidden = courses.length === 0;
        setText('coursesSummary', courses.length + ' course(s)');
        $('coursesBody').innerHTML = courses.map((c) => `
            <tr>
                <td class="admin-cell-strong">${escapeHtml(c.code)}</td>
                <td class="admin-title-cell">${escapeHtml(c.title)}</td>
                <td>${escapeHtml(c.programme || '—')}</td>
                <td>
                    <div>${escapeHtml(c.level || '—')}</div>
                    <div class="admin-cell-sub">${escapeHtml(c.semester || '')}</div>
                </td>
                <td>${escapeHtml(c.lecturer_name || 'Unassigned')}</td>
                <td>${escapeHtml(c.credit_hours)}</td>
                <td><span class="admin-badge${c.status === 'active' ? ' admin-badge-pass' : ''}">${escapeHtml(c.status)}</span></td>
                <td>
                    <div class="admin-actions">
                        ${can('courses:manage') ? `
                        <button type="button" class="admin-btn admin-btn-sm" data-action="edit" data-id="${c.id}">Edit</button>
                        <button type="button" class="admin-btn admin-btn-sm admin-btn-danger" data-action="delete" data-id="${c.id}">Delete</button>` : '<span class="admin-cell-sub">—</span>'}
                    </div>
                </td>
            </tr>`).join('');
    }

    async function loadCourses() {
        const res = await adminApi('/api/admin/courses');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load the course register.'), 'error');
            return;
        }
        courses = res.data.courses || [];
        courseLecturers = res.data.lecturers || [];
        fillLecturerOptions();
        renderCourses();
    }

    function resetCourseForm() {
        editingCourseId = null;
        $('courseForm').reset();
        $('courseStatus').value = 'active';
        $('courseCredits').value = '0';
        $('courseFormTitle').textContent = 'New course';
        $('courseFormCard').hidden = true;
    }

    function openCourseForm(course) {
        editingCourseId = course ? course.id : null;
        $('courseFormTitle').textContent = course ? 'Edit ' + course.code : 'New course';
        $('courseCode').value = course ? course.code : '';
        $('courseTitle').value = course ? course.title : '';
        $('courseProgramme').value = course ? course.programme : '';
        $('courseLevel').value = course ? course.level : '';
        $('courseSemester').value = course ? course.semester : '';
        $('courseCredits').value = course ? course.credit_hours : '0';
        $('courseStatus').value = course ? course.status : 'active';
        fillLecturerOptions();
        $('courseLecturer').value = course && course.lecturer_id ? String(course.lecturer_id) : '';
        $('courseFormCard').hidden = false;
        $('courseCode').focus();
    }

    async function showCourses() {
        setStaffWho();
        showView('coursesView');
        await loadCourses();
    }

    $('newCourseBtn').addEventListener('click', () => openCourseForm(null));
    $('cancelCourseBtn').addEventListener('click', resetCourseForm);

    $('courseForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const payload = {
            code: $('courseCode').value.trim(),
            title: $('courseTitle').value.trim(),
            programme: $('courseProgramme').value.trim(),
            level: $('courseLevel').value.trim(),
            semester: $('courseSemester').value.trim(),
            lecturer_id: $('courseLecturer').value || null,
            credit_hours: $('courseCredits').value || 0,
            status: $('courseStatus').value
        };
        if (!payload.code || !payload.title) {
            showToast('A course needs a code and a title.', 'error');
            return;
        }
        const btn = $('saveCourseBtn');
        const original = btn.textContent;
        btn.textContent = 'Saving…';
        btn.disabled = true;
        const res = editingCourseId
            ? await adminApi('/api/admin/courses/' + editingCourseId, 'PUT', payload)
            : await adminApi('/api/admin/courses', 'POST', payload);
        btn.textContent = original;
        btn.disabled = false;
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the course.'), 'error');
            return;
        }
        showToast(editingCourseId ? 'Course updated.' : 'Course added.', 'success');
        resetCourseForm();
        loadCourses();
    });

    $('coursesBody').addEventListener('click', async (e) => {
        const btn = e.target.closest('button[data-action]');
        if (!btn) return;
        const id = parseInt(btn.dataset.id, 10);
        const course = courses.find((c) => c.id === id);
        if (!course) return;
        if (btn.dataset.action === 'edit') {
            openCourseForm(course);
            return;
        }
        if (!(await confirmDialog(`Delete ${course.code} — ${course.title}?`,
                                  'Delete course', true))) return;
        const res = await adminApi('/api/admin/courses/' + id, 'DELETE');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not delete the course.'), 'error');
            return;
        }
        showToast('Course deleted.', 'success');
        loadCourses();
    });

    /* ---------- timetable & lecture halls ---------- */
    function renderHalls() {
        const manage = can('timetable:manage');
        $('hallsBody').innerHTML = timetableHalls.map((h) => `
            <tr>
                <td><strong>${escapeHtml(h.name)}</strong></td>
                <td>${escapeHtml(h.location || '—')}</td>
                <td>${h.capacity || '—'}</td>
                <td>${manage ? `<button type="button" class="admin-btn admin-btn-sm admin-btn-danger"
                        data-hall-action="delete" data-id="${h.id}">Delete</button>`
                        : '<span class="admin-cell-sub">—</span>'}</td>
            </tr>`).join('');
        $('hallsEmpty').hidden = timetableHalls.length > 0;
        $('hallsSummary').textContent = timetableHalls.length +
            (timetableHalls.length === 1 ? ' hall' : ' halls');
    }

    function renderTimetable() {
        const manage = can('timetable:manage');
        $('timetableBody').innerHTML = timetableSlots.map((s) => `
            <tr>
                <td>${escapeHtml(s.day_of_week)}</td>
                <td>${escapeHtml(s.start_time)} – ${escapeHtml(s.end_time)}</td>
                <td><strong>${escapeHtml(s.course_code)}</strong>
                    <span class="admin-cell-sub">${escapeHtml(s.course_title)}</span></td>
                <td>${escapeHtml(s.hall_name || 'Unallocated')}</td>
                <td>${escapeHtml(s.semester || '—')}</td>
                <td>${manage ? `<button type="button" class="admin-btn admin-btn-sm admin-btn-danger"
                        data-slot-action="delete" data-id="${s.id}">Delete</button>`
                        : '<span class="admin-cell-sub">—</span>'}</td>
            </tr>`).join('');
        $('timetableEmpty').hidden = timetableSlots.length > 0;
        $('timetableSummary').textContent = timetableSlots.length +
            (timetableSlots.length === 1 ? ' class a week' : ' classes a week');
    }

    function fillTimetableOptions() {
        $('slotCourse').innerHTML = '<option value="">Choose a course</option>' +
            timetableCourses.map((c) => `<option value="${c.id}">${escapeHtml(c.code)} — ${escapeHtml(c.title)}</option>`).join('');
        $('slotHall').innerHTML = '<option value="">Unallocated</option>' +
            timetableHalls.map((h) => `<option value="${h.id}">${escapeHtml(h.name)}</option>`).join('');
    }

    async function loadTimetable() {
        const res = await adminApi('/api/admin/timetable');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load the timetable.'), 'error');
            return;
        }
        timetableSlots = res.data.slots || [];
        timetableCourses = res.data.courses || [];
        timetableHalls = res.data.halls || [];
        fillTimetableOptions();
        renderHalls();
        renderTimetable();
    }

    function resetHallForm() {
        $('hallForm').reset();
        $('hallFormCard').hidden = true;
    }

    function resetSlotForm() {
        $('slotForm').reset();
        $('slotFormCard').hidden = true;
    }

    async function showTimetable() {
        setStaffWho();
        showView('timetableView');
        resetHallForm();
        resetSlotForm();
        await loadTimetable();
    }

    $('newHallBtn').addEventListener('click', () => {
        resetHallForm();
        $('hallFormCard').hidden = false;
        $('hallName').focus();
    });
    $('cancelHallBtn').addEventListener('click', resetHallForm);
    $('newSlotBtn').addEventListener('click', () => {
        resetSlotForm();
        $('slotFormCard').hidden = false;
        $('slotCourse').focus();
    });
    $('cancelSlotBtn').addEventListener('click', resetSlotForm);

    $('hallForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const payload = {
            name: $('hallName').value.trim(),
            location: $('hallLocation').value.trim(),
            capacity: $('hallCapacity').value || 0
        };
        if (!payload.name) {
            showToast('Give the hall a name.', 'error');
            return;
        }
        const btn = $('saveHallBtn');
        const original = btn.textContent;
        btn.textContent = 'Saving…';
        btn.disabled = true;
        const res = await adminApi('/api/admin/halls', 'POST', payload);
        btn.textContent = original;
        btn.disabled = false;
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the hall.'), 'error');
            return;
        }
        showToast('Hall added.', 'success');
        resetHallForm();
        loadTimetable();
    });

    $('slotForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const payload = {
            course_id: $('slotCourse').value || null,
            hall_id: $('slotHall').value || null,
            day_of_week: $('slotDay').value,
            start_time: $('slotStart').value,
            end_time: $('slotEnd').value,
            semester: $('slotSemester').value.trim()
        };
        if (!payload.course_id) {
            showToast('Pick a course for the class.', 'error');
            return;
        }
        if (!payload.start_time || !payload.end_time) {
            showToast('Give the class a start and end time.', 'error');
            return;
        }
        const btn = $('saveSlotBtn');
        const original = btn.textContent;
        btn.textContent = 'Saving…';
        btn.disabled = true;
        const res = await adminApi('/api/admin/timetable', 'POST', payload);
        btn.textContent = original;
        btn.disabled = false;
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not schedule the class.'), 'error');
            return;
        }
        showToast('Class scheduled.', 'success');
        resetSlotForm();
        loadTimetable();
    });

    $('hallsBody').addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-hall-action="delete"]');
        if (!btn) return;
        const hall = timetableHalls.find((h) => h.id === parseInt(btn.dataset.id, 10));
        if (!hall) return;
        if (!(await confirmDialog(`Delete ${hall.name}?`, 'Delete hall', true))) return;
        const res = await adminApi('/api/admin/halls/' + hall.id, 'DELETE');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not delete the hall.'), 'error');
            return;
        }
        showToast('Hall deleted.', 'success');
        loadTimetable();
    });

    $('timetableBody').addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-slot-action="delete"]');
        if (!btn) return;
        const slot = timetableSlots.find((s) => s.id === parseInt(btn.dataset.id, 10));
        if (!slot) return;
        if (!(await confirmDialog(
            `Remove ${slot.course_code} on ${slot.day_of_week} at ${slot.start_time}?`,
            'Remove class', true))) return;
        const res = await adminApi('/api/admin/timetable/' + slot.id, 'DELETE');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not remove the class.'), 'error');
            return;
        }
        showToast('Class removed.', 'success');
        loadTimetable();
    });

    /* ---------- exam invigilation ---------- */
    function renderInvigilation() {
        const manage = can('invigilation:manage');
        $('invigilationBody').innerHTML = invigilations.map((a) => `
            <tr>
                <td>${escapeHtml(a.exam_date)}</td>
                <td>${escapeHtml(a.exam_time)}</td>
                <td><strong>${escapeHtml(a.course_code)}</strong>
                    <span class="admin-cell-sub">${escapeHtml(a.exam_title)}</span></td>
                <td>${escapeHtml(a.hall_name || 'Unallocated')}</td>
                <td>${escapeHtml(a.staff_name)}
                    <span class="admin-cell-sub">${escapeHtml(a.staff_role)}</span></td>
                <td>${manage ? `<button type="button" class="admin-btn admin-btn-sm admin-btn-danger"
                        data-invigilation-action="delete" data-id="${a.id}">Delete</button>`
                        : '<span class="admin-cell-sub">—</span>'}</td>
            </tr>`).join('');
        $('invigilationEmpty').hidden = invigilations.length > 0;
        $('invigilationSummary').textContent = invigilations.length +
            (invigilations.length === 1 ? ' assignment' : ' assignments');
    }

    function fillInvigilationOptions() {
        $('invigilationExam').innerHTML = '<option value="">Choose an examination</option>' +
            invigilationExams.map((e) => `<option value="${e.id}">${escapeHtml(e.course_code)} — ${escapeHtml(e.title)} · ${escapeHtml(e.exam_date)} ${escapeHtml(e.exam_time)}</option>`).join('');
        $('invigilationStaff').innerHTML = '<option value="">Choose a staff member</option>' +
            invigilationStaff.map((s) => `<option value="${s.id}">${escapeHtml(s.name)} — ${escapeHtml(s.role)}</option>`).join('');
        $('invigilationHall').innerHTML = '<option value="">Unallocated</option>' +
            invigilationHalls.map((h) => `<option value="${h.id}">${escapeHtml(h.name)}</option>`).join('');
    }

    async function loadInvigilation() {
        const res = await adminApi('/api/admin/invigilation');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not load the invigilation roster.'), 'error');
            return;
        }
        invigilations = res.data.assignments || [];
        invigilationExams = res.data.exams || [];
        invigilationStaff = res.data.staff || [];
        invigilationHalls = res.data.halls || [];
        fillInvigilationOptions();
        renderInvigilation();
    }

    function resetInvigilationForm() {
        $('invigilationForm').reset();
        $('invigilationFormCard').hidden = true;
    }

    async function showInvigilation() {
        setStaffWho();
        showView('invigilationView');
        resetInvigilationForm();
        await loadInvigilation();
    }

    $('newInvigilationBtn').addEventListener('click', () => {
        resetInvigilationForm();
        $('invigilationFormCard').hidden = false;
        $('invigilationExam').focus();
    });
    $('cancelInvigilationBtn').addEventListener('click', resetInvigilationForm);

    $('invigilationForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const payload = {
            exam_id: $('invigilationExam').value || null,
            staff_id: $('invigilationStaff').value || null,
            hall_id: $('invigilationHall').value || null
        };
        if (!payload.exam_id) {
            showToast('Pick an examination.', 'error');
            return;
        }
        if (!payload.staff_id) {
            showToast('Pick an invigilator.', 'error');
            return;
        }
        const btn = $('saveInvigilationBtn');
        const original = btn.textContent;
        btn.textContent = 'Saving…';
        btn.disabled = true;
        const res = await adminApi('/api/admin/invigilation', 'POST', payload);
        btn.textContent = original;
        btn.disabled = false;
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not save the assignment.'), 'error');
            return;
        }
        showToast('Invigilator assigned.', 'success');
        resetInvigilationForm();
        loadInvigilation();
    });

    $('invigilationBody').addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-invigilation-action="delete"]');
        if (!btn) return;
        const assignment = invigilations.find((a) => a.id === parseInt(btn.dataset.id, 10));
        if (!assignment) return;
        if (!(await confirmDialog(
            `Remove ${assignment.staff_name} from ${assignment.exam_title}?`,
            'Remove assignment', true))) return;
        const res = await adminApi('/api/admin/invigilation/' + assignment.id, 'DELETE');
        if (res.status === 401) { sessionExpired(); return; }
        if (!res.ok) {
            showToast(messageOf(res, 'Could not remove the assignment.'), 'error');
            return;
        }
        showToast('Assignment removed.', 'success');
        loadInvigilation();
    });

    /* ---------- sidebar navigation ---------- */
    document.querySelectorAll('[data-nav]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const target = btn.dataset.nav;
            if (target === 'overview') showOverview();
            else if (target === 'students') showStudents();
            else if (target === 'admissions') showAdmissions();
            else if (target === 'attendance') showAttendance();
            else if (target === 'marks') showMarks();
            else if (target === 'courses') showCourses();
            else if (target === 'timetable') showTimetable();
            else if (target === 'invigilation') showInvigilation();
            else if (target === 'fees') showFees();
            else if (target === 'exams') showExams();
            else if (target === 'content') showContent();
        });
    });

    /* ---------- go ---------- */
    boot();
})();
