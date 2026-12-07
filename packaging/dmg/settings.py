# The Mac disk image's window: the app on the left, an arrow, and Applications on the right, on
# background.tiff (background.png and background@2x.png, made with tiffutil -cathidpicheck).
# Used by dmgbuild, which writes the window's layout itself rather than asking Finder to. Run from
# the repository's top folder:
#   dmgbuild -s packaging/dmg/settings.py -D app=path/to/LiveTrans.app LiveTrans out.dmg
import os.path

app = defines["app"]  # noqa: F821 (dmgbuild provides `defines`)

format = "UDZO"
filesystem = "HFS+"
files = [app]
symlinks = {"Applications": "/Applications"}
hide_extensions = [os.path.basename(app)]

background = "packaging/dmg/background.tiff"
window_rect = ((200, 120), (660, 400))
default_view = "icon-view"
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
icon_size = 128
text_size = 13
icon_locations = {
    os.path.basename(app): (165, 185),
    "Applications": (495, 185),
}
