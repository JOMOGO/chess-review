"""A tiny stand-in for a UCI engine, run as a subprocess by the tests (no
real Stockfish in the test run).

Usage: python fake_uci_engine.py <id name> [<reject marker>]

Answers ``uci``/``isready``, ignores options, and answers every ``go`` with
one ``info`` line and ``bestmove (none)``. When a ``position`` command
contains ``<reject marker>`` it behaves like Stockfish 19 on an invalid
position: prints ``info string CRITICAL ERROR ...`` and exits.
"""

import sys


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else "Fake Engine"
    reject = sys.argv[2] if len(sys.argv) > 2 else None
    out = sys.stdout
    for raw in sys.stdin:
        line = raw.strip()
        if line == "uci":
            out.write(f"id name {name}\nid author tests\n")
            out.write("option name Threads type spin default 1 min 1 max 1024\n")
            out.write("option name Hash type spin default 16 min 1 max 33554432\n")
            out.write("uciok\n")
        elif line == "isready":
            out.write("readyok\n")
        elif line.startswith("position") and reject and reject in line:
            out.write(
                f"info string CRITICAL ERROR: Command `{line}` failed. "
                "Reason: Unsupported position. Incorrect number of kings.\n"
            )
            out.flush()
            sys.exit(0)
        elif line.startswith("go"):
            out.write("info depth 1 seldepth 1 multipv 1 score cp 13 nodes 20 nps 1000 time 1\n")
            out.write("bestmove (none)\n")
        elif line == "quit":
            out.flush()
            return
        out.flush()


if __name__ == "__main__":
    main()
