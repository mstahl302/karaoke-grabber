"""Drive the main window headlessly: a real tk.Tk(), the real engine
modules, and only the subprocess layer (proc.run) faked. No network."""

import json
import sys
import time
import wave
from pathlib import Path

import pytest

import main
from karaokegrab import cache, settings, tools
from conftest import result

URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"


def _pump(app, until, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if until():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out in state {app.state!r}")


@pytest.fixture
def all_tools(monkeypatch):
    found = tools.Toolset(paths={n: f"/opt/homebrew/bin/{n}" for n in tools.TOOLS},
                          brew="/opt/homebrew/bin/brew")
    monkeypatch.setattr(tools, "locate", lambda: found)
    return found


class Tools:
    """Fake yt-dlp and ffmpeg behind proc.run. Set ``hold_download``,
    ``hold_save`` or ``hold_preview`` to make that step wait until cancelled.
    Preview renders write a real (silent, 8 kHz) WAV of the requested length."""

    def __init__(self, fake_run, video_json):
        self.video_json = video_json
        self.hold_download = False
        self.hold_save = False
        self.hold_preview = False
        self.hold_transpose = False
        self.fail_transpose = False
        self.rubberband_argvs: list[list[str]] = []
        self.cancelled_previews = 0
        self.save_argv: list[str] | None = None
        self.preview_argvs: list[list[str]] = []
        fake_run.on(lambda a: "-J" in a, self.info)
        fake_run.on(lambda a: "--write-thumbnail" in a, self.thumb)
        fake_run.on(lambda a: "--progress-template" in a, self.download)
        fake_run.on(lambda a: a[0].endswith("ffmpeg"), self.ffmpeg)
        fake_run.on(lambda a: a[0].endswith("rubberband"), self.rubberband)

    def info(self, argv, on_line, cancel):
        return result(argv, stdout=json.dumps(self.video_json))

    def thumb(self, argv, on_line, cancel):
        return result(argv, returncode=1)            # no thumbnail: the card keeps its placeholder

    def download(self, argv, on_line, cancel):
        out = Path(argv[argv.index("-o") + 1]).parent
        on_line("PROG|100|200|NA|1")
        if self.hold_download:
            (out / "audio.webm.part").write_bytes(b"half")
            cancel.wait(5)
            return result(argv, returncode=-15, cancelled=True)
        (out / "audio.webm").write_bytes(b"opus")
        return result(argv)

    def rubberband(self, argv, on_line, cancel):
        self.rubberband_argvs.append(argv)
        Path(argv[-1]).write_bytes(b"fLaC")          # the .part.flac file
        on_line("40%")
        if self.hold_transpose:
            cancel.wait(5)
            return result(argv, returncode=-15, cancelled=True)
        if self.fail_transpose:
            return result(argv, returncode=1, stdout="rubberband: out of memory")
        on_line("100%")
        return result(argv)

    def ffmpeg(self, argv, on_line, cancel):
        if "-sample_fmt" in argv:                      # rubberband's output → 16-bit FLAC
            Path(argv[-1]).write_bytes(b"fLaC16")
            return result(argv)
        if Path(argv[-1]).name.startswith("transpose-"):   # decoding for rubberband
            Path(argv[-1]).write_bytes(b"RIFF")
            on_line("out_time_us=9500000")
            return result(argv)
        if argv[-2] == "wav":
            hold = self.hold_preview                  # read before the test can see this call
            self.preview_argvs.append(argv)
            seconds = float(argv[argv.index("-t") + 1])
            with wave.open(argv[-1], "wb") as w:      # the .part file
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(8000)
                w.writeframes(b"\0\0" * int(seconds * 8000))
            on_line("out_time_us=1000000")
            if hold:
                cancel.wait(5)
                self.cancelled_previews += 1
                return result(argv, returncode=-15, cancelled=True)
            return result(argv)
        self.save_argv = argv
        Path(argv[-1]).write_bytes(b"mp3")           # the .part file
        on_line("out_time_us=9500000")
        if self.hold_save:
            cancel.wait(5)
            return result(argv, returncode=-15, cancelled=True)
        return result(argv)


@pytest.fixture
def fake_tools(all_tools, fake_run, video_json):
    return Tools(fake_run, video_json)


@pytest.fixture
def app():
    a = main.App()
    yield a
    a._on_close()


@pytest.fixture
def save_to(monkeypatch, tmp_path):
    """Answer the Save dialog with a path in tmp_path; records its arguments."""
    seen: dict = {}

    def dialog(**kw):
        seen.update(kw)
        return str(tmp_path / "out" / kw["initialfile"])

    (tmp_path / "out").mkdir()
    monkeypatch.setattr(main.filedialog, "asksaveasfilename", dialog)
    return seen


def _fetch(app, url=URL):
    app.url_var.set(url)
    app.fetch()
    _pump(app, lambda: app.state in (main.READY, main.ERROR))


def _pick(app, key):
    """Choose *key* (in words, or KEY_NONE) the way the dropdown does: by its short name."""
    app.key_var.set(main.keys.short_name(key) if key != main.KEY_NONE else key)
    app._key_changed()


def test_starts_idle_with_save_disabled(fake_tools, app):
    app.update()
    assert app.state == main.IDLE
    assert not app.progress.winfo_ismapped()
    assert app.save_blocker() == "fetch a video first"
    assert str(app.key_box.cget("state")) == "disabled"


def test_save_is_ready_without_a_key(fake_tools, app):
    _fetch(app)
    assert app.state == main.READY
    assert app.title_var.get() == "Me at the zoo"
    assert app.meta_var.get() == "jawed · 19.0 s"
    assert str(app.key_box.cget("state")) == "readonly"
    assert app.key_var.get() == main.KEY_NONE
    assert app.save_blocker() == ""
    assert app.save_btn.cget("text") == "Save MP3…"
    assert app.key_box.cget("values")[0] == main.KEY_NONE   # "none" clears a picked key


def test_no_key_leaves_it_out_of_the_filename(fake_tools, app, save_to, tmp_path):
    _fetch(app)
    for key, name in ((None, "Me at the zoo - AUDIO.mp3"),
                      ("B-flat", "Me at the zoo - AUDIO - B-flat.mp3"),
                      (main.KEY_NONE, "Me at the zoo - AUDIO.mp3")):
        if key:
            _pick(app, key)
        app.save()
        _pump(app, lambda: app.state == main.SAVED)
        assert save_to["initialfile"] == name
        assert (tmp_path / "out" / name).exists()


def test_save_writes_the_named_full_length_mp3(fake_tools, app, save_to, tmp_path):
    _fetch(app)
    _pick(app, "B-flat")
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    saved = tmp_path / "out" / "Me at the zoo - AUDIO - B-flat.mp3"
    assert save_to["initialfile"] == saved.name
    assert saved.read_bytes() == b"mp3"
    assert not Path(str(saved) + ".part").exists()
    argv = fake_tools.save_argv
    assert argv[argv.index("-ss") + 1] == "0" and argv[argv.index("-t") + 1] == "19"
    assert "-af" not in argv                      # untouched sliders: whole track, no fades
    assert settings.load()["last_save_folder"] == str(tmp_path / "out")
    assert "Saved" in app.status_var.get()
    app.update()
    assert not app.progress.winfo_ismapped()      # the bar is only shown while busy
    # A standalone dialog, not a sheet on the main window, and no Format popup
    assert save_to["parent"] is not app and "filetypes" not in save_to
    # Saving again opens the dialog in the last-used folder
    app.save()
    assert save_to["initialdir"] == str(tmp_path / "out")


def test_edited_title_feeds_the_filename(fake_tools, app, save_to):
    _fetch(app)
    app.edit_title()
    sheet = app.title_sheet
    assert sheet is not None and sheet.value.get() == "Me at the zoo"
    sheet.value.set("  Zoo   Song ")
    sheet.save()
    assert app.title_sheet is None
    assert app.title_var.get() == "Zoo Song"
    _pick(app, "C")
    app.save()
    assert save_to["initialfile"] == "Zoo Song - AUDIO - C.mp3"


def _press(sheet, key):
    """Type *key* into the sheet's text field. Key events go to the focus
    window, and headless X11 (CI) has no window manager to hand it out."""
    sheet.entry.focus_force()
    sheet.update()
    sheet.entry.event_generate(key)
    sheet.update()


def test_title_sheet_keys(fake_tools, app):
    _fetch(app)
    app.edit_title()
    app.update()                                       # the sheet is on screen before a key press
    app.title_sheet.value.set("Changed")
    _press(app.title_sheet, "<Escape>")
    assert app.title_sheet is None
    assert app.title_var.get() == "Me at the zoo"          # Esc cancels
    app.edit_title()
    app.update()
    app.title_sheet.value.set("Changed")
    _press(app.title_sheet, "<Return>")
    assert app.title_sheet is None
    assert app.title_var.get() == "Changed"                # Return saves


def test_title_and_key_reset_for_a_new_url(fake_tools, app):
    _fetch(app)
    app.set_title("My edit")
    _pick(app, "D")
    fake_tools.video_json = {**fake_tools.video_json, "id": "other12345", "title": "Another"}
    _fetch(app, "https://youtu.be/other12345")
    assert app.title_var.get() == "Another"
    assert app.key_var.get() == main.KEY_NONE


def test_second_fetch_of_the_same_video_uses_the_cache(fake_tools, fake_run, app):
    _fetch(app)
    fake_run.calls.clear()
    _fetch(app)
    assert app.state == main.READY
    assert not any("--progress-template" in c for c in fake_run.calls)


def test_cancel_during_download_leaves_no_partial_file(fake_tools, app):
    fake_tools.hold_download = True
    app.url_var.set(URL)
    app.fetch()
    _pump(app, lambda: app.state == main.DOWNLOADING and app.progress.cget("value") > 0)
    assert app.cancel_btn.winfo_ismapped()
    app.cancel()
    _pump(app, lambda: app.state == main.CANCELLED)
    assert list(cache.video_dir("jNQXAC9IVRw").glob("audio.*")) == []
    assert app.info is None and app.title_var.get() == ""
    assert app.save_blocker() == "fetch a video first"


def test_cancel_during_save_leaves_no_part_file(fake_tools, app, save_to, tmp_path):
    _fetch(app)
    _pick(app, "E")
    fake_tools.hold_save = True
    app.save()
    _pump(app, lambda: app.state == main.SAVING and app.progress.cget("value") > 0)
    assert str(app.key_box.cget("state")) == "disabled"
    assert app.progress.winfo_ismapped()
    app.cancel()
    _pump(app, lambda: app.state == main.READY)
    assert list((tmp_path / "out").iterdir()) == []
    assert "cancelled" in app.status_var.get()
    assert app.save_blocker() == ""                 # the download is still there: save again


def test_fetch_error_shows_friendly_message_and_details(all_tools, fake_run, app):
    fake_run.on(lambda a: True, lambda a, ol, c: result(
        a, returncode=1, stderr="ERROR: [youtube] xxxxxxxxxxx: This video is unavailable"))
    _fetch(app, "https://www.youtube.com/watch?v=xxxxxxxxxxx")
    assert app.state == main.ERROR
    app.update()
    # fetch problems show right under the link box, not in the status line
    assert app.fetch_error.winfo_ismapped()
    assert "unavailable" in app.fetch_error_var.get()
    assert app.fetch_details_link.winfo_ismapped()
    app.toggle_details()
    app.update()
    assert app.fetch_details_box.winfo_ismapped()
    assert "This video is unavailable" in app.fetch_details_box.get("1.0", "end")
    app.toggle_details()
    app.update()
    assert not app.fetch_details_box.winfo_ismapped()
    app.url_entry.focus_force()                            # key events go to the focus window
    app.update()
    app.url_entry.event_generate("<Key>", keysym="a")      # editing the link clears it
    app.update()
    assert not app.fetch_error.winfo_ismapped()
    assert "This video is unavailable" in settings.LOG_PATH.read_text()


def test_download_failure_suggests_updating_ytdlp(fake_tools, fake_run, app):
    fake_run.handlers.insert(0, (lambda a: "--progress-template" in a,
                                 lambda a, ol, c: result(a, returncode=1, stderr="ERROR: 403")))
    _fetch(app)
    assert app.state == main.ERROR
    assert "brew upgrade yt-dlp" in app.fetch_error_var.get()
    assert app.save_blocker() == "fetch a video first"


def test_missing_tools_are_reported_on_launch(monkeypatch, fake_run):
    monkeypatch.setattr(tools, "locate", lambda: tools.Toolset(
        paths={"yt-dlp": None, "ffmpeg": "/x", "ffprobe": "/x", "deno": "/x"},
        brew="/x/brew", missing=["yt-dlp"]))
    a = main.App()
    try:
        assert a.state == main.ERROR
        assert "brew install yt-dlp" in a.fetch_error_var.get()
        a.url_var.set(URL)
        a.fetch()
        assert fake_run.calls == []
    finally:
        a._on_close()


def test_closing_mid_download_cancels_the_worker(fake_tools, app):
    fake_tools.hold_download = True
    app.url_var.set(URL)
    app.fetch()
    _pump(app, lambda: app.state == main.DOWNLOADING)
    cancel = app._cancel
    app._on_close()
    assert cancel.is_set


def test_cancelling_the_save_dialog_replaces_the_saved_message(fake_tools, app, save_to, monkeypatch):
    _fetch(app)
    _pick(app, "C")
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    assert app.status_var.get().startswith("Saved")
    monkeypatch.setattr(main.filedialog, "asksaveasfilename", lambda **kw: "")
    app.save()
    assert app.status_var.get() == "Not saved."
    assert app.state == main.SAVED                 # nothing else changes; Save still available
    assert app.save_blocker() == ""


def test_cancel_after_an_earlier_save_says_cancelled(fake_tools, app, save_to):
    _fetch(app)
    _pick(app, "C")
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    fake_tools.hold_save = True
    app.save()
    _pump(app, lambda: app.state == main.SAVING)
    app.cancel()
    _pump(app, lambda: app.state == main.READY)
    assert app.status_var.get() == "Save cancelled. Nothing was written."
    assert "cancelled while saving" in settings.LOG_PATH.read_text()



# --- M3/M4: trim, fade, cursor, the background preview ----------------------

from karaokegrab.player import Player       # noqa: E402
from karaokegrab.trim import TrimSpec        # noqa: E402
from test_player import Clock, FakeProc      # noqa: E402


@pytest.fixture
def player(app):
    """A Player with fake afplay processes and a hand-moved clock."""
    procs, clock = [], Clock()

    def popen(argv, **kw):
        p = FakeProc()
        p.argv = argv
        procs.append(p)
        return p

    app.player = Player(popen=popen, clock=clock)
    app.player.procs, app.player.clock = procs, clock
    return app.player


def _preview_ready(app):
    _pump(app, lambda: app.preview_clip is not None and not app.preparing)


def _ready(app):
    """Fetched, downloaded, and the background preview is ready to play."""
    _fetch(app)
    assert app.state == main.READY
    _preview_ready(app)


def _wav_seconds(path):
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / w.getframerate()


def test_sliders_start_at_the_whole_track_with_no_fades(fake_tools, app):
    assert not app.trim_slider.enabled and not app.play_btn._enabled
    _ready(app)
    assert app.spec == TrimSpec(0, 19, 0, 0)
    assert app.trim_slider.enabled and app.fade_slider.enabled
    assert (app.trim_slider.lo, app.trim_slider.hi) == (0, 19)
    assert (app.fade_slider.a, app.fade_slider.b) == (0, 19)
    assert app.start_var.get() == "0.0 s" and app.end_var.get() == "19.0 s"
    assert app.length_var.get() == "Trimmed length 19.0 s"
    assert app.fade_in_var.get() == app.fade_out_var.get() == "0.0 s"
    assert app.play_btn._enabled and app.play_btn.symbol == "play"


def test_preview_is_made_in_the_background_after_the_download(fake_tools, app):
    _fetch(app)
    assert app.preparing and not app.play_btn._enabled          # play waits for it
    assert not app.preview_btns["from_start"]._enabled
    _preview_ready(app)
    argv = fake_tools.preview_argvs[-1]
    assert argv[argv.index("-ss") + 1] == "0" and argv[argv.index("-t") + 1] == "19"
    assert _wav_seconds(app.preview_clip) == 19
    assert app.status_var.get().startswith("Ready.")            # the status comes back
    app.update()
    assert not app.progress.winfo_ismapped()


def test_changing_a_slider_remakes_the_preview_once_it_settles(fake_tools, app):
    _ready(app)
    renders = len(fake_tools.preview_argvs)
    for end in (18, 17, 16):                                     # a drag: three quick moves
        app._trim_changed(2, end, False)
        assert app.preview_clip is None and app.preparing and not app.play_btn._enabled
    _preview_ready(app)
    assert len(fake_tools.preview_argvs) == renders + 1          # one render, after it settled
    argv = fake_tools.preview_argvs[-1]
    assert argv[argv.index("-ss") + 1] == "2" and argv[argv.index("-t") + 1] == "14"


def test_a_slider_change_kills_a_render_in_progress(fake_tools, app):
    _ready(app)
    fake_tools.hold_preview = True
    renders = len(fake_tools.preview_argvs)
    app._fade_changed(1, 19, True)
    _pump(app, lambda: len(fake_tools.preview_argvs) > renders)   # ffmpeg is running
    running = app._preview_cancel
    fake_tools.hold_preview = False
    app._fade_changed(2, 19, True)
    assert running.is_set
    _preview_ready(app)
    _pump(app, lambda: fake_tools.cancelled_previews == 1)
    argv = fake_tools.preview_argvs[-1]
    assert argv[argv.index("-af") + 1].startswith("afade=t=in:st=0:d=2")


def test_fade_slider_rescales_with_the_trim_and_fades_stay_clamped(fake_tools, app):
    _ready(app)
    app._fade_changed(5, 14, True)              # fade in 5 s, fade out 5 s
    assert (app.spec.fade_in, app.spec.fade_out) == (5, 5)
    app._trim_changed(2, 8, True)               # only 6 s left
    assert (app.spec.start, app.spec.end) == (2, 8)
    assert (app.fade_slider.lo, app.fade_slider.hi) == (0, 6)
    assert (app.spec.fade_in, app.spec.fade_out) == (5, 1)
    assert (app.fade_slider.a, app.fade_slider.b) == (5, 5)


def test_save_uses_the_trim_and_fades(fake_tools, app, save_to):
    _ready(app)
    _pick(app, "G")
    app._trim_changed(2.5, 16, True)
    app._fade_changed(1, 11.5, True)            # in 1 s; out 13.5 − 11.5 = 2 s
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    argv = fake_tools.save_argv
    assert argv[argv.index("-ss") + 1] == "2.5" and argv[argv.index("-t") + 1] == "13.5"
    assert argv[argv.index("-af") + 1] == "afade=t=in:st=0:d=1,afade=t=out:st=11.5:d=2"


def test_cursor_is_shared_by_both_sliders(fake_tools, app):
    _ready(app)
    app._trim_changed(4, 16, True)
    app._seek_fade(3)                           # 3 s into the trim
    assert app.cursor == 7
    assert app.trim_slider.cursor == 7 and app.fade_slider.cursor == 3
    assert app.cursor_note.get() == "cursor 7.0 s (3.0 s into trim)"
    app._seek_trim(1)                           # before the trim: clamped to its start
    assert app.cursor == 4


def test_play_from_start_uses_the_preview_itself(fake_tools, app, player):
    _ready(app)
    app.preview_from_start()
    assert player.procs[-1].argv[1] == str(app.preview_clip)
    assert app.player.playing and app.play_btn.symbol == "pause"


def test_play_from_the_cursor_cuts_the_preview_there(fake_tools, app, player):
    _ready(app)
    app._seek_trim(5)
    renders = len(fake_tools.preview_argvs)
    app.toggle_play()
    clip = Path(player.procs[-1].argv[1])
    assert clip != app.preview_clip and _wav_seconds(clip) == 14
    assert app.player.offset == 5
    assert len(fake_tools.preview_argvs) == renders               # no new render: instant


def test_pause_keeps_the_preview_and_the_cursor(fake_tools, app, player):
    _ready(app)
    app._seek_trim(5)
    app.toggle_play()
    player.clock.now += 2.5
    _pump(app, lambda: app.cursor == 7.5)
    app.toggle_play()                                              # pause
    assert player.procs[-1].terminated and app.cursor == 7.5
    assert app.play_btn.symbol == "play" and app.preview_clip.exists()
    renders = len(fake_tools.preview_argvs)
    app.toggle_play()                                              # and play again, at once
    assert app.player.playing and app.player.offset == 7.5
    assert len(fake_tools.preview_argvs) == renders


def test_from_end_plays_the_last_ten_seconds(fake_tools, app, player):
    _ready(app)
    app._trim_changed(0, 18, True)
    _preview_ready(app)
    app.preview_from_end()
    assert app.cursor == 8 and _wav_seconds(player.procs[-1].argv[1]) == 10


def test_cursor_rests_at_the_end_when_the_clip_finishes(fake_tools, app, player):
    _ready(app)
    app._trim_changed(2, 12, True)
    _preview_ready(app)
    app.preview_from_end()
    player.procs[-1].returncode = 0            # afplay reached the end
    _pump(app, lambda: not app.player.finished and app.cursor == 12)
    assert app.play_btn.symbol == "play"
    app.toggle_play()                           # at the end it starts over from the trim start
    assert app.player.offset == 2


def test_changing_the_trim_or_fades_stops_playback(fake_tools, app, player):
    _ready(app)
    app.preview_from_start()
    app._trim_changed(1, 19, False)
    assert player.procs[-1].terminated and not app.player.playing
    _preview_ready(app)
    app.preview_from_start()
    app._fade_changed(2, 18, False)
    assert player.procs[-1].terminated


def test_clicking_the_track_while_playing_continues_from_there(fake_tools, app, player):
    _ready(app)
    app.preview_from_start()
    app._seek_trim(12)
    assert player.procs[0].terminated and app.player.playing
    assert app.player.offset == 12


def test_saving_pauses_playback_and_locks_the_sliders(fake_tools, app, player, save_to):
    _ready(app)
    _pick(app, "A")
    app.preview_from_start()
    fake_tools.hold_save = True
    app.save()
    assert player.procs[-1].terminated
    assert not app.trim_slider.enabled and not app.play_btn._enabled
    app.cancel()
    _pump(app, lambda: app.state == main.READY)
    assert app.trim_slider.enabled and app.play_btn._enabled     # the preview survived


def test_new_url_resets_trim_fades_cursor_and_preview(fake_tools, app):
    _ready(app)
    app._trim_changed(3, 9, True)
    app._fade_changed(1, 5, True)
    app._seek_trim(6)
    fake_tools.video_json = {**fake_tools.video_json, "id": "other12345", "duration": 30}
    _fetch(app, "https://youtu.be/other12345")
    assert app.spec == TrimSpec(0, 30, 0, 0)
    assert app.cursor == 0
    _preview_ready(app)
    assert _wav_seconds(app.preview_clip) == 30


# --- M4: progress steps, shortcuts, prerequisites, robustness -------------------

def test_fetch_walks_through_the_progress_steps(fake_tools, app):
    seen = []
    real_step = app._step
    app._step = lambda f, m: (seen.append((m, round(f, 2))), real_step(f, m))
    _fetch(app)
    _preview_ready(app)
    messages = [m for m, _ in seen]
    fetch_part = messages[:messages.index("Finishing…") + 1]
    assert fetch_part[:3] == ["Looking up the video…", "Getting the thumbnail…",
                              "Downloading the audio…"]
    assert "Downloading the audio… 50%" in fetch_part
    values = [v for _, v in seen][:len(fetch_part)]
    assert values == sorted(values)                       # the bar only moves forward
    assert values[0] == main.STEP_LOOKUP and values[-1] == main.STEP_FINISH
    assert messages[len(fetch_part)] == "Preparing preview…"   # then the background preview


def test_cancel_is_a_button_beside_the_bar_while_fetching(fake_tools, app):
    fake_tools.hold_download = True
    app.url_var.set(URL)
    app.fetch()
    app.update()
    assert app.progress.winfo_ismapped() and app.cancel_btn.winfo_ismapped()
    app.cancel()
    _pump(app, lambda: app.state == main.CANCELLED)
    app.update()
    assert not app.cancel_btn.winfo_ismapped()


@pytest.mark.parametrize("text, message", [
    ("https://www.youtube.com/playlist?list=PL1", main.fetch.PLAYLIST),
    ("https://vimeo.com/1", main.fetch.NOT_YOUTUBE),
    ("look: https://www.youtube.com/watch?v=jNQXAC9IVRw", main.fetch.NOT_A_LINK),
    ("https://www.youtube.com/@SingKingKaraoke", main.fetch.NOT_A_VIDEO),
])
def test_bad_links_are_rejected_instantly_under_the_link_box(fake_tools, fake_run, app, text, message):
    app.url_var.set(text)
    app.fetch()
    app.update()
    assert app.state == main.ERROR
    assert app.fetch_error_var.get() == message and app.fetch_error.winfo_ismapped()
    assert fake_run.calls == []


def test_clicking_a_slider_takes_focus_out_of_the_link_box(fake_tools, app, player):
    _ready(app)
    app.url_entry.focus_force()
    app.update()
    app.trim_slider.event_generate("<Button-1>", x=5, y=5)
    app.update()
    assert app.focus_get() is not app.url_entry


def test_space_plays_and_pauses_but_not_while_typing(fake_tools, app, player):
    _ready(app)
    app.focus_force()
    app.update()
    app.event_generate("<space>")
    app.update()
    assert app.player.playing
    app.event_generate("<space>")
    app.update()
    assert not app.player.playing
    app.url_entry.focus_force()
    app.update()
    app.url_entry.event_generate("<space>")
    app.update()
    assert not app.player.playing


def test_command_s_saves(fake_tools, app, save_to):
    _ready(app)
    mod = "Command" if sys.platform == "darwin" else "Control"
    app.focus_force()
    app.update()
    app.event_generate(f"<{mod}-s>")
    _pump(app, lambda: app.state == main.SAVED)


def test_reveal_in_finder_after_saving(fake_tools, app, save_to, monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr(main.subprocess, "Popen", lambda argv, **kw: opened.append(argv))
    _ready(app)
    assert not app.reveal_link.winfo_ismapped()
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    app.update()
    assert app.reveal_link.winfo_ismapped()
    app.reveal()
    assert opened == [["open", "-R", str(tmp_path / "out" / "Me at the zoo - AUDIO.mp3")]]


def test_missing_tools_open_the_install_dialog(monkeypatch, fake_run):
    missing = tools.Toolset(paths={"yt-dlp": "/x", "ffmpeg": None, "ffprobe": None, "deno": "/x"},
                            brew="/x/brew", missing=["ffmpeg", "ffprobe"])
    monkeypatch.setattr(tools, "locate", lambda: missing)
    a = main.App()
    try:
        _pump(a, lambda: a.prereq_dialog is not None)
        d = a.prereq_dialog
        assert d.command == "brew install ffmpeg"
        d.copy()
        assert a.clipboard_get() == "brew install ffmpeg"
        d.check()                                          # still missing: stays open
        assert a.prereq_dialog is d
        found = tools.Toolset(paths={n: "/x" for n in tools.TOOLS}, brew="/x/brew")
        monkeypatch.setattr(tools, "locate", lambda: found)
        d.check()
        assert a.prereq_dialog is None and a.state == main.IDLE
    finally:
        a._on_close()


def test_missing_homebrew_points_to_brew_sh(monkeypatch, fake_run):
    monkeypatch.setattr(tools, "locate", lambda: tools.Toolset(
        paths={n: None for n in tools.TOOLS}, brew=None, missing=list(tools.TOOLS)))
    a = main.App()
    try:
        _pump(a, lambda: a.prereq_dialog is not None)
        texts = " ".join(str(w.cget("text")) for w in a.prereq_dialog.frm.winfo_children()
                         if "text" in w.keys())
        assert "Homebrew isn't installed" in texts and "Open brew.sh" in texts
    finally:
        a._on_close()


def test_cache_is_pruned_on_launch(fake_tools):
    import os
    for i in range(12):
        d = cache.video_dir(f"v{i:02d}")
        d.mkdir(parents=True)
        (d / "audio.webm").write_bytes(b"x")
        os.utime(d, (1000 + i, 1000 + i))
    a = main.App()
    try:
        assert len(list(cache.CACHE_DIR.iterdir())) == cache.KEEP
    finally:
        a._on_close()


def test_audio_removed_from_the_cache_is_downloaded_again(fake_tools, fake_run, app, save_to):
    _ready(app)
    app.audio.unlink()
    fake_run.calls.clear()
    app.save()                                             # notices, downloads again, then saves
    _pump(app, lambda: app.state == main.SAVED)
    assert any("--progress-template" in c for c in fake_run.calls)
    assert app.audio.exists()


def test_quitting_mid_save_leaves_no_part_file(fake_tools, app, save_to, tmp_path):
    _ready(app)
    fake_tools.hold_save = True
    app.save()
    _pump(app, lambda: app.state == main.SAVING and app.progress.cget("value") > 0)
    assert list((tmp_path / "out").glob("*.part"))
    app._on_close()
    assert list((tmp_path / "out").iterdir()) == []


def test_unwritable_folder_says_so(fake_tools, app, monkeypatch, tmp_path):
    _ready(app)
    monkeypatch.setattr(main.filedialog, "asksaveasfilename",
                        lambda **kw: str(tmp_path / "nowhere" / "x.mp3"))
    app.save()
    assert app.state == main.ERROR
    assert app.status_var.get() == main.render.NOT_WRITABLE


def test_preview_error_shows_details(fake_tools, fake_run, app):
    fake_run.handlers.insert(0, (lambda a: a[-2] == "wav",
                                 lambda a, ol, c: result(a, returncode=1, stderr="ffmpeg exploded")))
    _fetch(app)
    _pump(app, lambda: app.state == main.ERROR)
    app.update()
    assert app.details_link.winfo_ismapped()
    assert "ffmpeg exploded" in app.details
    assert app.save_blocker() == ""                        # the track is still usable


# --- transpose (F17) ----------------------------------------------------------

@pytest.fixture
def quick_transpose(monkeypatch):
    monkeypatch.setattr(main, "TRANSPOSE_DEBOUNCE_MS", 60)


def _transposed(app):
    _pump(app, lambda: app.state == main.READY and app.preview_clip is not None
          and not app.preparing)


def _preview_source(fake_tools):
    argv = fake_tools.preview_argvs[-1]
    return Path(argv[argv.index("-i") + 1]).name


def test_transpose_control_waits_for_the_download(fake_tools, app):
    app.update()
    assert not app.shift_up._enabled and not app.shift_down._enabled
    app.transpose_by(1)
    assert app.shift_wanted == 0
    _ready(app)
    assert app.shift_up._enabled and app.shift_down._enabled
    assert app.shift_var.get() == "0" and app.heard_var.get() == ""


def test_rapid_clicks_transpose_once_and_remake_the_preview(fake_tools, app, quick_transpose):
    _ready(app)
    _pick(app, "B-flat")
    app.transpose_by(1)
    app.transpose_by(1)
    assert app.shift_var.get() == "+2" and app.heard_var.get() == "→ C"
    assert app.state == main.PREPARING
    assert app.save_blocker() == "preparing audio…"
    assert app.cancel_btn.winfo_manager() == "grid"
    _transposed(app)
    assert [a[1:3] for a in fake_tools.rubberband_argvs] == [["-p", "2"]]
    assert app.shift == 2
    assert _preview_source(fake_tools) == "shift2-speed100.flac"
    assert app.status_var.get() == "Transposed +2 → C."
    assert sorted(p.name for p in cache.video_dir("jNQXAC9IVRw").glob("shift*")) == ["shift2-speed100.flac"]


def test_save_uses_the_shifted_audio_and_the_key_you_hear(fake_tools, app, save_to, quick_transpose):
    _ready(app)
    _pick(app, "B-flat")
    app.transpose_by(1)
    app.transpose_by(1)
    _transposed(app)
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    assert save_to["initialfile"] == "Me at the zoo - AUDIO - C.mp3"
    assert Path(fake_tools.save_argv[fake_tools.save_argv.index("-i") + 1]).name == "shift2-speed100.flac"


def test_a_shift_without_a_key_goes_in_the_filename(fake_tools, app, save_to, quick_transpose):
    _ready(app)
    app.transpose_by(-1)
    _transposed(app)
    assert app.shift_var.get() == "−1" and app.heard_var.get() == ""
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    assert save_to["initialfile"] == "Me at the zoo - AUDIO (-1).mp3"


def test_going_back_to_a_made_shift_is_instant(fake_tools, app, quick_transpose):
    _ready(app)
    app.transpose_by(1)
    _transposed(app)
    app.reset_shift()
    assert app.state == main.READY and app.shift == 0
    _preview_ready(app)
    assert app.status_var.get() == "Back in the original key and speed."
    assert _preview_source(fake_tools) == "audio.webm"
    app.transpose_by(1)                       # shift1.flac is still cached
    assert app.state == main.READY and app.shift == 1
    _preview_ready(app)
    assert len(fake_tools.rubberband_argvs) == 1


def test_cancel_restores_the_previous_shift(fake_tools, app, quick_transpose):
    _ready(app)
    app.transpose_by(1)
    _transposed(app)
    fake_tools.hold_transpose = True
    app.transpose_by(1)
    _pump(app, lambda: len(fake_tools.rubberband_argvs) == 2)
    app.cancel()
    assert app.state == main.READY
    assert app.shift == 1 and app.shift_var.get() == "+1"
    _pump(app, lambda: not app._worker.is_alive())
    _preview_ready(app)
    assert app.status_var.get() == "Cancelled. Still +1."
    assert _preview_source(fake_tools) == "shift1-speed100.flac"
    names = sorted(p.name for p in cache.video_dir("jNQXAC9IVRw").iterdir())
    assert "shift2-speed100.flac" not in names and "shift2-speed100.part.flac" not in names


def test_a_click_during_transposing_cancels_it_and_starts_over(fake_tools, app, quick_transpose):
    _ready(app)
    fake_tools.hold_transpose = True
    app.transpose_by(1)
    _pump(app, lambda: len(fake_tools.rubberband_argvs) == 1)
    first = app._worker
    fake_tools.hold_transpose = False
    app.transpose_by(1)
    _pump(app, lambda: not first.is_alive())
    _transposed(app)
    assert app.shift == 2
    assert [a[2] for a in fake_tools.rubberband_argvs] == ["1", "2"]


def test_transpose_failure_shows_details_and_keeps_the_shift(fake_tools, app, quick_transpose):
    _ready(app)
    fake_tools.fail_transpose = True
    app.transpose_by(1)
    _pump(app, lambda: app.state == main.ERROR)
    assert app.shift == 0 and app.shift_var.get() == "0"
    _preview_ready(app)
    assert app.status_var.get() == main.transpose.FAILED       # still shown after the preview
    app.toggle_details()
    assert "out of memory" in app.details_box.get("1.0", "end")


def test_shift_resets_for_a_new_url(fake_tools, app, quick_transpose):
    _ready(app)
    _pick(app, "D")
    app.transpose_by(1)
    _transposed(app)
    _fetch(app)
    assert app.shift == 0 and app.shift_wanted == 0
    assert app.shift_var.get() == "0" and app.heard_var.get() == ""


def test_range_stops_at_nine(fake_tools, app, quick_transpose):
    _ready(app)
    for _ in range(12):
        app.transpose_by(1)
    assert app.shift_wanted == 9
    assert not app.shift_up._enabled and app.shift_down._enabled
    app.cancel()


def test_transpose_keys_but_not_while_typing(fake_tools, app, quick_transpose):
    _ready(app)
    app.focus_force()
    app.update()
    for keysym, wanted in (("equal", 1), ("plus", 2), ("KP_Add", 3), ("minus", 2),
                           ("KP_Subtract", 1), ("0", 0)):
        app.event_generate(f"<Key-{keysym}>")
        app.update()
        assert app.shift_wanted == wanted, keysym
    app.url_entry.focus_force()
    app.update()
    app.url_entry.event_generate("<Key-minus>")
    app.update()
    assert app.shift_wanted == 0


def test_a_shifted_copy_removed_from_the_cache_is_made_again(fake_tools, app, save_to,
                                                             quick_transpose):
    _ready(app)
    app.transpose_by(1)
    _transposed(app)
    cache.processed_audio("jNQXAC9IVRw", 1).unlink()
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    assert len(fake_tools.rubberband_argvs) == 2
    assert save_to["initialfile"] == "Me at the zoo - AUDIO (+1).mp3"
    assert Path(fake_tools.save_argv[fake_tools.save_argv.index("-i") + 1]).name == "shift1-speed100.flac"


def test_dropdown_uses_short_names_but_the_file_name_keeps_words(fake_tools, app, save_to,
                                                                 quick_transpose):
    _ready(app)
    values = list(app.key_box.cget("values"))
    assert values[:4] == [main.KEY_NONE, "C", "D♭", "D"]
    assert "C♯m" in values and "B♭m" in values
    assert int(app.key_box.cget("width")) <= 6
    app.key_var.set("A♭m")                  # not in the list: it's spelled G♯m
    app._key_changed()
    assert app._key() is None                   # not one of the 24
    app.key_var.set("B♭m")
    app._key_changed()
    assert app._key() == "B-flat minor"
    app.transpose_by(1)
    assert app.heard_var.get() == "→ Bm"
    _transposed(app)
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    assert save_to["initialfile"] == "Me at the zoo - AUDIO - B minor.mp3"


def test_changing_the_shift_never_resizes_the_window(fake_tools, app, quick_transpose):
    _ready(app)
    app.update_idletasks()
    width = app.winfo_reqwidth()
    for key in ("C", "F-sharp minor", "C-sharp minor", main.KEY_NONE):
        _pick(app, key)
        for _ in range(3):
            app.transpose_by(1)
            app.update_idletasks()
            assert app.winfo_reqwidth() == width, (key, app.heard_var.get())
    app.cancel()


def test_status_names_the_shift_after_the_preview_is_ready(fake_tools, app, quick_transpose):
    _ready(app)
    app.transpose_by(1)
    _transposed(app)
    app.transpose_by(1)                        # +2 has to be made
    app.reset_shift()                          # back to 0 while the preview of +1 waits
    app.transpose_by(1)                        # +1 is cached: instant
    _preview_ready(app)
    assert app.status_var.get() == "Transposed +1."
    _pick(app, "B-flat")
    assert app.status_var.get() == "Transposed +1 → B."


# --- speed (F18) ----------------------------------------------------------------

def _speed(app, value):
    """Click the speed box's arrows up to *value* (the box already shows it)."""
    app.speed_var.set(str(value))
    app._speed_arrow()


def _preview_t(fake_tools):
    argv = fake_tools.preview_argvs[-1]
    return float(argv[argv.index("-ss") + 1]), float(argv[argv.index("-t") + 1])


def test_speed_box_waits_for_the_download(fake_tools, app):
    app.update()
    assert str(app.speed_box.cget("state")) == "disabled"
    app.speed_by(-5)
    assert app.speed_wanted == 100
    _ready(app)
    assert str(app.speed_box.cget("state")) == "normal"
    assert app.speed_var.get() == "100"


def test_rapid_arrow_clicks_prepare_once_and_remake_the_preview(fake_tools, app, quick_transpose):
    _ready(app)
    _speed(app, 95)
    _speed(app, 90)
    assert app.state == main.PREPARING
    assert app.status_var.get() == "Changing the speed to 90%…"
    _transposed(app)
    assert [a[1:5] for a in fake_tools.rubberband_argvs] == [["-p", "0", "-T", "0.9"]]
    assert app.speed == 90
    assert _preview_source(fake_tools) == "shift0-speed90.flac"
    # the whole 19 s song is 21.1 s of the slower copy
    assert _preview_t(fake_tools)[1] == pytest.approx(19 / 0.9, abs=0.001)
    assert app.status_var.get() == "Speed set to 90%."


def test_trim_points_stay_put_and_the_length_shows_the_saved_length(fake_tools, app,
                                                                   quick_transpose):
    _ready(app)
    app._trim_changed(4, 16, True)
    _preview_ready(app)
    _speed(app, 75)
    _transposed(app)
    assert (app.spec.start, app.spec.end) == (4, 16)
    assert app.length_var.get() == "Trimmed length 12.0 s · 16.0 s at 75%"
    ss, t = _preview_t(fake_tools)
    assert ss == pytest.approx(4 / 0.75, abs=0.001) and t == pytest.approx(16, abs=0.001)


def test_typed_speeds_are_clamped_and_junk_is_rejected(fake_tools, app, quick_transpose):
    _ready(app)
    for typed, wanted in (("73", 73), ("200", 150), ("20%", 50), ("fast", 50), ("", 50)):
        app.speed_var.set(typed)
        app._speed_typed()
        assert app.speed_wanted == wanted, typed
        assert app.speed_var.get() == str(wanted)
    app.cancel()


def test_return_in_the_speed_box_applies_and_leaves_the_box(fake_tools, app, quick_transpose):
    _ready(app)
    app.speed_box.focus_force()
    app.update()
    app.speed_var.set("80")
    app.speed_box.event_generate("<Return>")
    app.update()
    assert app.speed_wanted == 80
    assert app.focus_get() is not app.speed_box
    _transposed(app)
    assert app.speed == 80


def test_shift_and_speed_together_make_one_copy(fake_tools, app, save_to, quick_transpose):
    _ready(app)
    _pick(app, "B-flat")
    app.transpose_by(1)
    app.transpose_by(1)
    _speed(app, 75)
    assert app.status_var.get() == "Preparing +2 at 75%…"
    _transposed(app)
    assert [a[1:5] for a in fake_tools.rubberband_argvs] == [["-p", "2", "-T", "0.75"]]
    assert app.status_var.get() == "Transposed +2 → C, at 75%."
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    assert save_to["initialfile"] == "Me at the zoo - AUDIO - C (75%).mp3"
    argv = fake_tools.save_argv
    assert Path(argv[argv.index("-i") + 1]).name == "shift2-speed75.flac"
    assert float(argv[argv.index("-t") + 1]) == pytest.approx(19 / 0.75, abs=0.001)


def test_speed_without_a_key_goes_in_the_filename(fake_tools, app, save_to, quick_transpose):
    _ready(app)
    _speed(app, 120)
    _transposed(app)
    app.save()
    _pump(app, lambda: app.state == main.SAVED)
    assert save_to["initialfile"] == "Me at the zoo - AUDIO (120%).mp3"


def test_cancel_restores_the_previous_speed_and_shift(fake_tools, app, quick_transpose):
    _ready(app)
    app.transpose_by(1)
    _speed(app, 80)
    _transposed(app)
    fake_tools.hold_transpose = True
    _speed(app, 60)
    _pump(app, lambda: len(fake_tools.rubberband_argvs) == 2)
    app.cancel()
    assert app.state == main.READY
    assert (app.shift, app.speed, app.speed_wanted) == (1, 80, 80)
    assert app.speed_var.get() == "80"
    _pump(app, lambda: not app._worker.is_alive())
    _preview_ready(app)
    assert app.status_var.get() == "Cancelled. Still +1 at 80%."
    assert _preview_source(fake_tools) == "shift1-speed80.flac"


def test_speed_resets_for_a_new_url(fake_tools, app, quick_transpose):
    _ready(app)
    _speed(app, 70)
    _transposed(app)
    _fetch(app)
    assert (app.speed, app.speed_wanted, app.speed_var.get()) == (100, 100, "100")


def test_cursor_moves_at_the_songs_pace(fake_tools, app, player, quick_transpose):
    _ready(app)
    app._trim_changed(2, 18, True)
    _preview_ready(app)
    _speed(app, 50)
    _transposed(app)
    app.preview_from_start()
    assert app.cursor == pytest.approx(2)
    player.clock.now += 4                       # 4 s heard at half speed = 2 s of song
    app._tick()
    assert app.cursor == pytest.approx(4)
    app.pause()
    assert app.cursor == pytest.approx(4)
    app.toggle_play()                            # resumes from the cursor: 4 s of song, 8 s of copy
    assert player.offset == pytest.approx(8)
    assert _wav_seconds(player.procs[-1].argv[1]) == pytest.approx(28, abs=0.01)
    app.preview_from_end()                       # the last 10 s heard = 5 s of song
    assert app.cursor == pytest.approx(13)


def test_speed_keys_but_not_while_typing(fake_tools, app, quick_transpose):
    _ready(app)
    app.focus_force()
    app.update()
    for keysym, wanted in (("bracketleft", 95), ("bracketleft", 90), ("bracketright", 95),
                           ("backslash", 100)):
        app.event_generate(f"<Key-{keysym}>")
        app.update()
        assert app.speed_wanted == wanted, keysym
    app.speed_box.focus_force()
    app.update()
    app.speed_box.event_generate("<Key-bracketleft>")
    app.update()
    assert app.speed_wanted == 100


def test_speed_never_resizes_the_window(fake_tools, app, quick_transpose):
    _ready(app)
    app.update_idletasks()
    width = app.winfo_reqwidth()
    for value in (50, 75, 150):
        _speed(app, value)
        app.update_idletasks()
        assert app.winfo_reqwidth() == width
    app.cancel()


# --- dialogs on a second display ------------------------------------------------

def test_dialogs_go_over_the_window_even_at_negative_coordinates():
    # A display left of (or above) the main one has negative coordinates;
    # clamping them to 0 threw the title editor onto the other display.
    assert main.over_parent(-2400, 200, 640, 478, 80) == (-2319, 280)
    assert main.over_parent(-2400, -500, 640, 478, 60) == (-2319, -440)
    assert main.over_parent(300, 100, 640, 478, 80) == (381, 180)


def test_title_editor_and_prereq_dialog_are_placed_over_the_app(fake_tools, app, monkeypatch):
    placed = []
    monkeypatch.setattr(main, "place_over", lambda win, parent, top: placed.append((type(win), parent, top)))
    _fetch(app)
    app.edit_title()
    app.title_sheet.close()
    app.tools = main.tools.Toolset(paths={}, brew=None, missing=["yt-dlp"])
    app.show_prereq_dialog()
    app.prereq_dialog.close()
    assert placed == [(main.TitleSheet, app, 80), (main.PrereqDialog, app, 60)]


def test_the_window_reopens_where_it_was(fake_tools, monkeypatch):
    monkeypatch.setattr(main.windowpos, "screens", lambda: [(0, 0, 3000, 2000)])
    first = main.App()
    first.geometry("700x800+250+120")
    first.update()
    first._on_close()                       # quitting remembers the place
    assert main.settings.load()["window_geometry"].startswith("700x800+")
    saved = main.settings.load()["window_geometry"]
    second = main.App()
    second.update()
    try:
        assert second.geometry() == saved
    finally:
        second._on_close()


def test_moving_the_window_is_remembered_a_second_later(fake_tools, app, monkeypatch):
    monkeypatch.setattr(main, "WINDOW_SAVE_MS", 50)
    app.geometry("700x800+260+130")
    app.update()
    _pump(app, lambda: main.settings.load()["window_geometry"] == app.geometry(), timeout=3)
