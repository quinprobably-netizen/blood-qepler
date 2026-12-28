"""Run a command and kill it once everything in this PID namespace together holds more than LIMIT MiB.
  cap.py LIMIT COMMAND...
Pages that several processes share count once (PSS), as a cgroup would count them. Prints the peak to stderr.
"""
import os, signal, subprocess, sys, time

limit = int(sys.argv[1]) * 1024
command = subprocess.Popen(sys.argv[2:], start_new_session=True)
peak = 0
while command.poll() is None:
    total = 0
    for name in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{name}/smaps_rollup") as rows:
                total += next(int(row.split()[1]) for row in rows if row.startswith("Pss:"))
        except (OSError, StopIteration):
            pass  # It has just ended.
    peak = max(peak, total)
    if total > limit:
        os.killpg(command.pid, signal.SIGKILL)
        sys.exit(f"cap.py: killed at {total // 1024} MiB")
    time.sleep(0.02)
print(f"peak {peak // 1024} MiB", file=sys.stderr)
sys.exit(command.returncode if command.returncode >= 0 else 128 - command.returncode)
