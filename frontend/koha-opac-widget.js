/*
 * Koha OPAC loader snippet.
 *
 * Paste the CONTENTS of this file into the Koha system preference:
 *   Administration > Global system preferences > OPAC > OPACUserJS
 *
 * It sets the widget configuration and lazy-loads chat.css + chat.js from your
 * assistant host on every OPAC page, giving you the floating "Ask AI" button
 * site-wide without editing the OPAC theme templates.
 *
 * Replace ASSISTANT_HOST with the public URL where the widget assets and API
 * are served (e.g. /aiassistant).
 */
(function () {
  var ASSISTANT_HOST = "/aiassistant"; // <-- EDIT ME

  // Expose config for chat.js (must be set before chat.js runs).
  window.KOHA_AI_CONFIG = {
    apiBase: ASSISTANT_HOST,
    title: "Library Assistant",
    subtitle: "Ask about our catalog",
    theme: "auto", // "auto" | "light" | "dark"
  };

  // Inject stylesheet.
  var link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = ASSISTANT_HOST + "/static/chat.css";
  document.head.appendChild(link);

  // Inject widget script (deferred so it runs after the DOM is ready).
  var script = document.createElement("script");
  script.src = ASSISTANT_HOST + "/static/chat.js";
  script.defer = true;
  document.body.appendChild(script);
})();
