import crypto from "node:crypto";
import { spawn } from "node:child_process";
import makeWASocket, {
  DisconnectReason,
  downloadMediaMessage,
  fetchLatestBaileysVersion,
  jidNormalizedUser,
} from "@whiskeysockets/baileys";

const MAX_INBOUND_MEDIA_BYTES = 15 * 1024 * 1024;
const MEDIA_CACHE_TTL_MS = 5 * 60 * 1000;
const MEDIA_CACHE_MAX_ITEMS = 50;
import QRCode from "qrcode";
import {
  deleteInstanceAuth,
  deleteInstanceRecord,
  getAllInstanceRecords,
  saveInstanceRecord,
  usePostgresAuthState,
} from "./pgAuthState.js";

function toWhatsAppJid(number) {
  const raw = String(number || "").trim();
  if (!raw) return "";
  if (raw.includes("@")) return raw;
  const digits = raw.replace(/\D/g, "");
  return digits ? `${digits}@s.whatsapp.net` : "";
}

function extractDigits(jid) {
  if (!jid) return "";
  return String(jid).split("@")[0].split(":")[0].replace(/\D/g, "");
}

export class SessionManager {
  constructor(pool, logger) {
    this.pool = pool;
    this.logger = logger;
    this.sessions = new Map();
    this.mediaCache = new Map();
    this.sentMsgIds = new Map();
  }

  _rememberSentMsg(sent) {
    const id = sent?.key?.id;
    if (!id) return;
    const now = Date.now();
    for (const [k, exp] of this.sentMsgIds.entries()) {
      if (exp <= now) this.sentMsgIds.delete(k);
    }
    this.sentMsgIds.set(id, now + 120000);
  }

  _isRecentlySentByUs(id) {
    if (!id) return false;
    const exp = this.sentMsgIds.get(id);
    if (!exp) return false;
    if (exp <= Date.now()) {
      this.sentMsgIds.delete(id);
      return false;
    }
    this.sentMsgIds.delete(id);
    return true;
  }

  async restoreAll() {
    const records = await getAllInstanceRecords(this.pool);
    for (const rec of records) {
      this.logger.info({ instance: rec.instance_name }, "Restoring WhatsApp instance");
      await this.ensureInstance(rec.instance_name, rec.webhook_url, rec.webhook_enabled);
    }
  }

  async ensureInstance(instanceName, webhookUrl = null, webhookEnabled = true) {
    let entry = this.sessions.get(instanceName);
    if (!entry) {
      entry = {
        instanceName,
        sock: null,
        state: "close",
        qrBase64: null,
        qrRaw: null,
        ownerJid: null,
        webhookUrl,
        webhookEnabled,
        manualLogout: false,
        reconnectTimer: null,
        starting: false,
      };
      this.sessions.set(instanceName, entry);
      await saveInstanceRecord(this.pool, instanceName, webhookUrl, webhookEnabled);
    } else if (webhookUrl) {
      entry.webhookUrl = webhookUrl;
      entry.webhookEnabled = webhookEnabled;
    }

    if (!entry.sock && !entry.starting) {
      await this._startSocket(entry);
    }
    return entry;
  }

  async _startSocket(entry) {
    if (entry.starting) return;
    entry.starting = true;
    entry.manualLogout = false;

    try {
      if (entry.reconnectTimer) {
        clearTimeout(entry.reconnectTimer);
        entry.reconnectTimer = null;
      }

      const { state, saveCreds } = await usePostgresAuthState(this.pool, entry.instanceName);
      const { version } = await fetchLatestBaileysVersion();

      const sock = makeWASocket({
        version,
        auth: state,
        logger: this.logger.child({ instance: entry.instanceName, level: "warn" }),
        printQRInTerminal: false,
        generateHighQualityLinkPreview: false,
        syncFullHistory: false,
        markOnlineOnConnect: false,
      });

      entry.sock = sock;
      entry.state = "connecting";

      sock.ev.on("creds.update", saveCreds);

      sock.ev.on("connection.update", async (update) => {
        const { connection, lastDisconnect, qr } = update;

        if (qr) {
          entry.qrRaw = qr;
          try {
            entry.qrBase64 = await QRCode.toDataURL(qr);
          } catch (err) {
            this.logger.error({ err, instance: entry.instanceName }, "Failed to render QR");
          }
          entry.state = "connecting";
        }

        if (connection === "open") {
          entry.state = "open";
          entry.qrRaw = null;
          entry.qrBase64 = null;
          entry.ownerJid = sock.user?.id ? jidNormalizedUser(sock.user.id) : null;
          this.logger.info(
            { instance: entry.instanceName, ownerJid: entry.ownerJid },
            "WhatsApp connected"
          );
          await this._emitWebhook(entry, "CONNECTION_UPDATE", { state: "open" });
        }

        if (connection === "close") {
          entry.state = "close";
          entry.sock = null;
          const statusCode = lastDisconnect?.error?.output?.statusCode;
          const isLoggedOut = statusCode === DisconnectReason.loggedOut;

          await this._emitWebhook(entry, "CONNECTION_UPDATE", { state: "close" });

          if (entry.manualLogout || isLoggedOut) {
            this.logger.info(
              { instance: entry.instanceName, isLoggedOut },
              "Session logged out; clearing auth state"
            );
            entry.qrBase64 = null;
            entry.qrRaw = null;
            entry.ownerJid = null;
            await deleteInstanceAuth(this.pool, entry.instanceName);
          } else {
            this.logger.warn(
              { instance: entry.instanceName, statusCode },
              "Connection closed; scheduling reconnect"
            );
            entry.reconnectTimer = setTimeout(() => {
              this._startSocket(entry).catch((err) =>
                this.logger.error({ err, instance: entry.instanceName }, "Reconnect failed")
              );
            }, 3000);
          }
        }
      });

      sock.ev.on("messages.upsert", async ({ messages, type }) => {
        if (type !== "notify" && type !== "append") return;
        const enriched = [];

        for (const msg of messages || []) {
          if (!msg || !msg.key) continue;
          if (msg.key.fromMe && this._isRecentlySentByUs(msg.key.id)) continue;
          const copy = await this._enrichLidMessage(sock, msg);
          await this._cacheInboundMedia(sock, msg, copy);
          enriched.push(copy);
        }

        if (enriched.length > 0) {
          await this._emitWebhook(entry, "MESSAGES_UPSERT", enriched);
        }
      });
    } finally {
      entry.starting = false;
    }
  }

  async _enrichLidMessage(sock, msg) {
    const key = { ...(msg.key || {}) };
    const enriched = { ...msg, key };
    const remoteJid = String(key.remoteJid || "");

    const lidMapping = sock.signalRepository?.lidMapping;
    if (lidMapping && remoteJid.endsWith("@lid") && !key.remoteJidAlt && !key.senderPn) {
      try {
        const pnJid = await lidMapping.getPNForLID(remoteJid);
        if (pnJid) {
          key.remoteJidAlt = pnJid;
          enriched.senderPn = extractDigits(pnJid);
        }
      } catch (err) {
        this.logger.debug({ err, remoteJid }, "getPNForLID failed");
      }
    }

    const participant = String(key.participant || "");
    if (lidMapping && participant.endsWith("@lid") && !key.participantAlt) {
      try {
        const pnJid = await lidMapping.getPNForLID(participant);
        if (pnJid) {
          key.participantAlt = pnJid;
        }
      } catch (err) {
        this.logger.debug({ err, participant }, "getPNForLID for participant failed");
      }
    }

    return enriched;
  }

  _pruneMediaCache() {
    const now = Date.now();
    for (const [id, item] of this.mediaCache.entries()) {
      if (item.expiresAt <= now) {
        this.mediaCache.delete(id);
      }
    }
    while (this.mediaCache.size > MEDIA_CACHE_MAX_ITEMS) {
      const oldestKey = this.mediaCache.keys().next().value;
      if (!oldestKey) break;
      this.mediaCache.delete(oldestKey);
    }
  }

  async _cacheInboundMedia(sock, rawMsg, enriched) {
    const m = rawMsg?.message || {};
    const mediaTypes = [
      ["imageMessage", "image/jpeg", "image.jpg"],
      ["videoMessage", "video/mp4", "video.mp4"],
      ["audioMessage", "audio/ogg", "audio.ogg"],
      ["documentMessage", "application/octet-stream", "document"],
    ];

    let found = null;
    for (const [keyName, fallbackMime, fallbackName] of mediaTypes) {
      if (m[keyName] && typeof m[keyName] === "object") {
        found = { keyName, obj: m[keyName], fallbackMime, fallbackName };
        break;
      }
    }
    if (!found) return;

    const rawLen = found.obj.fileLength;
    const fileLength = typeof rawLen === "number" ? rawLen : Number(rawLen?.low || rawLen || 0);
    if (fileLength > MAX_INBOUND_MEDIA_BYTES) {
      enriched.mediaTooLarge = true;
      return;
    }

    try {
      const buffer = await downloadMediaMessage(
        rawMsg,
        "buffer",
        {},
        { logger: this.logger, reuploadRequest: sock.updateMediaMessage }
      );
      if (!buffer || buffer.length > MAX_INBOUND_MEDIA_BYTES) return;

      this._pruneMediaCache();
      const mediaId = crypto.randomBytes(16).toString("hex");
      let finalBuffer = buffer;
      let mimetype = String(found.obj.mimetype || found.fallbackMime).split(";")[0].trim();
      let filename = String(found.obj.fileName || found.fallbackName);

      if (found.keyName === "audioMessage" && !mimetype.includes("mpeg")) {
        const mp3Buf = await this._runFfmpeg(
          ["-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-vn", "-c:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"],
          buffer
        );
        if (mp3Buf) {
          finalBuffer = mp3Buf;
          mimetype = "audio/mpeg";
          filename = "voice-note.mp3";
        }
      }

      this.mediaCache.set(mediaId, {
        buffer: finalBuffer,
        mimetype,
        filename,
        expiresAt: Date.now() + MEDIA_CACHE_TTL_MS,
      });

      enriched.mediaId = mediaId;
      enriched.mediaMime = mimetype;
      enriched.mediaFilename = filename;
    } catch (err) {
      this.logger.warn({ err, msgId: rawMsg?.key?.id }, "Failed to download inbound media");
    }
  }

  getMedia(mediaId) {
    this._pruneMediaCache();
    const item = this.mediaCache.get(mediaId);
    if (!item) return null;
    return item;
  }

  async _emitWebhook(entry, event, data) {
    if (!entry.webhookEnabled || !entry.webhookUrl) return;
    try {
      const resp = await fetch(entry.webhookUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          event,
          instance: entry.instanceName,
          data,
        }),
        signal: AbortSignal.timeout(10000),
      });
      if (!resp.ok) {
        this.logger.warn(
          { instance: entry.instanceName, event, status: resp.status },
          "Webhook delivery returned non-2xx"
        );
      }
    } catch (err) {
      this.logger.error(
        { err, instance: entry.instanceName, event },
        "Webhook delivery failed"
      );
    }
  }

  async connectInstance(instanceName) {
    const entry = await this.ensureInstance(instanceName);
    if (entry.state === "open") {
      return { instance: { instanceName, state: "open" } };
    }

    // Wait briefly up to 5s for QR code if socket just started
    for (let i = 0; i < 20; i++) {
      if (entry.qrBase64 || entry.state === "open") break;
      await new Promise((r) => setTimeout(r, 250));
    }

    if (entry.state === "open") {
      return { instance: { instanceName, state: "open" } };
    }

    return {
      base64: entry.qrBase64,
      code: entry.qrRaw,
      qrcode: { base64: entry.qrBase64, code: entry.qrRaw },
    };
  }

  getConnectionState(instanceName) {
    const entry = this.sessions.get(instanceName);
    if (!entry) {
      return null;
    }
    const phone = extractDigits(entry.ownerJid);
    return {
      instance: {
        instanceName,
        state: entry.state,
        ownerJid: entry.ownerJid,
        phone: phone || null,
      },
    };
  }

  async setWebhook(instanceName, webhookUrl, enabled = true) {
    const entry = await this.ensureInstance(instanceName, webhookUrl, enabled);
    entry.webhookUrl = webhookUrl;
    entry.webhookEnabled = enabled;
    await saveInstanceRecord(this.pool, instanceName, webhookUrl, enabled);
    return {
      webhook: {
        instanceName,
        url: webhookUrl,
        enabled,
      },
    };
  }

  async logoutInstance(instanceName) {
    const entry = this.sessions.get(instanceName);
    if (!entry) return { status: "ok" };

    entry.manualLogout = true;
    if (entry.reconnectTimer) {
      clearTimeout(entry.reconnectTimer);
      entry.reconnectTimer = null;
    }
    if (entry.sock) {
      try {
        await entry.sock.logout();
      } catch {
        // Ignore if already closed
      }
      entry.sock = null;
    }
    entry.state = "close";
    entry.qrBase64 = null;
    entry.qrRaw = null;
    entry.ownerJid = null;
    await deleteInstanceAuth(this.pool, instanceName);
    return { status: "ok" };
  }

  async deleteInstance(instanceName) {
    await this.logoutInstance(instanceName);
    this.sessions.delete(instanceName);
    await deleteInstanceRecord(this.pool, instanceName);
    return { status: "deleted" };
  }

  _runFfmpeg(args, inputBuf) {
    return new Promise((resolve) => {
      const ff = spawn("ffmpeg", args);
      const chunks = [];
      ff.stdout.on("data", (d) => chunks.push(d));
      ff.on("error", () => resolve(null));
      ff.on("close", (code) => {
        resolve(code === 0 && chunks.length > 0 ? Buffer.concat(chunks) : null);
      });
      ff.stdin.write(inputBuf);
      ff.stdin.end();
    });
  }

  _computeWaveformFromPcm(pcmBuf) {
    if (!pcmBuf || pcmBuf.length < 128) return null;
    const totalSamples = Math.floor(pcmBuf.length / 2);
    const buckets = 64;
    const blockSize = Math.max(1, Math.floor(totalSamples / buckets));
    const raw = [];
    let maxVal = 0;
    for (let i = 0; i < buckets; i++) {
      const start = i * blockSize;
      let sum = 0;
      for (let j = 0; j < blockSize && start + j < totalSamples; j++) {
        sum += Math.abs(pcmBuf.readInt16LE((start + j) * 2));
      }
      const avg = sum / blockSize;
      raw.push(avg);
      if (avg > maxVal) maxVal = avg;
    }
    const mult = maxVal > 0 ? 1 / maxVal : 0;
    return new Uint8Array(raw.map((v) => Math.min(100, Math.max(2, Math.floor(v * mult * 100)))));
  }

  async _toOpusOggAndWaveform(mediaUrl) {
    try {
      const resp = await fetch(mediaUrl, { signal: AbortSignal.timeout(15000) });
      if (!resp.ok) return null;
      const inputBuf = Buffer.from(await resp.arrayBuffer());
      const [oggBuffer, pcmBuffer] = await Promise.all([
        this._runFfmpeg(
          [
            "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
            "-vn", "-c:a", "libopus", "-b:a", "32k", "-ar", "48000", "-ac", "1", "-f", "ogg", "pipe:1",
          ],
          inputBuf
        ),
        this._runFfmpeg(
          [
            "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
            "-vn", "-f", "s16le", "-ac", "1", "-ar", "8000", "pipe:1",
          ],
          inputBuf
        ),
      ]);
      if (!oggBuffer) return null;
      return { oggBuffer, waveform: this._computeWaveformFromPcm(pcmBuffer) };
    } catch {
      return null;
    }
  }

  async _attachLidIfKnown(sock, jid, result) {
    if (!result || !jid || jid.endsWith("@lid")) return result;
    try {
      const mappings = await sock.signalRepository?.lidMapping?.getLIDForPN(jid);
      const lid = Array.isArray(mappings) && mappings[0]?.lid ? mappings[0].lid : null;
      if (lid) {
        return { ...result, lid };
      }
    } catch {
      // Best-effort only
    }
    return result;
  }

  async sendText(instanceName, number, text) {
    const entry = this.sessions.get(instanceName);
    if (!entry || !entry.sock || entry.state !== "open") {
      throw new Error(`Instance ${instanceName} is not connected`);
    }
    const jid = toWhatsAppJid(number);
    if (!jid) {
      throw new Error("Invalid recipient number");
    }
    const prev = entry.sendQueue || Promise.resolve();
    const task = prev.catch(() => {}).then(async () => {
      try {
        await entry.sock.presenceSubscribe(jid);
      } catch {
        // Best-effort
      }
      try {
        await entry.sock.sendPresenceUpdate("composing", jid);
      } catch {
        // Best-effort
      }
      const typingMs = 1000 + Math.floor(Math.random() * 1200);
      await new Promise((r) => setTimeout(r, typingMs));
      try {
        await entry.sock.sendPresenceUpdate("paused", jid);
      } catch {
        // Best-effort
      }

      const sent = await entry.sock.sendMessage(jid, { text: String(text || "") });
      this._rememberSentMsg(sent);
      const res = await this._attachLidIfKnown(entry.sock, jid, sent || {});
      const cooldownMs = 600 + Math.floor(Math.random() * 700);
      await new Promise((r) => setTimeout(r, cooldownMs));
      return res;
    });
    entry.sendQueue = task;
    return await task;
  }

  async sendMedia(instanceName, number, mediaUrl, mediatype = "document", caption = "", fileName = null) {
    const entry = this.sessions.get(instanceName);
    if (!entry || !entry.sock || entry.state !== "open") {
      throw new Error(`Instance ${instanceName} is not connected`);
    }
    const jid = toWhatsAppJid(number);
    if (!jid) {
      throw new Error("Invalid recipient number");
    }

    let payload;
    if (mediatype === "image") {
      payload = { image: { url: mediaUrl }, caption: caption || undefined };
    } else if (mediatype === "video") {
      payload = { video: { url: mediaUrl }, caption: caption || undefined };
    } else if (mediatype === "audio") {
      const audioData = await this._toOpusOggAndWaveform(mediaUrl);
      if (audioData) {
        payload = {
          audio: audioData.oggBuffer,
          ptt: true,
          mimetype: "audio/ogg; codecs=opus",
          ...(audioData.waveform ? { waveform: audioData.waveform } : {}),
        };
      } else {
        payload = { audio: { url: mediaUrl }, ptt: true };
      }
    } else {
      payload = {
        document: { url: mediaUrl },
        fileName: fileName || "document",
        caption: caption || undefined,
      };
    }

    const presenceType = mediatype === "audio" ? "recording" : "composing";
    const prev = entry.sendQueue || Promise.resolve();
    const task = prev.catch(() => {}).then(async () => {
      try {
        await entry.sock.sendPresenceUpdate(presenceType, jid);
      } catch {
        // Best-effort
      }
      const typingMs = 1000 + Math.floor(Math.random() * 1200);
      await new Promise((r) => setTimeout(r, typingMs));
      try {
        await entry.sock.sendPresenceUpdate("paused", jid);
      } catch {
        // Best-effort
      }

      const sent = await entry.sock.sendMessage(jid, payload);
      this._rememberSentMsg(sent);
      const res = await this._attachLidIfKnown(entry.sock, jid, sent || {});
      const cooldownMs = 600 + Math.floor(Math.random() * 700);
      await new Promise((r) => setTimeout(r, cooldownMs));
      return res;
    });
    entry.sendQueue = task;
    return await task;
  }

  async lookupWhatsappNumbers(instanceName, numbers) {
    const entry = this.sessions.get(instanceName);
    if (!entry || !entry.sock || entry.state !== "open") {
      return [];
    }
    const results = [];
    for (const num of numbers || []) {
      const jid = toWhatsAppJid(num);
      if (!jid) continue;
      try {
        const [waInfo] = await entry.sock.onWhatsApp(jid);
        const mappings = await entry.sock.signalRepository?.lidMapping?.getLIDForPN(jid);
        const lid = Array.isArray(mappings) && mappings[0]?.lid ? mappings[0].lid : undefined;
        results.push({
          exists: Boolean(waInfo?.exists),
          jid: waInfo?.jid || jid,
          lid: waInfo?.lid || lid,
        });
      } catch {
        // Ignore single number failure
      }
    }
    return results;
  }

  async listGroups(instanceName) {
    const entry = this.sessions.get(instanceName);
    if (!entry || !entry.sock || entry.state !== "open") {
      throw new Error(`Instance ${instanceName} is not connected`);
    }
    const groupsMap = await entry.sock.groupFetchAllParticipating();
    return Object.values(groupsMap || {})
      .map((g) => ({
        id: g.id,
        subject: g.subject || g.id,
        size: g.size || (Array.isArray(g.participants) ? g.participants.length : 0),
      }))
      .sort((a, b) => a.subject.localeCompare(b.subject));
  }
}
