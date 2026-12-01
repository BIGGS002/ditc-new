/* DITC student portal — wired to the Flask API.
   The old hardcoded `studentDatabase` object is gone: every account now
   lives in SQLite, sessions are server-issued tokens, and exam answers
   are graded on the server (the answer key is never downloaded). */

(function () {
    'use strict';

    const escapeHtml = window.escapeHtml;
    const showToast = window.showToast;
    const api = window.api;

    const TOKEN_KEY = 'ditc_token';

    /* ---------- analytics helpers ----------
       PostHog loads with `defer` and only runs after consent, so these look
       the module up at call time. portal.js itself runs before those deferred
       scripts, so a call made that early (the session restore below) waits for
       the load event instead of being dropped. Everything is a no-op when
       analytics is off.

       The student ID is the PostHog distinct ID, which is what makes signup →
       sign-in → exam funnels and retention work. */
    function withAnalytics(fn) {
        if (window.ditcAnalytics) { fn(window.ditcAnalytics); return; }
        window.addEventListener('load', function () {
            if (window.ditcAnalytics) fn(window.ditcAnalytics);
        }, { once: true });
    }
    function track(event, properties) {
        withAnalytics(a => a.capture(event, properties));
    }
    function identifyStudent(student, method) {
        if (!student) return;
        withAnalytics(a => a.identify(student.student_id, {
            programme: student.programme,
            level: student.level,
            status: student.status,
            sign_in_method: method
        }));
    }
    function forgetStudent() {
        withAnalytics(a => a.reset());
    }

    const portalOverlay = document.getElementById('portalOverlay');
    let currentStudent = null;
    let currentExam = null;          // {id, title, course_code, ...}
    let examQuestions = [];          // [{id, question, options}]
    let examAnswers = {};            // {questionId: optionIndex}
    let currentQuestionIndex = 0;
    let examTimer = null;
    let timeRemaining = 0;
    let lastFocusedElement = null;

    /* ---------- focus trap ---------- */
    function trapFocus(container) {
        container.addEventListener('keydown', function handler(e) {
            if (e.key !== 'Tab') return;
            const focusables = container.querySelectorAll(
                'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])');
            const visible = Array.from(focusables).filter(el => el.offsetParent !== null);
            if (!visible.length) return;
            const first = visible[0], last = visible[visible.length - 1];
            if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
            else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
        });
    }
    if (portalOverlay) trapFocus(portalOverlay);

    /* ---------- open / close ---------- */
    function openStudentPortal(e) {
        if (e) e.preventDefault();
        lastFocusedElement = document.activeElement;
        portalOverlay.classList.add('active');
        document.body.style.overflow = 'hidden';
        // Already signed in? Skip the login screen.
        if (sessionStorage.getItem(TOKEN_KEY)) {
            loadDashboard();
        } else {
            showView('loginView');
            if (window.renderGoogleSignIn) window.renderGoogleSignIn();
        }
        setTimeout(() => {
            const btn = document.getElementById('portalCloseBtn');
            if (btn) btn.focus();
        }, 50);
    }

    function closeStudentPortal() {
        portalOverlay.classList.remove('active');
        document.body.style.overflow = 'auto';
        clearInterval(examTimer);
        if (lastFocusedElement) lastFocusedElement.focus();
    }

    const navLink = document.getElementById('portalNavLink');
    if (navLink) navLink.addEventListener('click', openStudentPortal);
    const footerLink = document.getElementById('portalFooterLink');
    if (footerLink) footerLink.addEventListener('click', openStudentPortal);
    const mobileLink = document.getElementById('portalMobileLink');
    if (mobileLink) mobileLink.addEventListener('click', openStudentPortal);
    const closeBtn = document.getElementById('portalCloseBtn');
    if (closeBtn) closeBtn.addEventListener('click', closeStudentPortal);
    if (portalOverlay) {
        portalOverlay.addEventListener('click', (e) => {
            if (e.target === portalOverlay) closeStudentPortal();
        });
    }

    // Escape closes whichever portal view is blocking the page.
    window.handleEscape = function () {
        if (portalOverlay && portalOverlay.classList.contains('active')) closeStudentPortal();
    };

    function showView(viewId) {
        document.querySelectorAll('.portal-view').forEach(v => v.classList.remove('active'));
        const el = document.getElementById(viewId);
        if (el) el.classList.add('active');
    }

    /* ---------- view switching ----------
       NOTE: these are bound by element id, NOT via inline onclick. The original
       markup used onclick="switchToSignup()" on an element whose id was also
       "switchToSignup" — inside an inline handler the element/form scope wins,
       so the id shadowed the function and threw "not a function". */
    window.switchToSignup = function () {
        showView('signupView');
        document.getElementById('signupForm').reset();
    };
    window.switchToLogin = function () {
        showView('loginView');
        document.getElementById('signupForm').reset();
        if (window.renderGoogleSignIn) window.renderGoogleSignIn();
    };
    const switchToSignupBtn = document.getElementById('switchToSignup');
    if (switchToSignupBtn) {
        switchToSignupBtn.addEventListener('click', window.switchToSignup);
    }
    const switchToLoginBtn = document.getElementById('switchToLogin');
    if (switchToLoginBtn) {
        switchToLoginBtn.addEventListener('click', window.switchToLogin);
    }

    /* ---------- forgot / reset password ---------- */
    const forgotLink = document.getElementById('forgotPasswordLink');
    if (forgotLink) {
        forgotLink.addEventListener('click', function (e) {
            e.preventDefault();
            showView('resetView');
            const form = document.getElementById('resetForm');
            if (form) form.reset();
        });
    }
    const resetBackBtn = document.getElementById('resetBackToLogin');
    if (resetBackBtn) {
        resetBackBtn.addEventListener('click', window.switchToLogin);
    }

    async function handleResetPassword(e) {
        e.preventDefault();
        const g = id => document.getElementById(id).value.trim();
        const studentId = g('resetStudentId');
        const email = g('resetEmail');
        const password = document.getElementById('resetPassword').value;
        const confirm = document.getElementById('resetConfirmPassword').value;

        if (!studentId || !email || !password || !confirm) {
            showToast('Please fill in all fields', 'error');
            return;
        }
        if (password.length < 6) {
            showToast('Password must be at least 6 characters', 'error');
            return;
        }
        if (password !== confirm) {
            showToast('Passwords do not match', 'error');
            return;
        }

        const btn = document.getElementById('resetSubmitBtn');
        const original = btn.textContent;
        btn.textContent = 'Resetting...';
        btn.disabled = true;

        const res = await api('/api/auth/reset-password', 'POST', {
            student_id: studentId, email: email,
            password: password, confirm_password: confirm
        });

        btn.textContent = original;
        btn.disabled = false;

        if (!res.ok) {
            showToast((res.data && res.data.message) || 'Could not reset the password.', 'error');
            return;
        }
        // The server invalidated any existing session for this account.
        sessionStorage.removeItem(TOKEN_KEY);
        currentStudent = null;
        showToast('Password reset! Please sign in with your new password.', 'success');
        window.switchToLogin();
        document.getElementById('loginForm').reset();
    }
    const resetForm = document.getElementById('resetForm');
    if (resetForm) resetForm.addEventListener('submit', handleResetPassword);

    /* ---------- login: password, then one-time code ----------
       POST /api/auth/login only checks the password and sends a 6-digit code to
       the account's email or phone; the token is issued by /api/auth/verify-otp. */
    let pendingOtp = null;   // { challenge, channel, destination }

    function finishSignIn(payload, method) {
        sessionStorage.setItem(TOKEN_KEY, payload.token);
        currentStudent = payload.student;
        identifyStudent(currentStudent, method);
        track('student_signed_in', { method: method });
        showToast('Welcome back, ' + currentStudent.first_name + '!', 'success');
        loadDashboard();
    }

    function showDevCode(data) {
        const dev = document.getElementById('otpDevCode');
        if (!dev) return;
        if (data && data.dev_code) {
            dev.textContent = 'No email/SMS service is configured yet, so your code is ' +
                data.dev_code + '.';
            dev.hidden = false;
        } else {
            dev.textContent = '';
            dev.hidden = true;
        }
    }

    function showOtpStep(data) {
        pendingOtp = {
            challenge: data.challenge,
            channel: data.channel,
            destination: data.destination
        };
        const channelLabel = document.getElementById('otpChannel');
        if (channelLabel) channelLabel.textContent = data.channel === 'sms' ? 'text message' : 'email';
        const dest = document.getElementById('otpDestination');
        if (dest) dest.textContent = data.destination || 'your account';
        showDevCode(data);
        const input = document.getElementById('otpCode');
        if (input) input.value = '';
        showView('otpView');
        if (input) setTimeout(() => input.focus(), 50);
        showToast(data.message || 'Enter the code we sent you', 'success');
    }

    async function loginStudent(e) {
        e.preventDefault();
        const identifier = document.getElementById('studentId').value.trim();
        const password = document.getElementById('password').value;
        if (!identifier || !password) {
            showToast('Please enter your Student ID, email or phone and your password', 'error');
            return;
        }
        const btn = document.querySelector('#loginForm button[type="submit"]');
        const original = btn.textContent;
        btn.textContent = 'Checking...';
        btn.disabled = true;

        const res = await api('/api/auth/login', 'POST', {
            identifier: identifier, password: password
        });

        btn.textContent = original;
        btn.disabled = false;

        if (!res.ok) {
            showToast((res.data && res.data.message) || 'Invalid login details', 'error');
            return;
        }
        if (res.data && res.data.otp_required) {
            showOtpStep(res.data);
            return;
        }
        // Server without the code step (older build) still signs in directly.
        finishSignIn(res.data, 'password');
    }
    document.getElementById('loginForm').addEventListener('submit', loginStudent);

    async function handleVerifyOtp(e) {
        e.preventDefault();
        if (!pendingOtp) {
            showToast('Please sign in again.', 'error');
            window.switchToLogin();
            return;
        }
        const input = document.getElementById('otpCode');
        const code = (input.value || '').replace(/\D/g, '');
        if (code.length !== 6) {
            showToast('Enter the 6-digit code we sent you', 'error');
            return;
        }
        const btn = document.getElementById('otpSubmitBtn');
        const original = btn.textContent;
        btn.textContent = 'Verifying...';
        btn.disabled = true;

        const res = await api('/api/auth/verify-otp', 'POST', {
            challenge: pendingOtp.challenge, code: code
        });

        btn.textContent = original;
        btn.disabled = false;

        if (!res.ok) {
            showToast((res.data && res.data.message) || 'That code was not accepted.', 'error');
            if (input) input.select();
            return;
        }
        pendingOtp = null;
        finishSignIn(res.data, 'password+otp');
    }

    async function handleResendOtp(e) {
        if (e) e.preventDefault();
        if (!pendingOtp) {
            window.switchToLogin();
            return;
        }
        const res = await api('/api/auth/resend-otp', 'POST', {
            challenge: pendingOtp.challenge
        });
        if (!res.ok) {
            showToast((res.data && res.data.message) || 'Could not resend the code.', 'error');
            return;
        }
        showDevCode(res.data);
        const input = document.getElementById('otpCode');
        if (input) { input.value = ''; input.focus(); }
        showToast((res.data && res.data.message) || 'A new code was sent.', 'success');
    }

    const otpForm = document.getElementById('otpForm');
    if (otpForm) otpForm.addEventListener('submit', handleVerifyOtp);
    const otpResendBtn = document.getElementById('otpResendBtn');
    if (otpResendBtn) otpResendBtn.addEventListener('click', handleResendOtp);
    const otpBackBtn = document.getElementById('otpBackToLogin');
    if (otpBackBtn) {
        otpBackBtn.addEventListener('click', function () {
            pendingOtp = null;
            window.switchToLogin();
        });
    }

    /* ---------- google sign-in ----------
       The GSI script tag (rendered only when the server has GOOGLE_CLIENT_ID)
       hands us a credential; the server verifies it before any session exists. */
    const googleButton = document.getElementById('googleButton');
    if (googleButton) {
        const gsiScript = document.querySelector('script[data-client-id]');
        const clientId = gsiScript ? gsiScript.getAttribute('data-client-id') : '';

        function showGoogleError(message) {
            const el = document.getElementById('googleError');
            if (!el) return;
            el.textContent = message;
            el.style.display = 'block';
        }

        async function handleGoogleCredential(response) {
            const res = await api('/api/auth/google', 'POST', {
                credential: response && response.credential
            });
            if (!res.ok) {
                showGoogleError((res.data && res.data.message) ||
                    'Google sign-in failed. Please try again.');
                return;
            }
            sessionStorage.setItem(TOKEN_KEY, res.data.token);
            currentStudent = res.data.student;
            identifyStudent(currentStudent, 'google');
            if (res.data.created) {
                track('student_signed_up', { method: 'google' });
            } else {
                track('student_signed_in', { method: 'google' });
            }
            showToast('Welcome, ' + currentStudent.first_name + '!', 'success');
            if (res.data.created) showToast('Your account was created with Google sign-in.', 'success');
            loadDashboard();
        }

        function renderGoogleButton() {
            if (!window.google || !window.google.accounts || !window.google.accounts.id) return;
            window.google.accounts.id.initialize({
                client_id: clientId,
                callback: handleGoogleCredential
            });
            window.google.accounts.id.renderButton(googleButton, {
                theme: 'outline', size: 'large', text: 'signin_with', width: 280
            });
        }

        /* GSI sizes the button from its container at call time, and the login view is
           hidden when this script first runs — so a render here can produce nothing.
           Expose a hook the portal calls each time the login view is shown. */
        window.renderGoogleSignIn = function () {
            if (googleButton.children.length) return;
            setTimeout(renderGoogleButton, 0);   // don't block the portal opening
        };

        if (window.google && window.google.accounts) {
            renderGoogleButton();
        } else if (gsiScript) {
            gsiScript.addEventListener('load', renderGoogleButton);
        }
    }

    /* ---------- signup ---------- */
    async function handleSignup(e) {
        e.preventDefault();
        const g = id => document.getElementById(id).value.trim();
        const firstName = g('signupFirstName');
        const lastName = g('signupLastName');
        const email = g('signupEmail');
        const studentId = g('signupStudentId');
        const programme = g('signupProgramme');
        const password = document.getElementById('signupPassword').value;
        const confirm = document.getElementById('signupConfirmPassword').value;

        if (!firstName || !lastName || !email || !studentId || !programme || !password || !confirm) {
            showToast('Please fill in all fields', 'error');
            return;
        }
        if (password.length < 6) {
            showToast('Password must be at least 6 characters', 'error');
            return;
        }
        if (password !== confirm) {
            showToast('Passwords do not match', 'error');
            return;
        }
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
            showToast('Please enter a valid email', 'error');
            return;
        }

        const btn = document.getElementById('signupSubmitBtn');
        const original = btn.textContent;
        btn.textContent = 'Creating account...';
        btn.disabled = true;

        const res = await api('/api/auth/signup', 'POST', {
            first_name: firstName, last_name: lastName, email: email,
            student_id: studentId, programme: programme,
            password: password, confirm_password: confirm
        });

        btn.textContent = original;
        btn.disabled = false;

        if (!res.ok) {
            showToast((res.data && res.data.message) || 'Could not create the account.', 'error');
            return;
        }

        sessionStorage.setItem(TOKEN_KEY, res.data.token);
        currentStudent = res.data.student;
        identifyStudent(currentStudent, 'password');
        track('student_signed_up', { method: 'password', programme: currentStudent.programme });
        showToast('Account created successfully!', 'success');
        loadDashboard();
    }
    document.getElementById('signupForm').addEventListener('submit', handleSignup);

    /* ---------- dashboard ---------- */
    async function loadDashboard() {
        showView('dashboardView');
        document.getElementById('logoutBtn').style.display = 'inline-block';

        // Profile first so the header has a name even if a later call is slow.
        const prof = await api('/api/student/profile');
        if (prof.status === 401) { resetSession(); return; }
        if (prof.ok) {
            currentStudent = prof.data.student;
            renderProfile(currentStudent);
        }

        const [grades, history, exams] = await Promise.all([
            api('/api/student/grades'),
            api('/api/student/history'),
            api('/api/exams')
        ]);

        renderGrades(grades.ok ? grades.data.grades : []);
        renderHistory(history.ok ? history.data.history : []);
        renderExams(exams.ok ? exams.data.exams : []);
        activateTab('exams');
    }

    function renderProfile(s) {
        const set = (id, val) => {
            const el = document.getElementById(id);
            if (el) el.textContent = val || '-';
        };
        const name = s.name || (s.first_name + ' ' + s.last_name);
        set('studentName', s.first_name || name);
        set('displayStudentId', s.student_id);
        set('dispName', name);
        set('dispId', s.student_id);
        set('dispEmail', s.email);
        set('dispPhone', s.phone);
        set('dispProgramme', s.programme);
        set('dispLevel', s.level);
        set('dispStatus', s.status);
        const enrol = document.getElementById('dispEnrollment');
        if (enrol) {
            enrol.textContent = s.enrollment_date
                ? new Date(s.enrollment_date).toLocaleDateString()
                : '-';
        }
    }

    function renderGrades(grades) {
        const body = document.getElementById('gradesTableBody');
        if (!grades.length) {
            body.innerHTML = '<tr><td colspan="5" style="text-align:center;color:var(--gray);">' +
                'No grades recorded yet.</td></tr>';
            return;
        }
        body.innerHTML = grades.map(g =>
            '<tr>' +
            '<td>' + escapeHtml(g.course_code) + '</td>' +
            '<td>' + escapeHtml(g.course_name) + '</td>' +
            '<td><span class="grade-badge grade-' + escapeHtml(g.grade) + '">' +
                escapeHtml(g.grade) + '</span></td>' +
            '<td>' + escapeHtml(g.percentage) + '%</td>' +
            '<td><span style="color:#155724;font-weight:600;">' +
                escapeHtml(g.status) + '</span></td>' +
            '</tr>').join('');
    }

    function renderHistory(history) {
        const el = document.getElementById('historyTimeline');
        if (!history.length) {
            el.innerHTML = '<p style="text-align:center;color:var(--gray);">' +
                'No academic history yet.</p>';
            return;
        }
        el.innerHTML = history.map(item =>
            '<div class="history-item"><div class="history-content">' +
            '<div class="history-date">' +
                new Date(item.event_date).toLocaleDateString() + '</div>' +
            '<div class="history-title">' + escapeHtml(item.title) + '</div>' +
            '<div class="history-description">' + escapeHtml(item.description) + '</div>' +
            '</div></div>').join('');
    }

    function renderExams(exams) {
        const list = document.getElementById('examsList');
        if (!exams.length) {
            list.innerHTML = '<p style="text-align:center;color:var(--gray);">' +
                'No exams scheduled.</p>';
            return;
        }
        list.innerHTML = exams.map(exam => {
            let statusClass = 'status-' + exam.status;
            let statusText = exam.status.charAt(0).toUpperCase() + exam.status.slice(1);
            let actionBtn = '';

            if (exam.status === 'completed') {
                statusClass = 'status-completed';
                statusText = exam.score !== null && exam.score !== undefined
                    ? 'Completed - Score: ' + exam.score + '%'
                    : 'Completed';
            } else if (exam.status === 'available' && exam.question_count > 0) {
                actionBtn = '<div class="exam-action">' +
                    '<button data-exam-id="' + exam.id + '" class="start-exam-btn">' +
                    'Start Exam</button></div>';
            }

            return '<div class="exam-card">' +
                '<div class="exam-header"><div>' +
                '<div class="exam-title">' + escapeHtml(exam.title) + '</div>' +
                '<div style="font-size:0.9rem;color:var(--gray);margin-top:0.3rem;">' +
                    escapeHtml(exam.course_code) + '</div>' +
                '</div><div class="exam-status ' + statusClass + '">' +
                escapeHtml(statusText) + '</div></div>' +
                '<div class="exam-details">' +
                '<div><strong>Date:</strong> ' +
                    new Date(exam.exam_date).toLocaleDateString() + '</div>' +
                '<div><strong>Time:</strong> ' + escapeHtml(exam.exam_time) + '</div>' +
                '<div><strong>Duration:</strong> ' + exam.duration_min + ' minutes</div>' +
                '<div><strong>Questions:</strong> ' + exam.question_count + '</div>' +
                '</div>' + actionBtn + '</div>';
        }).join('');

        list.querySelectorAll('.start-exam-btn').forEach(btn => {
            btn.addEventListener('click', () => startExam(Number(btn.dataset.examId)));
        });
    }

    /* ---------- tabs ---------- */
    function activateTab(tab) {
        const examsBtn = document.getElementById('tabExams');
        const historyBtn = document.getElementById('tabHistory');
        const active = { color: 'var(--navy)', borderBottom: '3px solid var(--orange)', marginBottom: '-2px' };
        const inactive = { color: 'var(--gray)', borderBottom: 'none', marginBottom: '0' };
        const isExams = tab === 'exams';
        Object.assign(examsBtn.style, isExams ? active : inactive);
        Object.assign(historyBtn.style, isExams ? inactive : active);
        examsBtn.setAttribute('aria-selected', String(isExams));
        historyBtn.setAttribute('aria-selected', String(!isExams));
        document.getElementById('examsTab').style.display = isExams ? 'block' : 'none';
        document.getElementById('historyTab').style.display = isExams ? 'none' : 'block';
    }
    document.getElementById('tabExams').addEventListener('click', () => activateTab('exams'));
    document.getElementById('tabHistory').addEventListener('click', () => activateTab('history'));

    /* ---------- exam taking ---------- */
    async function startExam(examId) {
        const res = await api('/api/exams/' + examId + '/questions');
        if (!res.ok) {
            showToast((res.data && res.data.message) || 'Could not load exam.', 'error');
            return;
        }
        currentExam = { id: examId };
        examQuestions = res.data.questions;
        examAnswers = {};
        currentQuestionIndex = 0;

        // Duration comes from the exam list rendered on the dashboard.
        const card = document.querySelector('[data-exam-id="' + examId + '"]');
        let duration = 60;
        if (card) {
            const details = card.closest('.exam-card').querySelectorAll('.exam-details div');
            const durText = details[2] ? details[2].textContent : '';
            const m = durText.match(/(\d+)/);
            if (m) duration = parseInt(m[1], 10);
            document.getElementById('examTitleTaking').textContent =
                card.closest('.exam-card').querySelector('.exam-title').textContent;
            document.getElementById('examCourse').textContent =
                card.closest('.exam-card').querySelectorAll('.exam-header div')[1].textContent;
        }

        timeRemaining = duration * 60;
        displayQuestion(0);
        startExamTimer();
        showView('examView');
        track('exam_started', { exam_id: examId, question_count: examQuestions.length });
    }
    window.startExam = startExam;

    function renderQuestionDots() {
        const dots = document.getElementById('questionDots');
        dots.innerHTML = examQuestions.map((q, i) =>
            '<button class="qdot' +
            (examAnswers[q.id] !== undefined ? ' answered' : '') +
            (i === currentQuestionIndex ? ' current' : '') +
            '" data-index="' + i + '" aria-label="Go to question ' + (i + 1) + '">' +
            (i + 1) + '</button>').join('');
        dots.querySelectorAll('.qdot').forEach(d => {
            d.addEventListener('click', () => displayQuestion(Number(d.dataset.index)));
        });
    }

    function displayQuestion(index) {
        const question = examQuestions[index];
        if (!question) return;
        currentQuestionIndex = index;

        const container = document.getElementById('questionsContainer');
        container.innerHTML =
            '<div class="question-container">' +
            '<div class="question-number">Question ' + (index + 1) + '</div>' +
            '<div class="question-text">' + escapeHtml(question.question) + '</div>' +
            '<div class="options">' +
            question.options.map((option, i) =>
                '<label class="option' +
                (examAnswers[question.id] === i ? ' selected' : '') + '">' +
                '<input type="radio" name="answer" value="' + i + '"' +
                (examAnswers[question.id] === i ? ' checked' : '') + '>' +
                escapeHtml(option) + '</label>').join('') +
            '</div></div>';

        container.querySelectorAll('input[name="answer"]').forEach(input => {
            input.addEventListener('change', () => {
                examAnswers[question.id] = Number(input.value);
                renderQuestionDots();
            });
        });

        const total = examQuestions.length;
        document.getElementById('questionProgress').textContent =
            'Question ' + (index + 1) + ' of ' + total;
        document.getElementById('prevBtn').style.display = index > 0 ? 'block' : 'none';
        document.getElementById('nextBtn').style.display =
            index < total - 1 ? 'block' : 'none';
        document.getElementById('submitBtn').style.display =
            index === total - 1 ? 'block' : 'none';
        renderQuestionDots();
    }

    document.getElementById('prevBtn').addEventListener('click', () => {
        if (currentQuestionIndex > 0) displayQuestion(currentQuestionIndex - 1);
    });
    document.getElementById('nextBtn').addEventListener('click', () => {
        if (currentQuestionIndex < examQuestions.length - 1) {
            displayQuestion(currentQuestionIndex + 1);
        }
    });

    function startExamTimer() {
        const display = document.getElementById('examTimer');
        display.classList.remove('timer-warning');
        clearInterval(examTimer);
        examTimer = setInterval(() => {
            timeRemaining--;
            const minutes = Math.floor(timeRemaining / 60);
            const seconds = timeRemaining % 60;
            display.textContent = minutes + ':' + String(seconds).padStart(2, '0');
            if (timeRemaining <= 300) display.classList.add('timer-warning');
            if (timeRemaining <= 0) { clearInterval(examTimer); submitExam(); }
        }, 1000);
    }

    window.submitExam = async function () {
        if (!currentExam) return;
        clearInterval(examTimer);

        const answered = Object.keys(examAnswers).length;
        if (answered < examQuestions.length) {
            const ok = window.confirm(
                'You have answered ' + answered + ' of ' + examQuestions.length +
                ' questions. Submit anyway?');
            if (!ok) { startExamTimer(); return; }
        }

        const res = await api('/api/exams/' + currentExam.id + '/submit', 'POST', {
            answers: examAnswers
        });

        if (!res.ok) {
            showToast((res.data && res.data.message) || 'Could not submit exam.', 'error');
            return;
        }

        const pct = res.data.percentage;
        const message = res.data.passed
            ? 'Congratulations! You scored ' + pct + '% (' +
              res.data.score + '/' + res.data.total + ' correct).'
            : 'You scored ' + pct + '% (' + res.data.score + '/' +
              res.data.total + ' correct). Study hard for the next attempt!';
        document.getElementById('completionMessage').textContent = message;
        showView('completedView');
        track('exam_submitted', {
            exam_id: currentExam.id,
            percentage: pct,
            passed: res.data.passed
        });
    };

    window.backToDashboard = function () {
        currentExam = null;
        examQuestions = [];
        examAnswers = {};
        currentQuestionIndex = 0;
        clearInterval(examTimer);
        loadDashboard();
    };
    const backBtn = document.getElementById('backToDashboardBtn');
    if (backBtn) backBtn.addEventListener('click', window.backToDashboard);

    const submitExamBtn = document.getElementById('submitBtn');
    if (submitExamBtn) submitExamBtn.addEventListener('click', window.submitExam);;

    /* ---------- logout ---------- */
    function resetSession() {
        sessionStorage.removeItem(TOKEN_KEY);
        currentStudent = null;
        document.getElementById('logoutBtn').style.display = 'none';
        document.getElementById('studentId').value = '';
        document.getElementById('password').value = '';
        showView('loginView');
    }

    window.logoutStudent = async function () {
        await api('/api/auth/logout', 'POST', {});
        track('student_signed_out');
        forgetStudent();
        resetSession();
        showToast('You have been logged out.', 'success');
    };
    const logoutBtn = document.getElementById('logoutBtn');
    if (logoutBtn) logoutBtn.addEventListener('click', window.logoutStudent);

    /* Consent can be granted mid-visit from the banner. analytics.js announces
       when the SDK actually starts, so a student who is already signed in gets
       identified at that point instead of waiting for the next sign-in. */
    document.addEventListener('ditc:analytics-started', function () {
        if (currentStudent) identifyStudent(currentStudent, 'session');
    });

    /* ---------- session restore on load ---------- */
    if (sessionStorage.getItem(TOKEN_KEY)) {
        api('/api/auth/me').then(res => {
            if (res.ok) {
                currentStudent = res.data.student;
                // Leaving the portal closed, but pre-filling the nav state
                // so a returning student lands straight in the dashboard.
                identifyStudent(currentStudent, 'session');
            } else {
                sessionStorage.removeItem(TOKEN_KEY);
            }
        });
    }
})();
