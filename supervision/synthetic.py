#!/usr/bin/env python3
"""Write a made-up telemetry stream for a guard: synthetic.py STEP...

No sensor is read. Every value comes from the command line, so nothing that a guard does with this
stream says anything about a card.

A STEP is one line of text, written every 100 ms until SIGUSR1 moves on to the next one. NOW in it
becomes CLOCK_BOOTTIME in nanoseconds: '[NOW,40,45,41,43]' is a harmless row for two dies, watts
before degrees. The step 'silent' writes nothing and keeps the stream open.

After the last step the stream ends. A guard must take that for a loss, so a plan that is too short
stops the worker. This process also ends when nobody reads the stream any more.
"""
import os
import signal
import sys
import time

PERIOD = 0.1  # seconds

if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR1})
    for step in sys.argv[1:]:
        while True:
            if step != "silent":
                os.write(1, step.replace("NOW", str(time.clock_gettime_ns(time.CLOCK_BOOTTIME))).encode() + b"\n")
            if signal.sigtimedwait({signal.SIGUSR1}, PERIOD):
                break
