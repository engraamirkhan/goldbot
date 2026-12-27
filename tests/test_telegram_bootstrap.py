"""The Telegram service survives a refused first connection. On 2026-12-26 one ConnectError while the bot started ended
the process; the restart inside the deploy's 90 s watch rolled back a good release."""
from __future__ import annotations

from goldbot.telegram import bot as botmod


class _App:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def run_polling(self, **kw: object) -> None:
        self.calls.append(kw)


def test_the_first_contact_is_retried_and_bounded():
    b = object.__new__(botmod.TelegramBot)
    b.app = app = _App()
    b.run()
    (kw,) = app.calls
    retries = kw["bootstrap_retries"]
    assert isinstance(retries, int)
    assert retries >= 5                 # rides out a short outage
    assert retries <= 20                # never endless (-1): a lasting outage must still end the process and be seen
