// start.js — starts the app — must stay the last classic script.
// Classic script: shares the global scope with the files index.html loads before it.

// On a recording page (/r/{id}) the recording page's module boots instead.
if (!recordPageId()) void bootstrap();
