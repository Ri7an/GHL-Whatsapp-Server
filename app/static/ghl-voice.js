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

  function isChatView() {
    var path = window.location.pathname || "";
    var ctx = getContextIds();
    return Boolean(
      ctx.locationId &&
        (path.indexOf("/conversations") !== -1 || path.indexOf("/contacts/detail/") !== -1)
    );
  }

  function fmtTime(s) {
    var m = Math.floor(s / 60);
    var r = s % 60;
    return (m < 10 ? "0" : "") + m + ":" + (r < 10 ? "0" : "") + r;
  }

  var box = document.createElement("div");
  box.id = "wa-voice-widget";
  box.style.cssText =
    "position:fixed;bottom:84px;right:24px;z-index:99999;display:none;align-items:center;gap:8px;" +
    "background:#0f172a;color:#f8fafc;border:1px solid #334155;border-radius:999px;" +
    "padding:8px 12px;box-shadow:0 8px 24px rgba(0,0,0,0.35);font-family:sans-serif;font-size:13px;";

  var recBtn = document.createElement("button");
  recBtn.type = "button";
  recBtn.title = "Record WhatsApp Voice Note";
  recBtn.textContent = "🎤 Voice";
  recBtn.style.cssText =
    "background:#22c55e;color:#052e16;border:none;border-radius:999px;padding:7px 14px;" +
    "font-weight:700;cursor:pointer;font-size:13px;";

  var timerEl = document.createElement("span");
  timerEl.style.cssText = "display:none;font-weight:700;color:#fca5a5;min-width:44px;text-align:center;";

  var sendBtn = document.createElement("button");
  sendBtn.type = "button";
  sendBtn.textContent = "Send ✓";
  sendBtn.style.cssText =
    "display:none;background:#22c55e;color:#052e16;border:none;border-radius:999px;" +
    "padding:6px 12px;font-weight:700;cursor:pointer;font-size:12px;";

  var cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.textContent = "✕";
  cancelBtn.style.cssText =
    "display:none;background:#334155;color:#f8fafc;border:none;border-radius:999px;" +
    "padding:6px 10px;font-weight:700;cursor:pointer;font-size:12px;";

  box.appendChild(recBtn);
  box.appendChild(timerEl);
  box.appendChild(sendBtn);
  box.appendChild(cancelBtn);
  document.body.appendChild(box);

  function resetUI() {
    clearInterval(timerId);
    timerId = null;
    seconds = 0;
    isSending = false;
    recBtn.style.display = "inline-block";
    recBtn.disabled = false;
    recBtn.textContent = "🎤 Voice";
    timerEl.style.display = "none";
    sendBtn.style.display = "none";
    cancelBtn.style.display = "none";
    if (streamRef) {
      streamRef.getTracks().forEach(function (t) { t.stop(); });
      streamRef = null;
    }
    mediaRecorder = null;
    audioChunks = [];
  }

  recBtn.onclick = async function () {
    if (!isChatView() || mediaRecorder || isSending) return;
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
      mediaRecorder.ondataavailable = function (e) {
        if (e.data && e.data.size > 0) audioChunks.push(e.data);
      };
      mediaRecorder.start();

      recBtn.style.display = "none";
      timerEl.style.display = "inline-block";
      timerEl.textContent = "00:00";
      sendBtn.style.display = "inline-block";
      cancelBtn.style.display = "inline-block";

      timerId = setInterval(function () {
        seconds += 1;
        timerEl.textContent = fmtTime(seconds);
      }, 1000);
    } catch (err) {
      alert("Microphone permission denied or unavailable.");
      resetUI();
    }
  };

  cancelBtn.onclick = function () {
    if (mediaRecorder && mediaRecorder.state !== "inactive") {
      mediaRecorder.onstop = null;
      mediaRecorder.stop();
    }
    resetUI();
  };

  sendBtn.onclick = function () {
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
        sendBtn.disabled = false;
        cancelBtn.disabled = false;
        resetUI();
      }
    };
    mediaRecorder.stop();
  };

  setInterval(function () {
    box.style.display = isChatView() ? "flex" : "none";
  }, 1000);
})();
