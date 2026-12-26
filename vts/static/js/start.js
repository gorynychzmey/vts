// start.js — starts the app.
// ES module; its own <script type="module"> tag in index.html loads it, the
// first of them. It uses recordPageId of core.js.
import { bootstrap } from "./bootstrap.js";

// On a recording page (/r/{id}) the recording page's module boots instead.
if (!recordPageId()) void bootstrap();
