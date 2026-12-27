# SPDX-License-Identifier: Apache-2.0
"""Check an ordinary closed Rattle command against its packed MIR and run it in WasmEdge."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

import machine
import reference


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="single Rattle source file with a u8 main")
    parser.add_argument("--stack-size", type=int, default=64, help="guest stack bytes (default 64)")
    parser.add_argument("--fuel", type=int, default=512, help="Wasm instruction budget (default 512)")
    outcome = parser.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--expect", type=int, help="expected exit byte")
    outcome.add_argument("--overflow", action="store_true", help="expect a refused guest stack frame")
    outcome.add_argument("--cycle", type=int, nargs=2, metavar=("PREFIX", "PERIOD"),
                         help="prove silent divergence from a repeating pair of states (Wasm steps)")
    args = parser.parse_args()
    if args.cycle and (args.cycle[0] < 0 or args.cycle[1] <= 0 or sum(args.cycle) > args.fuel):
        parser.error("--cycle requires PREFIX >= 0, PERIOD > 0 and PREFIX + PERIOD <= --fuel")
    if args.fuel <= 0:
        parser.error("--fuel must be positive")
    if not 0 <= args.stack_size <= 2**30 - 1024:
        parser.error("--stack-size outside the compiler's command range")
    if args.expect is not None and not 0 <= args.expect < 256:
        parser.error("--expect must be a byte")
    source = args.source.resolve()
    if source.suffix != ".rt" or not source.is_file():
        parser.error("expected a Rattle source file")
    # Match the backend's 16-byte stack rounding for the initial globals.
    stack = (args.stack_size + 15) // 16 * 16
    with tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory() as project:
        module = Path(work) / "candidate.wasm"
        table = machine.compile_projected(source, module, stack)
        theory = reference.prepare(Path(project))
        if args.cycle:
            machine.verify_cycle(theory, module, table, stack, *args.cycle, source=source)
        else:
            expected = "overflow" if args.overflow else args.expect
            machine.verify_replay(theory, module, table, stack, expected, budget=args.fuel, source=source)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Replay failed: {error}")
