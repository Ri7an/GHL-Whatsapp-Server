import { BufferJSON, initAuthCreds, proto } from "@whiskeysockets/baileys";
import pg from "pg";

const { Pool } = pg;

export function createPgPool(databaseUrl) {
  if (!databaseUrl) return null;
  const isLocal =
    databaseUrl.includes("localhost") ||
    databaseUrl.includes("127.0.0.1") ||
    databaseUrl.includes(".railway.internal");

  return new Pool({
    connectionString: databaseUrl,
    ssl: isLocal ? false : { rejectUnauthorized: false },
    max: 10,
  });
}

export async function initSchema(pool) {
  if (!pool) return;
  await pool.query(`
    CREATE TABLE IF NOT EXISTS wa_engine_instances (
      instance_name TEXT PRIMARY KEY,
      webhook_url TEXT,
      webhook_enabled BOOLEAN NOT NULL DEFAULT TRUE,
      updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
  `);
  await pool.query(`
    CREATE TABLE IF NOT EXISTS wa_engine_auth (
      instance_name TEXT NOT NULL,
      key_id TEXT NOT NULL,
      data TEXT NOT NULL,
      PRIMARY KEY (instance_name, key_id)
    );
  `);
}

export async function saveInstanceRecord(pool, instanceName, webhookUrl = null, webhookEnabled = true) {
  if (!pool) return;
  await pool.query(
    `
    INSERT INTO wa_engine_instances (instance_name, webhook_url, webhook_enabled, updated_at)
    VALUES ($1, $2, $3, NOW())
    ON CONFLICT (instance_name)
    DO UPDATE SET
      webhook_url = COALESCE(EXCLUDED.webhook_url, wa_engine_instances.webhook_url),
      webhook_enabled = EXCLUDED.webhook_enabled,
      updated_at = NOW();
    `,
    [instanceName, webhookUrl, webhookEnabled]
  );
}

export async function getAllInstanceRecords(pool) {
  if (!pool) return [];
  const res = await pool.query(
    `SELECT instance_name, webhook_url, webhook_enabled FROM wa_engine_instances ORDER BY instance_name ASC`
  );
  return res.rows;
}

export async function deleteInstanceAuth(pool, instanceName) {
  if (!pool) return;
  await pool.query(`DELETE FROM wa_engine_auth WHERE instance_name = $1`, [instanceName]);
}

export async function deleteInstanceRecord(pool, instanceName) {
  if (!pool) return;
  await pool.query(`DELETE FROM wa_engine_auth WHERE instance_name = $1`, [instanceName]);
  await pool.query(`DELETE FROM wa_engine_instances WHERE instance_name = $1`, [instanceName]);
}

export async function usePostgresAuthState(pool, instanceName) {
  const memoryFallback = new Map();

  const readData = async (keyId) => {
    if (!pool) {
      const raw = memoryFallback.get(keyId);
      return raw ? JSON.parse(raw, BufferJSON.reviver) : null;
    }
    const res = await pool.query(
      `SELECT data FROM wa_engine_auth WHERE instance_name = $1 AND key_id = $2`,
      [instanceName, keyId]
    );
    if (!res.rows.length) return null;
    return JSON.parse(res.rows[0].data, BufferJSON.reviver);
  };

  const writeData = async (keyId, value) => {
    const serialized = JSON.stringify(value, BufferJSON.replacer);
    if (!pool) {
      memoryFallback.set(keyId, serialized);
      return;
    }
    await pool.query(
      `
      INSERT INTO wa_engine_auth (instance_name, key_id, data)
      VALUES ($1, $2, $3)
      ON CONFLICT (instance_name, key_id)
      DO UPDATE SET data = EXCLUDED.data;
      `,
      [instanceName, keyId, serialized]
    );
  };

  const removeData = async (keyId) => {
    if (!pool) {
      memoryFallback.delete(keyId);
      return;
    }
    await pool.query(
      `DELETE FROM wa_engine_auth WHERE instance_name = $1 AND key_id = $2`,
      [instanceName, keyId]
    );
  };

  const creds = (await readData("creds")) || initAuthCreds();

  return {
    state: {
      creds,
      keys: {
        get: async (type, ids) => {
          const result = {};
          await Promise.all(
            ids.map(async (id) => {
              let value = await readData(`${type}-${id}`);
              if (type === "app-state-sync-key" && value) {
                value = proto.Message.AppStateSyncKeyData.fromObject(value);
              }
              result[id] = value;
            })
          );
          return result;
        },
        set: async (data) => {
          const tasks = [];
          for (const category of Object.keys(data)) {
            for (const id of Object.keys(data[category])) {
              const value = data[category][id];
              const keyId = `${category}-${id}`;
              tasks.push(value ? writeData(keyId, value) : removeData(keyId));
            }
          }
          await Promise.all(tasks);
        },
      },
    },
    saveCreds: async () => {
      await writeData("creds", creds);
    },
  };
}
