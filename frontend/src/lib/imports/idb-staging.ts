/**
 * Local-first staging store for large CSV / Excel ERP imports.
 *
 * Raw parsed rows live in IndexedDB (handles 50k+ rows asynchronously without
 * hitting localStorage's ~5 MB cap), while lightweight resume metadata sits
 * in localStorage so an interrupted import can resume at the exact batch.
 */

const DB_NAME = "ai_accountant_erp_imports_v1";
const DB_VERSION = 1;
const STORE_ROWS = "staged_rows";
const RESUME_LS_KEY = "ai_accountant_active_import_v1";

export interface StagedImportPointer {
  localKey: string;
  jobId: string | null;
  organizationId: string;
  entityType: string;
  filename: string;
  fileSha256: string;
  headers: string[];
  totalRows: number;
  lastValidatedBatch: number;
  lastCommittedBatch: number;
  updatedAt: string;
}

export interface StagedRowRecord {
  id: string; // `${localKey}:${rowIndex}`
  localKey: string;
  rowIndex: number;
  raw: Record<string, unknown>;
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE_ROWS)) {
        const store = db.createObjectStore(STORE_ROWS, { keyPath: "id" });
        store.createIndex("by_local_key", "localKey", { unique: false });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

export async function stageRowsInIndexedDb(
  localKey: string,
  rows: Record<string, unknown>[]
): Promise<void> {
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(STORE_ROWS, "readwrite");
    const store = tx.objectStore(STORE_ROWS);
    rows.forEach((raw, idx) => {
      const rec: StagedRowRecord = {
        id: `${localKey}:${idx}`,
        localKey,
        rowIndex: idx,
        raw,
      };
      store.put(rec);
    });
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
  db.close();
}

export async function readBatchFromIndexedDb(
  localKey: string,
  startIndex: number,
  batchSize: number
): Promise<{ row_index: number; raw: Record<string, unknown> }[]> {
  const db = await openDb();
  const items: { row_index: number; raw: Record<string, unknown> }[] = [];
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(STORE_ROWS, "readonly");
    const store = tx.objectStore(STORE_ROWS);
    let pending = batchSize;
    if (pending <= 0) {
      resolve();
      return;
    }
    for (let i = 0; i < batchSize; i += 1) {
      const idx = startIndex + i;
      const req = store.get(`${localKey}:${idx}`);
      req.onsuccess = () => {
        const res = req.result as StagedRowRecord | undefined;
        if (res) {
          items.push({ row_index: res.rowIndex, raw: res.raw });
        }
        pending -= 1;
        if (pending === 0) resolve();
      };
      req.onerror = () => reject(req.error);
    }
  });
  db.close();
  return items.sort((a, b) => a.row_index - b.row_index);
}

export async function clearStagedRows(localKey: string): Promise<void> {
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(STORE_ROWS, "readwrite");
    const store = tx.objectStore(STORE_ROWS);
    const index = store.index("by_local_key");
    const req = index.openKeyCursor(IDBKeyRange.only(localKey));
    req.onsuccess = () => {
      const cursor = req.result;
      if (cursor) {
        store.delete(cursor.primaryKey);
        cursor.continue();
      } else {
        resolve();
      }
    };
    req.onerror = () => reject(req.error);
  });
  db.close();
}

export function saveImportPointer(ptr: StagedImportPointer): void {
  try {
    localStorage.setItem(RESUME_LS_KEY, JSON.stringify(ptr));
  } catch {
    // Ignore storage quota issues; IndexedDB holds the actual staged rows.
  }
}

export function loadImportPointer(): StagedImportPointer | null {
  try {
    const raw = localStorage.getItem(RESUME_LS_KEY);
    if (!raw) return null;
    return JSON.parse(raw) as StagedImportPointer;
  } catch {
    return null;
  }
}

export function clearImportPointer(): void {
  try {
    localStorage.removeItem(RESUME_LS_KEY);
  } catch {
    // Ignore
  }
}
