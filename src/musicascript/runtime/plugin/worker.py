"""Plugin worker process entry point. See `executor.SubprocessExecutor`."""

import sys

from musicascript.runtime.plugin.executor import child_main

if __name__ == "__main__":
    child_main(sys.argv[1])
