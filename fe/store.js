/*
  Where the tracker's workouts live (#241): Postgres, through the connector's tracker API (wilo/tracker_api.py).
  Firestore's users/{uid}/workouts are a read-only backup from before the switch (firestore.rules).

  window.__store:
    listen(onWorkouts, onError)  onWorkouts([{ docId, doc }]) now and on every change; returns unlisten()
    save(docId, fields)          update a workout (an error with code 'not-found' if there's none)
    create(docId, doc)           a workout logged with no plan
    records(excludeDocId)        the records the Finish card compares against ({} if none yet), worked out from the
                                 sets, leaving out the workout on screen
    flashback(docId, log, today) "this was you a month ago" lines for the Finish card

  Live updates come as server-sent events (GET /tracker/events, read with fetch so the ID token goes in a header,
  not the URL). Each event, and each reconnect, refetches the whole list.
*/
const LOCAL = /^(localhost|127\.0\.0\.1)$/.test(location.hostname);
const SERVER = LOCAL ? "http://localhost:8000" : "https://wilo-connector.onrender.com";
const RETRY_MS = 3000;

const a = () => window.__auth;

async function api(path, opts = {}) {
  const user = a() && a().currentUser();
  if (!user) throw new Error("not signed in");
  const res = await fetch(SERVER + path, { ...opts, headers: {
    ...(opts.body ? { "Content-Type": "application/json" } : {}),
    Authorization: "Bearer " + await user.getIdToken() } });
  const out = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(out.error || "HTTP " + res.status), { code: res.status === 404 ? "not-found" : res.status, workout: out.workout });
  return out;
}
const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body) });

// A timestamp as its local day (YYYY-MM-DD): Postgres keeps a workout's date, not a time.
const day = v => {
  if (/^\d{4}-\d{2}-\d{2}$/.test(v || "")) return v;
  const d = new Date(v || Date.now());
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

window.__store = {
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
  flashback: async (docId, log, today) => (await post("/tracker/flashback", { docId, log, today })).flashback,
};
