import "dotenv/config";
import express from "express";
import pino from "pino";
import { createPgPool, initSchema } from "./pgAuthState.js";
import { SessionManager } from "./sessionManager.js";

const PORT = Number(process.env.PORT || 8080);
const API_KEY = process.env.WA_ENGINE_API_KEY || process.env.EVOLUTION_API_KEY || "";
const DATABASE_URL = process.env.DATABASE_URL || "";

const logger = pino({ level: process.env.LOG_LEVEL || "info" });
const pool = createPgPool(DATABASE_URL);
const sessions = new SessionManager(pool, logger);

const app = express();
app.use(express.json({ limit: "10mb" }));

app.get("/", (_req, res) => {
  res.json({ status: "ok", engine: "wa-engine" });
});

app.get("/health", (_req, res) => {
  res.json({ status: "ok", engine: "wa-engine", instances: sessions.sessions.size });
});

app.use((req, res, next) => {
  if (!API_KEY) return next();
  const headerKey =
    req.headers["apikey"] ||
    (req.headers["authorization"] || "").replace(/^Bearer\s+/i, "");
  if (headerKey !== API_KEY) {
    return res.status(401).json({ error: "Unauthorized" });
  }
  return next();
});

app.post("/instance/create", async (req, res) => {
  try {
    const instanceName = req.body?.instanceName;
    if (!instanceName) {
      return res.status(400).json({ error: "instanceName is required" });
    }
    await sessions.ensureInstance(instanceName);
    const qrData = await sessions.connectInstance(instanceName);
    return res.status(201).json({
      instance: { instanceName, status: "created" },
      ...qrData,
    });
  } catch (err) {
    logger.error({ err }, "POST /instance/create failed");
    return res.status(500).json({ error: err.message });
  }
});

app.get("/instance/connect/:instanceName", async (req, res) => {
  try {
    const data = await sessions.connectInstance(req.params.instanceName);
    return res.json(data);
  } catch (err) {
    logger.error({ err }, "GET /instance/connect failed");
    return res.status(500).json({ error: err.message });
  }
});

app.get("/instance/connectionState/:instanceName", (req, res) => {
  const state = sessions.getConnectionState(req.params.instanceName);
  if (!state) {
    return res.status(404).json({ error: "Instance not found" });
  }
  return res.json(state);
});

app.post("/webhook/set/:instanceName", async (req, res) => {
  try {
    const body = req.body?.webhook || req.body || {};
    const url = body.url;
    const enabled = body.enabled !== false;
    if (!url) {
      return res.status(400).json({ error: "webhook url is required" });
    }
    const result = await sessions.setWebhook(req.params.instanceName, url, enabled);
    return res.json(result);
  } catch (err) {
    logger.error({ err }, "POST /webhook/set failed");
    return res.status(500).json({ error: err.message });
  }
});

app.delete("/instance/logout/:instanceName", async (req, res) => {
  try {
    const result = await sessions.logoutInstance(req.params.instanceName);
    return res.json(result);
  } catch (err) {
    logger.error({ err }, "DELETE /instance/logout failed");
    return res.status(500).json({ error: err.message });
  }
});

app.delete("/instance/delete/:instanceName", async (req, res) => {
  try {
    const result = await sessions.deleteInstance(req.params.instanceName);
    return res.json(result);
  } catch (err) {
    logger.error({ err }, "DELETE /instance/delete failed");
    return res.status(500).json({ error: err.message });
  }
});

app.post("/message/sendText/:instanceName", async (req, res) => {
  try {
    const number = req.body?.number;
    const text = req.body?.text ?? req.body?.textMessage?.text;
    if (!number || !text) {
      return res.status(400).json({ error: "number and text are required" });
    }
    const result = await sessions.sendText(req.params.instanceName, number, text);
    return res.json(result);
  } catch (err) {
    logger.error({ err }, "POST /message/sendText failed");
    return res.status(500).json({ error: err.message });
  }
});

app.post("/message/sendMedia/:instanceName", async (req, res) => {
  try {
    const { number, media, mediatype, caption, fileName } = req.body || {};
    if (!number || !media) {
      return res.status(400).json({ error: "number and media are required" });
    }
    const result = await sessions.sendMedia(
      req.params.instanceName,
      number,
      media,
      mediatype,
      caption,
      fileName
    );
    return res.json(result);
  } catch (err) {
    logger.error({ err }, "POST /message/sendMedia failed");
    return res.status(500).json({ error: err.message });
  }
});

app.post("/chat/whatsappNumbers/:instanceName", async (req, res) => {
  try {
    const numbers = Array.isArray(req.body?.numbers) ? req.body.numbers : [];
    const results = await sessions.lookupWhatsappNumbers(req.params.instanceName, numbers);
    return res.json(results);
  } catch (err) {
    logger.error({ err }, "POST /chat/whatsappNumbers failed");
    return res.status(500).json({ error: err.message });
  }
});

app.get("/group/fetchAll/:instanceName", async (req, res) => {
  try {
    const groups = await sessions.listGroups(req.params.instanceName);
    return res.json(groups);
  } catch (err) {
    logger.error({ err }, "GET /group/fetchAll failed");
    return res.status(500).json({ error: err.message });
  }
});

app.get("/media/:mediaId", (req, res) => {
  const item = sessions.getMedia(req.params.mediaId);
  if (!item) {
    return res.status(404).json({ error: "Media not found or expired" });
  }
  res.setHeader("Content-Type", item.mimetype || "application/octet-stream");
  res.setHeader("Content-Disposition", `inline; filename="${encodeURIComponent(item.filename || "file")}"`);
  return res.send(item.buffer);
});

async function start() {
  await initSchema(pool);
  await sessions.restoreAll();
  app.listen(PORT, () => {
    logger.info({ port: PORT, hasPostgres: Boolean(pool) }, "wa-engine listening");
  });
}

start().catch((err) => {
  logger.error({ err }, "Failed to start wa-engine");
  process.exit(1);
});
