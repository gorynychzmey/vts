"""yt-dlp must find a JavaScript runtime and the challenge solver (vts-fv6c).

Without them YouTube's n/signature challenges stay unsolved, every web client
comes back with SABR-only formats, and a download fails with "Requested format
is not available". The image had neither for months; nothing reported it until
the one client that needs no JavaScript stopped working for a video.

The check asks yt-dlp's own lookup, so it covers the way the worker finds the
binary (the Python scripts directory first, then PATH) rather than a guess.
"""
from __future__ import annotations

import importlib.util

from yt_dlp.utils._jsruntime import DenoJsRuntime


def test_deno_runtime_is_visible_to_ytdlp() -> None:
    info = DenoJsRuntime().info
    assert info is not None, "yt-dlp finds no deno; install yt-dlp[deno]"
    assert info.version_tuple >= (2, 0, 0)


def test_challenge_solver_scripts_are_installed() -> None:
    assert importlib.util.find_spec("yt_dlp_ejs") is not None, "install yt-dlp[default]"
