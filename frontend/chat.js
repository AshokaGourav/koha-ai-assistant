/*
 * Koha AI Assistant - front-end widget (vanilla ES6, no build step).
 *
 * Responsibilities:
 *   - Inject a floating "Ask AI" button + chat window into any page.
 *   - Stream responses from the backend via Server-Sent Events (fetch stream).
 *   - Render Markdown safely (all text is HTML-escaped first).
 *   - Render Koha book result cards (data comes only from the backend).
 *   - Dark/light mode, typing indicator, Enter-to-send, chat history, clear.
 *
 * Configuration (set before this script loads, e.g. in OPACUserJS):
 *   window.KOHA_AI_CONFIG = {
 *     apiBase: "https://ai.example.org",   // backend origin (no trailing slash)
 *     title: "Library Assistant",
 *     theme: "auto"                         // "auto" | "light" | "dark"
 *   };
 */
(function () {
  "use strict";

  const CFG = Object.assign(
    {
      apiBase: (window.KOHA_AI_CONFIG && window.KOHA_AI_CONFIG.apiBase) || "",
      title: "Library Assistant",
      subtitle: "Ask about our catalog",
      theme: "auto",
      storageKey: "koha_ai_chat",
    },
    window.KOHA_AI_CONFIG || {}
  );

  const SUGGESTIONS = [
    "Books on machine learning",
    "Beginner Python books",
    "Books by Kotler",
    "AI books published after 2022",
  ];

  // ----------------------------------------------------------------- state
  let conversationId = null;
  let isStreaming = false;
  let rootEl, windowEl, messagesEl, inputEl, sendBtn;

  // ----------------------------------------------------------------- utils
  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const k in attrs) {
        if (k === "class") node.className = attrs[k];
        else if (k === "html") node.innerHTML = attrs[k];
        else node.setAttribute(k, attrs[k]);
      }
    }
    (children || []).forEach((c) =>
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c)
    );
    return node;
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  /* Minimal, safe Markdown -> HTML. Input is escaped FIRST, so no raw HTML
     from the model can execute. Supports bold, italics, code, links, lists. */
  function renderMarkdown(md) {
    let html = escapeHtml(md);
    // code spans
    html = html.replace(/`([^`]+)`/g, (_, c) => `<code>${c}</code>`);
    // bold / italics
    html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    html = html.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    // links [text](url) - only http/https allowed
    html = html.replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      (_, text, url) =>
        `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${text}</a>`
    );
    // unordered lists
    html = html.replace(/(?:^|\n)[-*] (.+)/g, "\n<li>$1</li>");
    html = html.replace(/(<li>[\s\S]*?<\/li>)/g, "<ul>$1</ul>");
    // paragraphs
    html = html
      .split(/\n{2,}/)
      .map((block) =>
        /^\s*<(ul|li)/.test(block) ? block : `<p>${block.replace(/\n/g, "<br>")}</p>`
      )
      .join("");
    return html;
  }

  function scrollToBottom() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  // -------------------------------------------------------------- rendering
  function addUserMessage(text) {
    const bubble = el("div", { class: "kai-bubble" }, [text]);
    messagesEl.appendChild(el("div", { class: "kai-msg kai-user" }, [bubble]));
    scrollToBottom();
  }

  function addBotContainer() {
    const bubble = el("div", { class: "kai-bubble" });
    const typing = el("div", { class: "kai-typing" }, [
      el("span"), el("span"), el("span"),
    ]);
    bubble.appendChild(typing);
    const msg = el("div", { class: "kai-msg kai-bot" }, [bubble]);
    messagesEl.appendChild(msg);
    scrollToBottom();
    return { bubble, typing };
  }

  function renderCards(results) {
    if (!results || !results.length) return null;
    const wrap = el("div", { class: "kai-cards" });
    results.slice(0, 6).forEach((r) => {
      const avail = r.availability || {};
      let badge;
      if (avail.is_available) {
        badge = el("span", { class: "kai-badge kai-avail" }, [
          `Available (${avail.available_items} of ${avail.total_items})`,
        ]);
      } else if (avail.total_items > 0) {
        badge = el("span", { class: "kai-badge kai-out" }, ["Not available"]);
      } else {
        badge = el("span", {
          class: "kai-badge",
          style: "background:#e2e8f0;color:#475569",
        }, ["No copies"]);
      }
      const body = el("div", { class: "kai-card-body" }, [
        el("p", { class: "kai-card-title" }, [r.title || "Untitled"]),
        el("p", { class: "kai-card-meta" }, [
          [r.author, r.publication_year].filter(Boolean).join(" · "),
        ]),
        badge,
      ]);
      const children = [];
      if (r.cover_image) {
        children.push(
          el("img", { src: r.cover_image, alt: "", loading: "lazy",
            onerror: "this.style.display='none'" })
        );
      }
      children.push(body);
      wrap.appendChild(
        el("a", {
          class: "kai-card",
          href: r.opac_url,
          target: "_blank",
          rel: "noopener noreferrer",
        }, children)
      );
    });
    return wrap;
  }

  // ---------------------------------------------------------------- history
  function saveHistory() {
    try {
      const html = messagesEl.innerHTML;
      localStorage.setItem(
        CFG.storageKey,
        JSON.stringify({ conversationId, html })
      );
    } catch (e) { /* storage may be disabled; ignore */ }
  }

  function loadHistory() {
    try {
      const raw = localStorage.getItem(CFG.storageKey);
      if (!raw) return false;
      const data = JSON.parse(raw);
      conversationId = data.conversationId || null;
      messagesEl.innerHTML = data.html || "";
      scrollToBottom();
      return !!data.html;
    } catch (e) { return false; }
  }

  function clearConversation() {
    if (conversationId && CFG.apiBase) {
      fetch(`${CFG.apiBase}/api/chat/${encodeURIComponent(conversationId)}`, {
        method: "DELETE",
      }).catch(() => {});
    }
    conversationId = null;
    messagesEl.innerHTML = "";
    try { localStorage.removeItem(CFG.storageKey); } catch (e) {}
    showWelcome();
  }

  // --------------------------------------------------------------- network
  async function sendMessage(text) {
    if (!text || isStreaming) return;
    isStreaming = true;
    sendBtn.disabled = true;
    addUserMessage(text);
    const { bubble, typing } = addBotContainer();

    let cardsEl = null;
    let answer = "";
    let firstToken = true;

    try {
      const resp = await fetch(`${CFG.apiBase}/api/chat/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, conversation_id: conversationId }),
      });

      if (!resp.ok) {
        throw new Error(
          resp.status === 429
            ? "You're sending messages too quickly. Please wait a moment."
            : "The assistant is unavailable right now. Please try again shortly."
        );
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const events = buffer.split("\n\n");
        buffer = events.pop(); // keep incomplete tail
        for (const evt of events) {
          const line = evt.replace(/^data:\s?/, "").trim();
          if (!line) continue;
          let msg;
          try { msg = JSON.parse(line); } catch (e) { continue; }

          if (msg.type === "meta") {
            conversationId = msg.conversation_id;
            cardsEl = renderCards(msg.results);
          } else if (msg.type === "token") {
            if (firstToken) { typing.remove(); firstToken = false; }
            answer += msg.content;
            bubble.innerHTML = renderMarkdown(answer);
            scrollToBottom();
          } else if (msg.type === "error") {
            typing.remove();
            bubble.innerHTML = `<span class="kai-error">${escapeHtml(msg.detail)}</span>`;
          } else if (msg.type === "done") {
            if (firstToken) typing.remove();
          }
        }
      }

      if (cardsEl) { bubble.appendChild(cardsEl); }
    } catch (err) {
      typing.remove();
      bubble.innerHTML = `<span class="kai-error">${escapeHtml(err.message)}</span>`;
    } finally {
      isStreaming = false;
      sendBtn.disabled = false;
      inputEl.focus();
      saveHistory();
      scrollToBottom();
    }
  }

  // ----------------------------------------------------------------- UI init
  function showWelcome() {
    const bubble = el("div", { class: "kai-bubble" });
    bubble.innerHTML = renderMarkdown(
      "Hi! I can help you find books in our catalog. Ask me anything, for example:"
    );
    const chips = el("div", { class: "kai-suggestions" });
    SUGGESTIONS.forEach((s) => {
      const chip = el("button", { class: "kai-chip", type: "button" }, [s]);
      chip.addEventListener("click", () => { inputEl.value = s; submit(); });
      chips.appendChild(chip);
    });
    bubble.appendChild(chips);
    messagesEl.appendChild(el("div", { class: "kai-msg kai-bot" }, [bubble]));
  }

  function submit() {
    const text = inputEl.value.trim();
    if (!text) return;
    inputEl.value = "";
    inputEl.style.height = "auto";
    sendMessage(text);
  }

  function toggleTheme() {
    const dark = rootEl.classList.toggle("kai-dark");
    try { localStorage.setItem("koha_ai_theme", dark ? "dark" : "light"); } catch (e) {}
  }

  function applyInitialTheme() {
    let theme = CFG.theme;
    try {
      const saved = localStorage.getItem("koha_ai_theme");
      if (saved) theme = saved;
    } catch (e) {}
    if (theme === "auto") {
      theme = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
        ? "dark" : "light";
    }
    if (theme === "dark") rootEl.classList.add("kai-dark");
  }

  const ICONS = {
    chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
    close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 6 6 18M6 6l12 12"/></svg>',
    theme: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>',
    trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2m2 0v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg>',
    send: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m22 2-7 20-4-9-9-4z"/></svg>',
    expand: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 3H5a2 2 0 0 0-2 2v3m13-5h3a2 2 0 0 1 2 2v3M8 21H5a2 2 0 0 1-2-2v-3m18 0v3a2 2 0 0 1-2 2h-3"/></svg>',
    contract: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 3v3a2 2 0 0 1-2 2H3m18 0h-3a2 2 0 0 1-2-2V3M3 16h3a2 2 0 0 1 2 2v3m8 0v-3a2 2 0 0 1 2-2h3"/></svg>',
    minimize: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M5 12h14"/></svg>',
  };

  function build() {
    rootEl = el("div", { id: "koha-ai-root" });

    // Launch button
    const btn = el("button", {
      id: "koha-ai-button", type: "button", "aria-label": "Ask the AI assistant",
    });
    btn.innerHTML = ICONS.chat + "<span>Ask AI</span>";

    // Window
    windowEl = el("div", { id: "koha-ai-window", role: "dialog", "aria-label": CFG.title });

    const themeBtn = el("button", { class: "kai-iconbtn", type: "button", title: "Toggle theme", html: ICONS.theme });
    const clearBtn = el("button", { class: "kai-iconbtn", type: "button", title: "Clear conversation", html: ICONS.trash });
    const minBtn = el("button", { class: "kai-iconbtn", type: "button", title: "Minimize", html: ICONS.minimize });
    const fsBtn = el("button", { class: "kai-iconbtn", type: "button", title: "Full screen", html: ICONS.expand });
    const closeBtn = el("button", { class: "kai-iconbtn", type: "button", title: "Close", html: ICONS.close });

    const titleBlock = el("div", { class: "kai-headtitle" }, [
      el("span", { class: "kai-title" }, [CFG.title]),
      el("span", { class: "kai-sub" }, [CFG.subtitle]),
    ]);
    const header = el("div", { class: "kai-header" }, [
      titleBlock, themeBtn, clearBtn, minBtn, fsBtn, closeBtn,
    ]);

    messagesEl = el("div", { class: "kai-messages" });

    inputEl = el("textarea", {
      rows: "1", placeholder: "Ask about books… (Enter to send)",
      "aria-label": "Message",
    });
    sendBtn = el("button", { class: "kai-send", type: "button", title: "Send", html: ICONS.send });
    const composer = el("div", { class: "kai-composer" }, [inputEl, sendBtn]);

    windowEl.appendChild(header);
    windowEl.appendChild(messagesEl);
    windowEl.appendChild(composer);

    rootEl.appendChild(btn);
    rootEl.appendChild(windowEl);
    document.body.appendChild(rootEl);

    // Events
    function openWindow() {
      windowEl.classList.add("kai-open");
      inputEl.focus();
    }
    btn.addEventListener("click", () => {
      windowEl.classList.contains("kai-open")
        ? windowEl.classList.remove("kai-open")
        : openWindow();
    });
    closeBtn.addEventListener("click", () => windowEl.classList.remove("kai-open"));
    themeBtn.addEventListener("click", toggleTheme);
    clearBtn.addEventListener("click", clearConversation);
    sendBtn.addEventListener("click", submit);

    // Full-screen toggle: expand the chat to fill the viewport (and back).
    fsBtn.addEventListener("click", () => {
      windowEl.classList.remove("kai-minimized");
      const full = windowEl.classList.toggle("kai-fullscreen");
      fsBtn.innerHTML = full ? ICONS.contract : ICONS.expand;
      fsBtn.title = full ? "Exit full screen" : "Full screen";
      inputEl.focus();
      scrollToBottom();
    });
    // Minimize toggle: collapse to just the header bar; click title to restore.
    minBtn.addEventListener("click", () => {
      windowEl.classList.toggle("kai-minimized");
    });
    titleBlock.addEventListener("click", () => {
      if (windowEl.classList.contains("kai-minimized")) {
        windowEl.classList.remove("kai-minimized");
        inputEl.focus();
      }
    });

    inputEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); }
    });
    inputEl.addEventListener("input", () => {
      inputEl.style.height = "auto";
      inputEl.style.height = Math.min(inputEl.scrollHeight, 120) + "px";
    });

    applyInitialTheme();
    if (!loadHistory()) showWelcome();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", build);
  } else {
    build();
  }
})();
