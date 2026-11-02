// localStorage can be missing or full on a locked-down PC: every access is guarded, and the
// kiosk works without it (it only loses the local copy across a reload).
/** Local copies of a student's answers and screen state (keyed per student and exam). */
export const ANSWERS_PREFIX = "momtahan:answers:";

export function readJson<T>(key: string): T | null {
  try {
    const raw = window.localStorage.getItem(key);
    return raw === null ? null : (JSON.parse(raw) as T);
  } catch {
    return null;
  }
}

export function writeJson(key: string, value: unknown): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // storage unavailable: the in-memory copy still retries until the master confirms
  }
}

export function remove(key: string): void {
  try {
    window.localStorage.removeItem(key);
  } catch {
    // nothing to clean
  }
}

/** Remove every key that starts with `prefix` (the PC moves on to the next student). */
export function removePrefix(prefix: string): void {
  try {
    const keys: string[] = [];
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const key = window.localStorage.key(i);
      if (key?.startsWith(prefix)) keys.push(key);
    }
    for (const key of keys) window.localStorage.removeItem(key);
  } catch {
    // nothing to clean
  }
}
