- Exits: a failed account, position or bar read no longer skips an exit (`goldbot.engine.bar_close`: the bar close moved out of
  runner.py, and the exits of an account refresh). The exits run, then the first error is raised; no entry is decided on that
  pass. An exit policy that did not run is a fault, retried at every base close as at its timeframe's last close.
- A stop move that raises in the reconcile or the Friday rule is the exit fault "stop move" until the broker shows the stop.
- Behaviour change with no error: at an intraday close whose own bar is missing, or with too few bars for a frame, the hard flat now runs at that
  close (before: the next close that had a bar).
