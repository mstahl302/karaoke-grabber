import sys

import pytest

from karaokegrab import windowpos

# A laptop as the main display (menu bar at the top) and a 4K display to its
# left and a little higher, as Tk sees them: the user's real layout.
LAPTOP = (0, 40, 1710, 1072)
BIG = (-3840, -811, 3840, 2160)
BOTH = [LAPTOP, BIG]
DEFAULT = (640, 757)


@pytest.mark.parametrize("text, rect", [
    ("640x757+-2400+200", (-2400, 200, 640, 757)),
    ("640x757+-2400+-500", (-2400, -500, 640, 757)),
    ("800x900+30+60", (30, 60, 800, 900)),
    ("1x1+0+0", None),            # not shown yet
    ("", None),
    ("garbage", None),
    (None, None),
])
def test_parse(text, rect):
    assert windowpos.parse(text) == rect


def test_a_window_on_the_left_display_comes_back_there():
    assert windowpos.restore("640x757+-2400+200", BOTH, DEFAULT) == "640x757+-2400+200"
    assert windowpos.restore("640x757+-2400+-500", BOTH, DEFAULT) == "640x757+-2400+-500"


def test_a_window_on_the_laptop_comes_back_there():
    assert windowpos.restore("700x800+300+100", BOTH, DEFAULT) == "700x800+300+100"


def test_display_unplugged_opens_centred_on_the_main_display():
    # The big display is gone: the saved place is off every display left.
    geometry = windowpos.restore("640x757+-2400+200", [LAPTOP], DEFAULT)
    assert geometry == f"640x757+{(1710 - 640) // 2}+{40 + (1072 - 757) // 2}"


def test_first_launch_opens_centred_on_the_main_display():
    assert windowpos.restore("", BOTH, DEFAULT) == f"640x757+535+{40 + 157}"


def test_partly_off_a_display_is_nudged_fully_onto_it():
    # Title bar still on the big display, but the window hangs off its left edge.
    assert windowpos.restore("640x757+-3900+200", BOTH, DEFAULT) == "640x757+-3840+200"
    # ...or off the bottom of the laptop
    assert windowpos.restore("640x757+100+600", BOTH, DEFAULT) == f"640x757+100+{40 + 1072 - 757}"


def test_bigger_than_the_display_is_shrunk_to_fit():
    assert windowpos.restore("2000x1500+0+40", [LAPTOP], DEFAULT) == "1710x1072+0+40"


def test_title_bar_hidden_above_a_display_counts_as_lost():
    # The title bar would sit under the menu bar / above the top: not grabbable.
    geometry = windowpos.restore("640x757+300+-200", [LAPTOP], DEFAULT)
    assert geometry == f"640x757+535+{40 + 157}"


def test_unknown_displays_use_the_saved_place_as_is():
    assert windowpos.restore("640x757+-2400+200", None, DEFAULT) == "640x757+-2400+200"
    assert windowpos.restore("", None, DEFAULT) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="AppKit only on macOS")
def test_real_displays_are_found_main_first():
    displays = windowpos.screens()
    assert displays and displays[0][0] == 0
    assert all(w > 0 and h > 0 for _x, _y, w, h in displays)
