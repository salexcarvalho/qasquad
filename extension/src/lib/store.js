/*
 * IndexedDB persistence shared by the service worker, the offscreen document and the popup (they
 * all run in the extension origin). The MV3 service worker is stopped by Chrome after about 30 s
 * of inactivity, so nothing that matters is kept in memory: every event is written here at once.
 *
 * Object stores: `sessions` (one finished recording, keyed by id) and `events`, `video`, `frames`
 * (append-only rows with a `session` index).
 */
(function (root) {
  "use strict";

  const DB_NAME = "qa-squad-recorder";
  const DB_VERSION = 1;
  const SESSION_INDEX = "session";
  const APPEND_STORES = ["events", "video", "frames"];

  let dbPromise = null;

  function open() {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve, reject) => {
      const request = root.indexedDB.open(DB_NAME, DB_VERSION);
      request.onupgradeneeded = () => {
        const db = request.result;
        db.createObjectStore("sessions", { keyPath: "id" });
        for (const name of APPEND_STORES) {
          db.createObjectStore(name, { keyPath: "key", autoIncrement: true }).createIndex(SESSION_INDEX, SESSION_INDEX);
        }
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    return dbPromise;
  }

  async function run(storeNames, mode, work) {
    const db = await open();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(storeNames, mode);
      let result;
      tx.oncomplete = () => resolve(result);
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error);
      work(tx, (value) => {
        result = value;
      });
    });
  }

  function request(req, done) {
    req.onsuccess = () => done(req.result);
  }

  const api = {
    open,
    addMany(store, rows) {
      return run([store], "readwrite", (tx) => {
        const target = tx.objectStore(store);
        rows.forEach((row) => target.add(row));
      });
    },
    put(store, row) {
      return run([store], "readwrite", (tx) => {
        tx.objectStore(store).put(row);
      });
    },
    get(store, key) {
      return run([store], "readonly", (tx, set) => request(tx.objectStore(store).get(key), set));
    },
    list(store) {
      return run([store], "readonly", (tx, set) => request(tx.objectStore(store).getAll(), set));
    },
    bySession(store, session) {
      return run([store], "readonly", (tx, set) => request(tx.objectStore(store).index(SESSION_INDEX).getAll(session), set));
    },
    countBySession(store, session) {
      return run([store], "readonly", (tx, set) => request(tx.objectStore(store).index(SESSION_INDEX).count(session), set));
    },
    removeSession(session) {
      return run(["sessions", ...APPEND_STORES], "readwrite", (tx) => {
        tx.objectStore("sessions").delete(session);
        for (const name of APPEND_STORES) {
          const cursorRequest = tx.objectStore(name).index(SESSION_INDEX).openKeyCursor(root.IDBKeyRange.only(session));
          cursorRequest.onsuccess = () => {
            const cursor = cursorRequest.result;
            if (!cursor) return;
            tx.objectStore(name).delete(cursor.primaryKey);
            cursor.continue();
          };
        }
      });
    },
  };

  (root.__qaSquadLibs = root.__qaSquadLibs || {}).store = api;
})(globalThis);
