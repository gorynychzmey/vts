// The host context every MCP Apps view applies the same way: the host's
// theme and CSS variables go onto the document, and its locale picks the
// view's language. Included in every view by vts/mcp/ui/__init__.py.
var VtsHostContext = (function() {
  // Applies `ctx` (bridge.hostContext, possibly absent) and returns the
  // two-letter language for the caller to pick its own messages with.
  function apply(ctx) {
    ctx = ctx || {};
    var lang = String(ctx.locale || navigator.language || "en").slice(0, 2).toLowerCase();
    if (ctx.theme) document.documentElement.setAttribute("data-theme", ctx.theme);
    var vars = ctx.styles && ctx.styles.variables;
    if (vars) {
      for (var name in vars) {
        if (name.indexOf("--") === 0) document.documentElement.style.setProperty(name, vars[name]);
      }
    }
    return lang;
  }

  return { apply: apply };
})();
