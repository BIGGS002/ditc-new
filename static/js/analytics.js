/* DITC — product analytics (PostHog).

   The SDK is imported here as an ES module: templates/index.html maps the
   "posthog-js" specifier to the vendored browser build
   (static/js/vendor/posthog-js.mjs, built from the package in package.json) and
   loads this file with <script type="module">, so no JS bundler is needed.

   Consent first: nothing is initialised until the visitor accepts the analytics
   prompt, and declining opts this browser out again. The project key is
   rendered from POSTHOG_API_KEY (see app.py); when it is unset this module is
   not loaded at all, so the site behaves exactly as before.

   The rest of the site never touches the SDK directly:

       window.ditcAnalytics.capture('application_submitted', { programme: 'ICT' })
       window.ditcAnalytics.identify(student.student_id, { programme: student.programme })
       window.ditcAnalytics.reset()      // on logout

   Every call is a no-op until analytics is configured *and* consented, so the
   journeys that call it work the same with analytics switched off. */

import posthog from 'posthog-js';

const CONSENT_KEY = 'ditc_analytics_consent';   // 'granted' | 'denied'
const DEFAULT_HOST = 'https://us.i.posthog.com';

// Module scripts have no document.currentScript; the tag carries the config.
const scriptTag = document.querySelector('script[data-posthog-api-key]');
const apiKey = scriptTag ? (scriptTag.getAttribute('data-posthog-api-key') || '') : '';
const apiHost = (scriptTag && scriptTag.getAttribute('data-posthog-host')) || DEFAULT_HOST;

const banner = document.getElementById('analyticsConsent');
const acceptBtn = document.getElementById('analyticsAccept');
const declineBtn = document.getElementById('analyticsDecline');
const choicesLink = document.getElementById('analyticsChoices');

let started = false;

function readConsent() {
    try { return localStorage.getItem(CONSENT_KEY); } catch (e) { return null; }
}
function writeConsent(value) {
    try { localStorage.setItem(CONSENT_KEY, value); } catch (e) { /* private mode */ }
}

/* Start the SDK. Only ever reached after consent has been granted. */
function start() {
    if (started || !apiKey) return;
    started = true;
    posthog.init(apiKey, {
        api_host: apiHost,
        defaults: '2025-05-24',
        capture_pageview: true,
        capture_pageleave: true,
        // Anonymous visitors get no person profile; only signed-in students
        // are identified (see identify() below).
        person_profiles: 'identified_only'
    });
    // Lets portal.js identify a student who is already signed in when consent
    // is granted mid-visit.
    document.dispatchEvent(new Event('ditc:analytics-started'));
}

function enabled() { return started && !!apiKey; }

/* ---------- the API the rest of the site uses ---------- */
function capture(event, properties) {
    if (!enabled()) return;
    posthog.capture(event, properties);
}

function identify(distinctId, properties) {
    if (!enabled() || !distinctId) return;
    posthog.identify(String(distinctId), properties);
}

/* Logout — detach the browser from the student's PostHog person. */
function reset() {
    if (!enabled()) return;
    posthog.reset();
}

/* ---------- consent plumbing ---------- */
function hideBanner() { if (banner) banner.hidden = true; }
function showBanner() { if (banner && apiKey) banner.hidden = false; }

function grantConsent() {
    writeConsent('granted');
    start();
    hideBanner();
}

function denyConsent() {
    writeConsent('denied');
    if (enabled()) {
        posthog.opt_out_capturing();
        posthog.reset();
    }
    hideBanner();
}

/* Withdraw a stored choice: forget it and ask again on the next page load
   (or right now, when the banner is on this page). */
function askAgain() {
    try { localStorage.removeItem(CONSENT_KEY); } catch (e) { /* private mode */ }
    if (enabled()) {
        posthog.opt_out_capturing();
        posthog.reset();
    }
    showBanner();
}

if (acceptBtn) acceptBtn.addEventListener('click', grantConsent);
if (declineBtn) declineBtn.addEventListener('click', denyConsent);
if (choicesLink) {
    choicesLink.addEventListener('click', function (e) {
        e.preventDefault();
        askAgain();
    });
}

if (apiKey) {
    const choice = readConsent();
    if (choice === 'granted') start();
    else if (choice !== 'denied') showBanner();   // ask once
}

window.ditcAnalytics = {
    capture: capture,
    identify: identify,
    reset: reset,
    askAgain: askAgain,
    isEnabled: enabled
};
