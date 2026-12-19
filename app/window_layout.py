"""Window geometry for the settings dialog: fit the content, stay on screen.

Pure helpers (no Tk): the dialog is sized to the tallest tab once, clamped
to the screen so nothing is cut, and centred on the monitor.
"""
MIN_W = 900
MIN_H = 520
PREFERRED_H = 720
SCREEN_MARGIN_X = 40
SCREEN_MARGIN_Y = 80
SIDEBAR_WIDE_W = 214
SIDEBAR_COMPACT_W = 164
COMPACT_W_THRESHOLD = 980
COMPACT_H_THRESHOLD = 660
CONTENT_MAX_W = 860


def layout_mode(width: int, height: int,
                scale: float = 1.0) -> tuple[bool, bool, int]:
    """Responsive sidebar breakpoints for the settings window.

    Returns ``(compact_w, compact_h, sidebar_w_px)`` so narrow windows slim
    the rail and short windows tighten navigation spacing and hide the bottom
    privacy card before scrolling kicks in.
    """
    compact_w = int(width) < round(COMPACT_W_THRESHOLD * scale)
    compact_h = int(height) < round(COMPACT_H_THRESHOLD * scale)
    sidebar_w = round((SIDEBAR_COMPACT_W if compact_w else SIDEBAR_WIDE_W) * scale)
    return compact_w, compact_h, sidebar_w


def fit_size(req_w: int, req_h: int, screen_w: int, screen_h: int,
             scale: float = 1.0) -> tuple[int, int]:
    """The window size: at least the minimum, at most the screen minus margin.

    The height also stops at the preferred size so a tall tab scrolls
    instead of turning the dialog into a full-screen column; the margin
    leaves room for the taskbar and keeps the window draggable. The minimum
    wins over both caps so a tiny screen still shows the dialog.
    """
    margin_x = round(SCREEN_MARGIN_X * scale)
    margin_y = round(SCREEN_MARGIN_Y * scale)
    room_w = max(1, screen_w - margin_x)
    room_h = max(1, screen_h - margin_y)
    min_w = min(round(MIN_W * scale), room_w)
    min_h = min(round(MIN_H * scale), room_h)
    cap_h = max(min_h, round(PREFERRED_H * scale))
    return (min(max(min_w, int(req_w)), room_w),
            min(max(min_h, int(req_h)), room_h, cap_h))


def place_xy(width: int, height: int, screen_w: int,
             screen_h: int) -> tuple[int, int]:
    """Centred on the screen; never negative on a screen smaller than the window."""
    return max(0, (screen_w - width) // 2), max(0, (screen_h - height) // 2)
