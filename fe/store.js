/*
  Where the tracker's workouts live (#241): Firestore, or Postgres through the connector's tracker API
  (wilo/tracker_api.py). The server decides: GET /tracker/config says {"postgres": true} once WILO_DATABASE_URL is
  set on Render. The answer is kept in localStorage, so a phone that can't reach the server (cold start, offline)
  uses the last one it got; after cutover Firestore is read-only, so a stale answer can't split the data.

  window.__store, the same calls on both:
    listen(onWorkouts, onError)  onWorkouts([{ docId, doc }]) now and on every change; returns unlisten()
    save(docId, fields)          update a workout (an error with code 'not-found' if there's none)
    create(docId, doc)           a workout logged with no plan
    records(excludeDocId)        the records the Finish card compares against ({} if none yet)
    saveRecords(records)         Firestore only: on Postgres records are worked out from the sets
    postgres()                   which one (a promise of true / false)
    settings() / saveSettings(o) the account's tracker settings (#274); Postgres only, null on Firestore

  Postgres: live updates come as server-sent events (GET /tracker/events, read with fetch so the ID token goes in
  a header, not the URL). Each event, and each reconnect, refetches the whole list.
*/
import "./firebase.js";
import { getDoc, setDoc, updateDoc, onSnapshot } from "https://www.gstatic.com/firebasejs/11.0.0/firebase-firestore.js";

const LOCAL = /^(localhost|127\.0\.0\.1)$/.test(location.hostname);
const SERVER = LOCAL ? "http://localhost:8000" : "https://wilo-connector.onrender.com";
const KEY = "wilo-store";
const RETRY_MS = 3000;

const mode = (async () => {
  try {
    const res = await fetch(SERVER + "/tracker/config", { signal: AbortSignal.timeout(8000) });
    const pg = !!(await res.json()).postgres;
    try { localStorage.setItem(KEY, pg ? "postgres" : "firestore"); } catch {}
    return pg;
  } catch {
    try { return localStorage.getItem(KEY) === "postgres"; } catch { return false; }
  }
})();

const a = () => window.__auth;

async function api(path, opts = {}) {
  const user = a() && a().currentUser();
  if (!user) throw new Error("not signed in");
  const res = await fetch(SERVER + path, { ...opts, headers: {
    ...(opts.body ? { "Content-Type": "application/json" } : {}),
    Authorization: "Bearer " + await user.getIdToken() } });
  const out = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(out.error || "HTTP " + res.status), { code: res.status === 404 ? "not-found" : res.status });
  return out;
}
const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body) });

// A timestamp as its local day (YYYY-MM-DD): Postgres keeps a workout's date, not a time.
const day = v => {
  if (/^\d{4}-\d{2}-\d{2}$/.test(v || "")) return v;
  const d = new Date(v || Date.now());
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

const firestore = {
  listen: (on, onErr) => onSnapshot(a().userCol("workouts"),
    snap => on(snap.docs.map(d => ({ docId: d.id, doc: d.data() }))), onErr),
  // The rules answer permission-denied (not not-found) for a doc that isn't there, so check before giving up:
  // the tracker makes the doc on not-found.
  async save(docId, fields) {
    const ref = a().userDoc("workouts", docId);
    try { await updateDoc(ref, fields); }
    catch (err) {
      if (err.code === "permission-denied" && !(await getDoc(ref)).exists())
        throw Object.assign(new Error("not found"), { code: "not-found" });
      throw err;
    }
  },
  create: (docId, doc) => setDoc(a().userDoc("workouts", docId), doc),
  async records() {
    const snap = await getDoc(a().userDoc("coach", "records"));
    return (snap.exists() && snap.data().exercises) || {};
  },
  saveRecords: records => setDoc(a().userDoc("coach", "records"), { exercises: records, updatedAt: new Date().toISOString() }),
};

const postgres = {
  listen(on, onErr) {
    // fails: errors since the last good load. A connection that drops (LTE, the phone sleeping; Safari says
    // "Load failed") reconnects quietly; only a reconnect that fails too is shown (#270).
    let stopped = false, ctrl = null, fails = 0;
    const load = async () => on((await api("/tracker/workouts")).workouts.map(({ docId, ...doc }) => ({ docId, doc })));
    (async () => {
      while (!stopped) {
        try {
          ctrl = new AbortController();
          const user = a().currentUser();
          const res = await fetch(SERVER + "/tracker/events", { signal: ctrl.signal,
            headers: { Authorization: "Bearer " + await user.getIdToken() } });
          if (!res.ok) throw new Error("live updates: HTTP " + res.status);
          await load();   // after subscribing, so nothing in between is missed
          fails = 0;
          const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
          let buf = "";
          for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            buf += value;
            let i;
            while ((i = buf.indexOf("\n\n")) >= 0) {
              const event = buf.slice(0, i);
              buf = buf.slice(i + 2);
              if (/^data: changed$/m.test(event)) await load();
            }
          }
        } catch (err) {
          if (stopped) return;
          if (++fails > 1) onErr(err);
        }
        if (!stopped) await new Promise(r => setTimeout(r, RETRY_MS));
      }
    })();
    return () => { stopped = true; if (ctrl) ctrl.abort(); };
  },
  save: (docId, fields) => post("/tracker/save", { docId, ...fields }),
  create: (docId, doc) => post("/tracker/save", { docId, ...doc, assignedFor: day(doc.assignedFor) }),
  records: async exclude => (await api("/tracker/records" + (exclude ? "?exclude=" + encodeURIComponent(exclude) : ""))).exercises,
  saveRecords: async () => {},
  settings: async () => (await api("/tracker/settings")).settings,
  saveSettings: o => post("/tracker/settings", o),
};

const pick = async () => (await mode) ? postgres : firestore;

window.__store = {
  postgres: () => mode,
  listen(on, onErr) {
    let off = null, stopped = false;
    pick().then(s => { if (!stopped) off = s.listen(on, onErr); });
    return () => { stopped = true; if (off) off(); };
  },
  save: async (docId, fields) => (await pick()).save(docId, fields),
  create: async (docId, doc) => (await pick()).create(docId, doc),
  records: async exclude => (await pick()).records(exclude),
  saveRecords: async records => (await pick()).saveRecords(records),
  settings: async () => (await mode) ? postgres.settings() : null,
  saveSettings: async o => (await mode) ? postgres.saveSettings(o) : null,
};
