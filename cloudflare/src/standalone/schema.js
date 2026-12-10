// Keep this migration identical to schema.sql; initialization is an explicit setup step.
export const SCHEMA_SQL=`CREATE TABLE IF NOT EXISTS artist_library (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, entries TEXT NOT NULL);
INSERT OR IGNORE INTO artist_library VALUES (1,0,'[]');
CREATE TABLE IF NOT EXISTS gallery_images (provider TEXT NOT NULL CHECK(provider IN ('kaggle','colab')), name TEXT NOT NULL, t INTEGER NOT NULL, metadata TEXT NOT NULL, r2_key TEXT NOT NULL, PRIMARY KEY(provider,name));
CREATE INDEX IF NOT EXISTS gallery_order ON gallery_images(t DESC,provider,name);
CREATE TABLE IF NOT EXISTS gallery_deleted (provider TEXT NOT NULL, name TEXT NOT NULL, deleted_at INTEGER NOT NULL, PRIMARY KEY(provider,name));
CREATE TABLE IF NOT EXISTS workflows (name TEXT PRIMARY KEY, bundle TEXT NOT NULL, workflow_hash TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS workflow_selection (provider TEXT PRIMARY KEY CHECK(provider IN ('kaggle','colab')), active TEXT REFERENCES workflows(name) ON DELETE SET NULL);
INSERT OR IGNORE INTO workflow_selection VALUES ('kaggle',NULL),('colab',NULL);
CREATE TABLE IF NOT EXISTS auth_attempts (client TEXT PRIMARY KEY, failures INTEGER NOT NULL, locked_until INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS gallery_projects (name TEXT PRIMARY KEY, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS generation_queue (id TEXT PRIMARY KEY, provider TEXT NOT NULL CHECK(provider IN ('kaggle','colab')), title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued', snapshot_json TEXT NOT NULL, progress_json TEXT, result_json TEXT, error TEXT NOT NULL DEFAULT '', do_job_id TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, started_at INTEGER NOT NULL DEFAULT 0, completed_at INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_generation_queue_order ON generation_queue(created_at DESC);
CREATE TABLE IF NOT EXISTS queue_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO queue_meta VALUES ('concurrency','1');
CREATE TABLE IF NOT EXISTS studio_records (kind TEXT NOT NULL, id TEXT NOT NULL, value TEXT NOT NULL, updated_at INTEGER NOT NULL, PRIMARY KEY(kind,id));
CREATE TABLE IF NOT EXISTS usage_ledger (id TEXT PRIMARY KEY, account_id TEXT NOT NULL, mode TEXT NOT NULL, timestamp INTEGER NOT NULL, remaining REAL, burn_rate REAL NOT NULL DEFAULT 0, consumed REAL NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS usage_time ON usage_ledger(timestamp);
`;
const initialized = new WeakMap();
export async function ensureSchema(env){
  if(!env.KOMA_DB)throw new Error('KOMA_DB binding is required');
  let promise=initialized.get(env.KOMA_DB);
  if(!promise){promise=env.KOMA_DB.exec(SCHEMA_SQL).catch(error=>{initialized.delete(env.KOMA_DB);throw error;});initialized.set(env.KOMA_DB,promise);}
  return promise;
}
export const initializeSchema=ensureSchema;
