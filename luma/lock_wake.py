"""Wake Cinnamon's unlock dialog so PAM (and face verify) actually runs.

v1.0.5 fix — hands-off lock never started PAM: on Cinnamon the unlock
widget is initially hidden and the PAM conversation (whose first step is
Luma's pam_exec face helper) only starts on wake activity
(``simulate_user_activity`` -> ``initialize_pam``). Lock the screen and
touch nothing and the helper never runs at all, so face unlock could
never fire no matter how good recognition was.

The fix needs no stored password and types nothing: shortly after the
lock signal, Luma calls the screensaver's own ``SimulateUserActivity``
D-Bus method once. That is exactly what a mouse wiggle does — it shows
the unlock dialog and starts PAM, the face helper runs first, a match
unlocks, and any failure falls through to the normal password prompt.
The existing max-3-attempts + cooldown limiter is untouched, and the
wake is debounced to once per lock episode so it can never loop.

This module is deliberately GTK-free so the episode/debounce logic is
unit-testable; ``luma.app`` owns the GLib timer and the D-Bus call.
"""
from __future__ import annotations

# Long enough for the lock stage to settle, short enough to feel
# hands-off. Oliver's Acer is slow; 1.2s matches the agreed design.
WAKE_DELAY_MS = 1200

# (bus name, object path, interface) in preference order. Cinnamon is
# the target; freedesktop/GNOME names are fallbacks for other sessions
# that expose the same method. Callers must use NO_AUTO_START so a
# missing service is an error to log, not a daemon to spawn.
WAKE_TARGETS = (
    ("org.cinnamon.ScreenSaver", "/org/cinnamon/ScreenSaver",
     "org.cinnamon.ScreenSaver"),
    ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver",
     "org.freedesktop.ScreenSaver"),
    ("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver",
     "org.gnome.ScreenSaver"),
)
WAKE_METHOD = "SimulateUserActivity"


class LockEpisodeGate:
    """Debounce wake-ups to exactly once per lock episode.

    ``ActiveChanged`` can arrive from several interfaces for the same
    lock; only the unlocked->locked transition may schedule a wake, an
    unlock before the timer fires cancels it, and a wake that already
    fired never refires until the screen has unlocked and locked again.
    """

    def __init__(self) -> None:
        self.locked = False
        self.wake_scheduled = False
        self.wake_done = False

    def active_changed(self, locked: bool) -> str | None:
        """Feed an ActiveChanged value. Returns "schedule" when the
        caller should arm the wake timer, "cancel" when it should
        disarm a pending one, else None."""
        locked = bool(locked)
        if locked == self.locked:
            return None  # duplicate signal (other interface) — ignore
        self.locked = locked
        if locked:
            if self.wake_done or self.wake_scheduled:
                return None
            self.wake_scheduled = True
            return "schedule"
        # Unlock ends the episode; the next lock may wake again.
        self.wake_done = False
        if self.wake_scheduled:
            self.wake_scheduled = False
            return "cancel"
        return None

    def wake_fired(self) -> bool:
        """Timer callback gate: True only if still locked and this
        episode's single wake has not happened yet."""
        if not self.locked or not self.wake_scheduled or self.wake_done:
            return False
        self.wake_scheduled = False
        self.wake_done = True
        return True

    def wake_skipped(self) -> None:
        """Eligibility failed at schedule/fire time: consume this
        episode's wake so later duplicate signals don't retry it."""
        self.wake_scheduled = False
        if self.locked:
            self.wake_done = True
