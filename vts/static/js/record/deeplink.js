// record/deeplink.js — the moment a link into a recording names.
// ES module, no globals.
//
// A citation is only a citation if following it lands on the passage. Both
// ?t=12.5 and #t=12.5 are read: a query string survives copy-paste through
// more tools, while a fragment never reaches the server, which is the better
// default for a link that names a moment in someone's recording. ?cue= (or
// #cue=) addresses a sentence directly; the player core lets it win over a
// time. The query is read first, then the fragment.

function param(location, name) {
  try {
    const value = new URLSearchParams(location.search || "").get(name);
    if (value !== null) return value;
    const hash = location.hash || "";
    if (hash) {
      const m = hash.match(new RegExp("(?:^#|&)" + name + "=([^&]+)"));
      if (m) return decodeURIComponent(m[1]);
    }
  } catch {
    return null;
  }
  return null;
}

// {seconds, cue}: each null when the link does not name it. A malformed
// ?t=abc gives null, never 0 — seeking to 0:00 would look like the link
// worked and lie about where the citation pointed.
export function readDeepLink(location) {
  const raw = param(location, "t");
  const seconds = raw === null || raw === "" ? NaN : parseFloat(raw);
  return { seconds: Number.isNaN(seconds) ? null : seconds, cue: param(location, "cue") };
}
