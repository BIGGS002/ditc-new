/* DITC — site behaviour: menu, search, reveals, toasts, and the three
   public forms (contact, application, event booking) wired to the API.
   No data is stored in localStorage any more — everything POSTs to Flask. */

(function () {
    'use strict';

    /* ---------- utilities ---------- */
    function escapeHtml(str) {
        return String(str)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }
    window.escapeHtml = escapeHtml;

    const toastContainer = document.getElementById('toastContainer');
    function showToast(message, type) {
        if (!toastContainer) return;
        const toast = document.createElement('div');
        toast.className = 'toast' + (type ? ' toast-' + type : '');
        toast.textContent = message;
        toastContainer.appendChild(toast);
        setTimeout(() => toast.remove(), 4500);
    }
    window.showToast = showToast;

    /* ---------- API helper ---------- */
    // Same-origin: the Flask server that renders this page also serves /api.
    async function api(path, method, data) {
        const options = {
            method: method || 'GET',
            headers: { 'Content-Type': 'application/json' },
            cache: 'no-store'   // never show a cached copy of news/events
        };
        const token = sessionStorage.getItem('ditc_token');
        if (token) options.headers['Authorization'] = 'Bearer ' + token;
        if (data) options.body = JSON.stringify(data);

        const res = await fetch(path, options);
        let payload = null;
        try { payload = await res.json(); } catch (e) { /* non-JSON response */ }
        return { ok: res.ok, status: res.status, data: payload };
    }
    window.api = api;

    /* ---------- analytics helper ----------
       static/js/analytics.js loads with `defer`, so resolve it at call time
       instead of binding it once. It is a no-op when PostHog is not
       configured or the visitor has not accepted analytics. */
    function track(event, properties) {
        if (window.ditcAnalytics) window.ditcAnalytics.capture(event, properties);
    }

    /* ---------- PDF resources ---------- */
    window.downloadResource = function (filename) {
        const link = document.createElement('a');
        link.href = 'pdfs/' + filename;
        link.download = filename;
        link.style.display = 'none';
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        showToast('Downloading: ' + filename, 'success');
    };

    /* ---------- mobile menu ---------- */
    const mobileMenuBtn = document.getElementById('mobileMenuBtn');
    const mobileMenu = document.getElementById('mobileMenu');
    if (mobileMenuBtn && mobileMenu) {
        mobileMenuBtn.addEventListener('click', () => {
            const open = mobileMenu.classList.toggle('active');
            mobileMenuBtn.setAttribute('aria-expanded', String(open));
            mobileMenuBtn.textContent = open ? '✕' : '☰';
        });
        mobileMenu.querySelectorAll('a').forEach(link => {
            link.addEventListener('click', () => {
                mobileMenu.classList.remove('active');
                mobileMenuBtn.setAttribute('aria-expanded', 'false');
                mobileMenuBtn.textContent = '☰';
            });
        });
    }

    /* ---------- scroll reveal ---------- */
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const revealEls = document.querySelectorAll('.fade-in');
    if (!reduceMotion && 'IntersectionObserver' in window) {
        const observer = new IntersectionObserver((entries) => {
            entries.forEach(e => { if (e.isIntersecting) e.target.classList.add('visible'); });
        }, { threshold: 0.1, rootMargin: '0px 0px -50px 0px' });
        revealEls.forEach(el => observer.observe(el));
    } else {
        revealEls.forEach(el => el.classList.add('visible'));
    }

    /* ---------- animated hero counters ---------- */
    const counters = document.querySelectorAll('.stat-number[data-count]');
    if (!reduceMotion && 'IntersectionObserver' in window && counters.length) {
        const counterObserver = new IntersectionObserver((entries) => {
            entries.forEach(entry => {
                if (!entry.isIntersecting) return;
                const el = entry.target;
                const target = parseInt(el.dataset.count, 10);
                const suffix = el.textContent.replace(/[0-9]/g, '');
                let current = 0;
                const step = Math.max(1, Math.ceil(target / 40));
                const tick = () => {
                    current = Math.min(target, current + step);
                    el.textContent = current + suffix;
                    if (current < target) requestAnimationFrame(tick);
                };
                requestAnimationFrame(tick);
                counterObserver.unobserve(el);
            });
        }, { threshold: 0.5 });
        counters.forEach(el => counterObserver.observe(el));
    }

    /* ---------- contact form ---------- */
    const contactForm = document.getElementById('contactForm');
    if (contactForm) {
        contactForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const nameGroup = document.getElementById('contactName').closest('.form-group');
            const emailGroup = document.getElementById('contactEmail').closest('.form-group');
            nameGroup.classList.remove('invalid');
            emailGroup.classList.remove('invalid');

            const name = document.getElementById('contactName').value.trim();
            const email = document.getElementById('contactEmail').value.trim();
            let valid = true;
            if (!name) { nameGroup.classList.add('invalid'); valid = false; }
            if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
                emailGroup.classList.add('invalid'); valid = false;
            }
            if (!valid) return;

            const res = await api('/api/contact', 'POST', {
                name: name,
                email: email,
                phone: document.getElementById('contactPhone').value.trim(),
                programme: document.getElementById('contactProgramme').value,
                message: document.getElementById('contactMessage').value.trim()
            });

            if (res.ok) {
                contactForm.reset();
                showToast('Thank you for your message! We will get back to you soon.', 'success');
            } else {
                showToast((res.data && res.data.message) || 'Could not send message.', 'error');
            }
        });
    }

    /* ---------- site search ---------- */
    const searchOverlay = document.getElementById('searchOverlay');
    const searchInput = document.getElementById('searchInput');
    const searchResults = document.getElementById('searchResults');
    const searchEmpty = document.getElementById('searchEmpty');
    const searchableSections = Array.from(document.querySelectorAll('section[id]'))
        .map(s => ({
            id: s.id,
            title: (s.querySelector('.section-title') || {}).textContent || s.id,
            text: s.textContent
        }));

    function openSearch() {
        if (!searchOverlay) return;
        searchOverlay.classList.add('active');
        searchInput.value = '';
        searchResults.innerHTML = '';
        searchEmpty.hidden = true;
        searchInput.focus();
    }
    function closeSearch() { if (searchOverlay) searchOverlay.classList.remove('active'); }

    const searchNav = document.getElementById('searchNavLink');
    if (searchNav) searchNav.addEventListener('click', (e) => { e.preventDefault(); openSearch(); });
    const searchMobile = document.getElementById('searchMobileLink');
    if (searchMobile) searchMobile.addEventListener('click', (e) => { e.preventDefault(); openSearch(); });
    const searchClose = document.getElementById('searchCloseBtn');
    if (searchClose) searchClose.addEventListener('click', closeSearch);
    if (searchOverlay) {
        searchOverlay.addEventListener('click', (e) => { if (e.target === searchOverlay) closeSearch(); });
        searchInput.addEventListener('input', () => {
            const q = searchInput.value.trim().toLowerCase();
            searchResults.innerHTML = '';
            if (q.length < 2) { searchEmpty.hidden = true; return; }
            const matches = searchableSections
                .filter(s => s.text.toLowerCase().includes(q)).slice(0, 8);
            searchEmpty.hidden = matches.length > 0;
            matches.forEach(m => {
                const a = document.createElement('a');
                a.href = '#' + m.id;
                a.className = 'search-result';
                a.innerHTML = '<strong>' + escapeHtml(m.title) + '</strong>' +
                              '<span>Jump to this section</span>';
                a.addEventListener('click', closeSearch);
                searchResults.appendChild(a);
            });
        });
    }

    /* ---------- application modal ---------- */
    window.openApplicationModal = function () {
        const modal = document.getElementById('applicationModal');
        if (!modal) return;
        modal.classList.add('active');
        document.body.style.overflow = 'hidden';
        track('application_form_opened');
    };

    // Apply Now in the mobile drawer opens the same application modal as
    // the desktop header button.
    const applyMobile = document.getElementById('applyMobileLink');
    if (applyMobile) applyMobile.addEventListener('click', (e) => {
        e.preventDefault();
        window.openApplicationModal();
        const menu = document.getElementById('mobileMenu');
        const btn = document.getElementById('mobileMenuBtn');
        if (menu) menu.classList.remove('active');
        if (btn) btn.setAttribute('aria-expanded', 'false');
    });

    window.closeApplicationModal = function () {
        const modal = document.getElementById('applicationModal');
        if (!modal) return;
        modal.classList.remove('active');
        document.body.style.overflow = 'auto';
        const form = document.getElementById('applicationForm');
        if (form) form.reset();
        const formView = document.getElementById('formView');
        if (formView) formView.style.display = 'block';
        const success = document.getElementById('successView');
        if (success) success.classList.remove('active');
        document.querySelectorAll('.form-error').forEach(el => el.textContent = '');
    };

    const applicationModal = document.getElementById('applicationModal');
    if (applicationModal) {
        applicationModal.addEventListener('click', function (e) {
            if (e.target === this) window.closeApplicationModal();
        });
    }

    /* ---------- application submission ---------- */
    window.submitApplication = async function (event) {
        event.preventDefault();
        const val = id => (document.getElementById(id).value || '').trim();

        const firstName = val('firstName');
        const lastName = val('lastName');
        const email = val('email');
        const phone = val('phone');
        const country = val('country');
        const programme = val('programme');
        const message = val('message');
        const terms = document.getElementById('terms').checked;

        document.querySelectorAll('.form-error').forEach(el => el.textContent = '');

        const setErr = (id, msg) => { document.getElementById(id + '-error').textContent = msg; };
        let hasErrors = false;
        if (!firstName) { setErr('firstName', 'First name is required'); hasErrors = true; }
        if (!lastName) { setErr('lastName', 'Last name is required'); hasErrors = true; }
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) { setErr('email', 'Valid email is required'); hasErrors = true; }
        if (!phone) { setErr('phone', 'Phone number is required'); hasErrors = true; }
        if (!country) { setErr('country', 'Please select a country'); hasErrors = true; }
        if (!programme) { setErr('programme', 'Please select a programme'); hasErrors = true; }
        if (!terms) { setErr('terms', 'You must agree to terms & conditions'); hasErrors = true; }
        if (hasErrors) return;

        const submitBtn = document.querySelector('.form-submit');
        const originalText = submitBtn.textContent;
        submitBtn.textContent = 'Submitting...';
        submitBtn.disabled = true;

        const res = await api('/api/applications/submit', 'POST', {
            first_name: firstName, last_name: lastName, email: email,
            phone: phone, country: country, programme: programme,
            message: message, terms: true
        });

        submitBtn.textContent = originalText;
        submitBtn.disabled = false;

        if (res.ok) {
            document.getElementById('confirmEmail').textContent = email;
            document.getElementById('formView').style.display = 'none';
            document.getElementById('successView').classList.add('active');
            showToast('Application submitted successfully!', 'success');
            track('application_submitted', { programme: programme, country: country });
            setTimeout(window.closeApplicationModal, 5000);
        } else {
            showToast((res.data && res.data.message) || 'Failed to submit application.', 'error');
        }
    };

    /* ---------- event booking modal ---------- */
    let currentEventForBooking = null;

    function openVisitorBooking(eventName) {
        currentEventForBooking = eventName;
        const modal = document.getElementById('visitorBookingModal');
        if (!modal) return;
        const form = document.getElementById('visitorBookingForm');
        if (form) form.reset();
        document.getElementById('visitorEventName').value = eventName;
        modal.classList.add('active');
        document.querySelectorAll('.visitor-form-error').forEach(el => el.textContent = '');
        document.getElementById('visitorFirstName').focus();
    }

    window.closeVisitorBooking = function () {
        const modal = document.getElementById('visitorBookingModal');
        if (!modal) return;
        modal.classList.remove('active');
        const form = document.getElementById('visitorBookingForm');
        if (form) form.reset();
        currentEventForBooking = null;
    };

    window.registerEvent = function (eventName) {
        openVisitorBooking(eventName);
    };

    window.submitVisitorBooking = async function (event) {
        event.preventDefault();
        const val = id => (document.getElementById(id).value || '').trim();

        const firstName = val('visitorFirstName');
        const lastName = val('visitorLastName');
        const email = val('visitorEmail');
        const phone = val('visitorPhone');
        const country = val('visitorCountry');
        const seats = val('visitorNumberOfSeats');
        const eventName = val('visitorEventName');
        const agree = document.getElementById('visitorAgreeTerms').checked;

        document.querySelectorAll('.visitor-form-error').forEach(el => el.textContent = '');
        const setErr = (id, msg) => { document.getElementById(id + '-error').textContent = msg; };

        let hasErrors = false;
        if (!firstName) { setErr('visitorFirstName', 'First name is required'); hasErrors = true; }
        if (!lastName) { setErr('visitorLastName', 'Last name is required'); hasErrors = true; }
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) { setErr('visitorEmail', 'Valid email is required'); hasErrors = true; }
        if (!phone) { setErr('visitorPhone', 'Phone number is required'); hasErrors = true; }
        if (!country) { setErr('visitorCountry', 'Country is required'); hasErrors = true; }
        if (!seats) { setErr('visitorNumberOfSeats', 'Please select number of seats'); hasErrors = true; }
        if (!agree) { setErr('visitorAgreeTerms', 'Please agree to terms'); hasErrors = true; }
        if (hasErrors) return;

        const submitBtn = document.querySelector('.visitor-form-submit');
        const originalText = submitBtn.textContent;
        submitBtn.textContent = 'Processing...';
        submitBtn.disabled = true;

        const res = await api('/api/events/register', 'POST', {
            event_name: eventName, first_name: firstName, last_name: lastName,
            email: email, phone: phone, country: country, seats: parseInt(seats, 10),
            organisation: val('visitorCompany'),
            special_requests: val('visitorSpecialRequests'),
            agree_terms: true
        });

        submitBtn.textContent = originalText;
        submitBtn.disabled = false;

        if (res.ok) {
            showToast('Booking confirmed! Check your email for details.', 'success');
            setTimeout(window.closeVisitorBooking, 2000);
        } else {
            showToast((res.data && res.data.message) || 'Booking failed. Please try again.', 'error');
        }
    };

    /* ---------- news & events (staff manage these in /admin) ---------- */
    const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
                    'August', 'September', 'October', 'November', 'December'];
    function formatDate(isoDate) {
        const parts = String(isoDate || '').split('-');
        if (parts.length !== 3) return isoDate || '';
        const month = MONTHS[parseInt(parts[1], 10) - 1];
        return month ? `${month} ${parseInt(parts[2], 10)}, ${parts[0]}` : isoDate;
    }

    function renderEvents(events) {
        const grid = document.getElementById('eventsGrid');
        if (!grid) return;
        if (!events.length) {
            // Nothing published: clear the grid so removed/drafted events don't linger.
            grid.innerHTML = '<p class="news-empty">No upcoming events right now — check back soon.</p>';
            return;
        }
        grid.innerHTML = events.map(ev => `
            <div class="event-card">
                <div class="event-image">
                    ${ev.image ? `<img src="${escapeHtml(ev.image)}" alt="${escapeHtml(ev.title)}">` : ''}
                    <div class="event-image-overlay"><span class="event-emoji">\uD83C\uDFAF</span></div>
                </div>
                <div class="event-content">
                    <div class="event-date"><span>${escapeHtml(formatDate(ev.event_date))}${ev.event_time ? ' · ' + escapeHtml(ev.event_time) : ''}</span></div>
                    <h3 class="event-title">${escapeHtml(ev.title)}</h3>
                    <p class="event-description">${escapeHtml(ev.description)}</p>
                    <div class="event-location"><span>${escapeHtml(ev.location)}</span></div>
                    <button class="event-register" type="button" data-event-title="${escapeHtml(ev.title)}">BOOK SEAT</button>
                </div>
            </div>`).join('');
        // Delegated handler: titles come from the database, so never inline them
        // into an onclick attribute.
        grid.querySelectorAll('.event-register').forEach(btn => {
            btn.addEventListener('click', () => window.registerEvent(btn.dataset.eventTitle));
        });
    }

    function renderNews(items) {
        const grid = document.getElementById('newsGrid');
        if (!grid) return;
        if (!items.length) {
            grid.innerHTML = '<p class="news-empty">No news posted yet — check back soon.</p>';
            return;
        }
        grid.innerHTML = items.map(n => `
            <article class="news-card">
                ${n.image ? `<div class="news-card-image"><img src="${escapeHtml(n.image)}" alt="${escapeHtml(n.title)}"></div>` : ''}
                <div class="news-card-body">
                    <time class="news-card-date">${escapeHtml(String(n.created_at).slice(0, 10))}</time>
                    <h3 class="news-card-title">${escapeHtml(n.title)}</h3>
                    <p class="news-card-text">${escapeHtml(n.body)}</p>
                </div>
            </article>`).join('');
    }

    function loadPublicContent() {
        return Promise.allSettled([
            api('/api/events').then(r => renderEvents((r.data && r.data.events) || [])),
            api('/api/news').then(r => renderNews((r.data && r.data.news) || []))
        ]);
    }
    loadPublicContent();

    // Returning from /admin via back/forward restores the page from cache with
    // the old cards; refresh so staff edits and deletes show up straight away.
    window.addEventListener('pageshow', (e) => {
        if (e.persisted) loadPublicContent();
    });

    /* ---------- global Escape handling ---------- */
    document.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape') return;
        if (searchOverlay && searchOverlay.classList.contains('active')) {
            closeSearch();
        } else if (typeof window.handleEscape === 'function') {
            window.handleEscape();   // portal.js hooks in here
        }
    });

    /* ---------- backend health check ---------- */
    fetch('/api/health')
        .then(r => r.json())
        .then(d => { if (d.ok) console.log('✅ Backend connected:', d); })
        .catch(() => console.warn('⚠️ Backend not available.'));
})();
