import logging

import pytest

from vts.services.downloader import (
    _build_youtube_client_candidates,
    _extract_download_progress,
    _is_youtube_url,
    _run_download_with_client_resolution,
    _with_youtube_player_client,
)


def test_is_youtube_url() -> None:
    assert _is_youtube_url("https://youtube.com/watch?v=abc")
    assert _is_youtube_url("https://www.youtube.com/live/abc")
    assert _is_youtube_url("https://youtu.be/abc")
    assert not _is_youtube_url("https://example.com/video")


def test_build_youtube_client_candidates_prefers_saved_client() -> None:
    candidates = _build_youtube_client_candidates(
        preferred_client="ios",
        configured_client=None,
    )
    assert candidates[0] == "ios"
    assert "android_vr" in candidates
    assert len(candidates) == len(set(candidates))


def test_build_youtube_client_candidates_tries_ytdlp_default_first() -> None:
    # yt-dlp's own client set follows YouTube's changes release by release; a
    # single forced client takes that away (vts-fv6c: every forced client got
    # SABR-only formats while the default set still had audio).
    candidates = _build_youtube_client_candidates(preferred_client=None, configured_client=None)
    assert candidates[0] == "default"


def test_build_youtube_client_candidates_saved_default_is_not_repeated() -> None:
    candidates = _build_youtube_client_candidates(preferred_client="default", configured_client=None)
    assert candidates.count("default") == 1
    assert candidates[0] == "default"


def test_build_youtube_client_candidates_configured_override() -> None:
    candidates = _build_youtube_client_candidates(
        preferred_client="ios",
        configured_client="web",
    )
    assert candidates == ["web"]


def test_with_youtube_player_client_preserves_other_extractor_args() -> None:
    options = {
        "extractor_args": {
            "youtube": {
                "po_token": ["web+token"],
            }
        }
    }
    updated = _with_youtube_player_client(options, "android_vr")
    assert updated["extractor_args"]["youtube"]["po_token"] == ["web+token"]
    assert updated["extractor_args"]["youtube"]["player_client"] == ["android_vr"]


def test_run_download_with_client_resolution_skips_fallback_for_live_not_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def _fake_run_download(**kwargs: object) -> None:
        options = kwargs.get("ydl_opts")
        extractor_args = options.get("extractor_args", {}) if isinstance(options, dict) else {}
        youtube_args = extractor_args.get("youtube", {}) if isinstance(extractor_args, dict) else {}
        player_client = youtube_args.get("player_client", [""])[0]
        calls.append(str(player_client))
        raise RuntimeError("ERROR: [youtube] abc: This live event will begin in a few moments.")

    monkeypatch.setattr("vts.services.downloader._run_download", _fake_run_download)

    with pytest.raises(RuntimeError, match="live event will begin"):
        _run_download_with_client_resolution(
            url="https://youtube.com/watch?v=abc",
            outtmpl="/tmp/out.%(ext)s",
            ydl_opts={},
            phase="video",
            progress_cb=lambda phase, payload: None,
            logger=logging.getLogger("test_downloader_live_not_started"),
            preferred_youtube_client="ios",
            configured_youtube_client=None,
        )

    assert calls == ["ios"]


def test_extract_download_progress_uses_percent_fallback() -> None:
    progress, downloaded, total = _extract_download_progress(
        {
            "downloaded_bytes": 0,
            "total_bytes": None,
            "total_bytes_estimate": None,
            "_percent_str": " 10.6% ",
        }
    )
    assert progress == pytest.approx(0.106)
    assert downloaded == 0
    assert total == 0


# --- a killed yt-dlp leaves partial files beside the finished one (vts-6ybt) ---


def test_find_single_ignores_ytdlp_partial_files(tmp_path):
    from vts.services.downloader import _find_single

    (tmp_path / "video.source.mp4").write_bytes(b"finished")
    (tmp_path / "video.source.webm.part").write_bytes(b"cut short")
    (tmp_path / "video.source.webm.ytdl").write_bytes(b"{}")
    (tmp_path / "video.source.webm.part-Frag3").write_bytes(b"fragment")
    (tmp_path / "video.source.webm.part-Frag3.part").write_bytes(b"fragment")

    assert _find_single(tmp_path, "video.source.*") == tmp_path / "video.source.mp4"


def test_find_single_with_only_partial_files_finds_nothing(tmp_path):
    from vts.services.downloader import _find_single

    (tmp_path / "video.source.webm.part").write_bytes(b"cut short")
    (tmp_path / "video.source.webm.ytdl").write_bytes(b"{}")

    with pytest.raises(RuntimeError, match=r"Expected file matching video\.source\.\*"):
        _find_single(tmp_path, "video.source.*")


# ---- A fragment that cannot be fetched fails the attempt (vts-6ybt) ----


def test_base_options_do_not_skip_unavailable_fragments() -> None:
    from vts.services.downloader import _build_ytdlp_base_opts

    opts = _build_ytdlp_base_opts(
        ytdlp_cookies_file=None,
        ytdlp_cookies_from_browser=[],
        ytdlp_youtube_po_token=None,
        ytdlp_verbose=False,
    )
    assert opts["skip_unavailable_fragments"] is False


def test_runner_passes_skip_unavailable_fragments_false_to_ytdlp(monkeypatch: pytest.MonkeyPatch) -> None:
    import yt_dlp

    from vts.services import ytdlp_runner

    seen: list[dict] = []

    class FakeYDL:
        def __init__(self, options: dict) -> None:
            seen.append(options)

        def __enter__(self) -> "FakeYDL":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def download(self, urls: list[str]) -> None:
            return None

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    # Even a request that asks for the opposite is overridden: holes in the
    # media must never be the child's decision.
    code = ytdlp_runner.run({
        "url": "https://example.com/v", "phase": "audio", "outtmpl": "x.%(ext)s",
        "ydl_opts": {"skip_unavailable_fragments": True},
    })
    assert code == 0
    assert seen[0]["skip_unavailable_fragments"] is False


def test_a_fragment_failure_goes_to_the_next_client_then_fails_readably(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[str] = []

    def _fake_run_download(**kwargs: object) -> None:
        youtube = kwargs["ydl_opts"].get("extractor_args", {}).get("youtube", {})
        clients.append(youtube["player_client"][0])
        raise RuntimeError("ERROR: fragment 10 not found, unable to continue")

    monkeypatch.setattr("vts.services.downloader._run_download", _fake_run_download)
    candidates = _build_youtube_client_candidates(preferred_client=None, configured_client=None)
    with pytest.raises(RuntimeError, match="fragment 10 not found"):
        _run_download_with_client_resolution(
            url="https://youtube.com/watch?v=abc",
            outtmpl="/nonexistent/audio.source.%(ext)s",
            ydl_opts={"skip_unavailable_fragments": False},
            phase="audio",
            progress_cb=lambda *_: None,
            logger=logging.getLogger("test"),
            preferred_youtube_client=None,
            configured_youtube_client=None,
        )
    assert clients == candidates


def test_leftovers_of_an_earlier_attempt_are_cleared_before_each_attempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    leftovers = ["audio.source.webm.part", "audio.source.webm.ytdl", "audio.source.webm.part-Frag3"]
    kept = ["video.source.mp4.part", "audio.source.m4a"]
    for name in leftovers + kept:
        (tmp_path / name).write_bytes(b"x")
    seen: list[list[str]] = []

    def _fake_run_download(**kwargs: object) -> None:
        seen.append(sorted(p.name for p in tmp_path.iterdir()))
        # The attempt leaves its own partial behind, as a failed yt-dlp does.
        (tmp_path / "audio.source.webm.part").write_bytes(b"y")
        raise RuntimeError("ERROR: fragment 2 not found, unable to continue")

    monkeypatch.setattr("vts.services.downloader._run_download", _fake_run_download)
    with pytest.raises(RuntimeError):
        _run_download_with_client_resolution(
            url="https://youtube.com/watch?v=abc",
            outtmpl=str(tmp_path / "audio.source.%(ext)s"),
            ydl_opts={},
            phase="audio",
            progress_cb=lambda *_: None,
            logger=logging.getLogger("test"),
            preferred_youtube_client=None,
            configured_youtube_client=None,
        )
    assert len(seen) > 1
    for names in seen:
        # Nothing of audio.source's partials at the start of any attempt; the
        # video stream's partial and a finished audio file are not touched.
        assert names == ["audio.source.m4a", "video.source.mp4.part"]
