// Renders the MCP Apps views for a scenario, through the same Python
// functions the server calls. A scenario that assembled a view from the
// template files itself would test its own copy of the assembly, and silently
// go stale whenever the real one changed.
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

export const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

// VTS_PYTHON wins; then the checkout's own .venv (a worktree has its own);
// then whatever python3 is on PATH (CI installs the requirements there).
function python() {
  if (process.env.VTS_PYTHON) return process.env.VTS_PYTHON;
  const venv = path.join(REPO, ".venv", "bin", "python");
  return fs.existsSync(venv) ? venv : "python3";
}

// The MCP Apps player view (`ui://vts/player`) as the server serves it.
export function renderMcpPlayerView() {
  const r = spawnSync(python(), ["-c",
    "import sys; from vts.mcp.ui import player_view_html; sys.stdout.write(player_view_html())"], {
    cwd: REPO, encoding: "utf8",
  });
  if (r.status !== 0) throw new Error(`rendering the MCP player view failed: ${r.stderr}`);
  return r.stdout;
}

// The MCP Apps search view (`ui://vts/search`) as the server serves it.
export function renderMcpSearchView() {
  const r = spawnSync(python(), ["-c",
    "import sys; from vts.mcp.ui import search_view_html; sys.stdout.write(search_view_html())"], {
    cwd: REPO, encoding: "utf8",
  });
  if (r.status !== 0) throw new Error(`rendering the MCP search view failed: ${r.stderr}`);
  return r.stdout;
}

// The MCP Apps summary view (`ui://vts/summary`) as the server serves it.
export function renderMcpSummaryView() {
  const r = spawnSync(python(), ["-c",
    "import sys; from vts.mcp.ui import summary_view_html; sys.stdout.write(summary_view_html())"], {
    cwd: REPO, encoding: "utf8",
  });
  if (r.status !== 0) throw new Error(`rendering the MCP summary view failed: ${r.stderr}`);
  return r.stdout;
}

// The MCP Apps speakers view (`ui://vts/speakers`) as the server serves it.
export function renderMcpSpeakersView() {
  const r = spawnSync(python(), ["-c",
    "import sys; from vts.mcp.ui import speakers_view_html; sys.stdout.write(speakers_view_html())"], {
    cwd: REPO, encoding: "utf8",
  });
  if (r.status !== 0) throw new Error(`rendering the MCP speakers view failed: ${r.stderr}`);
  return r.stdout;
}
