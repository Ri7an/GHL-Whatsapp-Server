(function () {
  if (window.__waVoiceWidgetLoaded) return;
  window.__waVoiceWidgetLoaded = true;

  var scriptTag = document.currentScript;
  var SERVER_BASE =
    (scriptTag && scriptTag.getAttribute("data-server")) ||
    "https://wh-bridge-production.up.railway.app";

  var mediaRecorder = null;
  var audioChunks = [];
  var streamRef = null;
  var timerId = null;
  var seconds = 0;
  var isSending = false;

  var MIC_SVG =
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/>' +
    '<path d="M19 10v2a7 7 0 0 1-14 0v-2"/>' +
    '<line x1="12" x2="12" y1="19" y2="22"/>' +
    "</svg>";

  function getContextIds() {
    var path = window.location.pathname || "";
    var search = new URLSearchParams(window.location.search || "");
    var locMatch = path.match(/\/location\/([a-zA-Z0-9_-]+)/);
    var convMatch = path.match(/\/conversations\/(?:conversations|detail)\/([a-zA-Z0-9_-]+)/);
    var contactMatch = path.match(/\/contacts\/detail\/([a-zA-Z0-9_-]+)/);

    var contactId = (contactMatch && contactMatch[1]) || search.get("contactId") || null;
    if (!contactId) {
      var contactLink = document.querySelector('a[href*="/contacts/detail/"]');
      if (contactLink) {
        var linkMatch = (contactLink.getAttribute("href") || "").match(/\/contacts\/detail\/([a-zA-Z0-9_-]+)/);
        if (linkMatch) contactId = linkMatch[1];
      }
    }

    var conversationId = (convMatch && convMatch[1]) || search.get("conversationId") || null;
    return {
      locationId: locMatch ? locMatch[1] : null,
      conversationId: conversationId,
      contactId: contactId,
    };
  }

  function fmtTime(s) {
    var m = Math.floor(s / 60);
    var r = s % 60;
    return (m < 10 ? "0" : "") + m + ":" + (r < 10 ? "0" : "") + r;
  }

  function findComposerToolbar() {
    var input =
      document.querySelector('textarea[placeholder*="Type a message" i]') ||
      document.querySelector('[contenteditable="true"][data-placeholder*="Type a message" i]') ||
      document.querySelector('[placeholder*="Type a message" i]') ||
      document.querySelector(".message-composer textarea, .message-composer [contenteditable='true']");
    if (!input) return null;

    var node = input.parentElement;
    for (var i = 0; i < 6 && node; i++) {
      var candidates = node.querySelectorAll("div");
      for (var j = 0; j < candidates.length; j++) {
        var div = candidates[j];
        if (div.contains(input)) continue;
        var btns = div.querySelectorAll("button, [role='button'], svg");
        if (btns.length >= 4 && div.offsetHeight > 0 && div.offsetHeight <= 56) {
          return div;
        }
      }
      node = node.parentElement;
    }
    return null;
  }

  var wrap = document.createElement("span");
  wrap.id = "wa-voice-inline-wrap";
  wrap.style.cssText = "display:inline-flex;align-items:center;gap:6px;margin-left:4px;vertical-align:middle;";

  var recBtn = document.createElement("button");
  recBtn.type = "button";
  recBtn.title = "Send WhatsApp Voice Note";
  recBtn.innerHTML = MIC_SVG;
  recBtn.style.cssText =
    "display:inline-flex;align-items:center;justify-content:center;width:28px;height:28px;" +
    "border:none;border-radius:6px;background:transparent;color:#64748b;cursor:pointer;padding:0;transition:all .15s;";
  recBtn.onmouseenter = function () {
    recBtn.style.background = "#f1f5f9";
    recBtn.style.color = "#16a34a";
  };
  recBtn.onmouseleave = function () {
    recBtn.style.background = "transparent";
    recBtn.style.color = "#64748b";
  };

  var recControls = document.createElement("span");
  recControls.style.cssText =
    "display:none;align-items:center;gap:6px;background:#fef2f2;border:1px solid #fecaca;" +
    "border-radius:999px;padding:2px 8px;font-size:12px;font-family:sans-serif;";

  var dotEl = document.createElement("span");
  dotEl.style.cssText = "width:7px;height:7px;border-radius:50%;background:#ef4444;display:inline-block;";

  var timerEl = document.createElement("span");
  timerEl.style.cssText = "font-weight:700;color:#b91c1c;min-width:36px;";

  var sendBtn = document.createElement("button");
  sendBtn.type = "button";
  sendBtn.textContent = "Send";
  sendBtn.style.cssText =
    "background:#16a34a;color:#fff;border:none;border-radius:999px;padding:2px 9px;" +
    "font-weight:700;cursor:pointer;font-size:11px;";

  var cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.textContent = "✕";
  cancelBtn.style.cssText =
    "background:transparent;color:#64748b;border:none;cursor:pointer;font-weight:700;font-size:12px;padding:0 3px;";

  recControls.appendChild(dotEl);
  recControls.appendChild(timerEl);
  recControls.appendChild(sendBtn);
  recControls.appendChild(cancelBtn);

  wrap.appendChild(recBtn);
  wrap.appendChild(recControls);

  function resetUI() {
    clearInterval(timerId);
    timerId = null;
    seconds = 0;
    isSending = false;
    recBtn.style.display = "inline-flex";
    recControls.style.display = "none";
    sendBtn.disabled = false;
    cancelBtn.disabled = false;
    if (streamRef) {
      streamRef.getTracks().forEach(function (t) { t.stop(); });
      streamRef = null;
    }
    mediaRecorder = null;
    audioChunks = [];
  }

  recBtn.onclick = async function (e) {
    e.preventDefault();
    e.stopPropagation();
    if (mediaRecorder || isSending) return;
    try {
      streamRef = await navigator.mediaDevices.getUserMedia({ audio: true });
      var mimeType = MediaRecorder.isTypeSupported("audio/ogg;codecs=opus")
        ? "audio/ogg;codecs=opus"
        : MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : "";
      mediaRecorder = mimeType
        ? new MediaRecorder(streamRef, { mimeType: mimeType })
        : new MediaRecorder(streamRef);
      audioChunks = [];
      mediaRecorder.ondataavailable = function (ev) {
        if (ev.data && ev.data.size > 0) audioChunks.push(ev.data);
      };
      mediaRecorder.start();

      recBtn.style.display = "none";
      recControls.style.display = "inline-flex";
      timerEl.textContent = "00:00";

      timerId = setInterval(function () {
        seconds += 1;
        timerEl.textContent = fmtTime(seconds);
      }, 1000);
    } catch (err) {
      alert("Microphone permission denied or unavailable.");
      resetUI();
    }
  };

  cancelBtn.onclick = function (e) {
    e.preventDefault();
    if (mediaRecorder && mediaRecorder.state !== "inactive") {
      mediaRecorder.onstop = null;
      mediaRecorder.stop();
    }
    resetUI();
  };

  sendBtn.onclick = function (e) {
    e.preventDefault();
    if (!mediaRecorder || isSending) return;
    isSending = true;
    sendBtn.disabled = true;
    cancelBtn.disabled = true;
    timerEl.textContent = "Sending...";

    mediaRecorder.onstop = async function () {
      try {
        var ctx = getContextIds();
        var mime = (mediaRecorder && mediaRecorder.mimeType) || "audio/ogg";
        var ext = mime.indexOf("webm") !== -1 ? "webm" : "ogg";
        var blob = new Blob(audioChunks, { type: mime });
        var fd = new FormData();
        fd.append("locationId", ctx.locationId || "");
        if (ctx.contactId) fd.append("contactId", ctx.contactId);
        if (ctx.conversationId) fd.append("conversationId", ctx.conversationId);
        fd.append("file", blob, "voice-note." + ext);

        var resp = await fetch(SERVER_BASE + "/webhooks/voice-note", {
          method: "POST",
          body: fd,
        });
        if (!resp.ok) {
          var errData = await resp.json().catch(function () { return {}; });
          alert("Voice note failed: " + (errData.detail || resp.status));
        }
      } catch (err) {
        alert("Voice note upload error: " + err.message);
      } finally {
        resetUI();
      }
    };
    mediaRecorder.stop();
  };

  function mountIntoToolbar() {
    if (document.getElementById("wa-voice-inline-wrap")) return;
    var toolbar = findComposerToolbar();
    if (!toolbar) return;
    var firstIconGroup = toolbar.querySelector("div");
    if (firstIconGroup && firstIconGroup.querySelectorAll("button, svg").length >= 3) {
      firstIconGroup.appendChild(wrap);
    } else {
      toolbar.appendChild(wrap);
    }
  }

  setInterval(mountIntoToolbar, 800);
})();
