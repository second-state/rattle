# SPDX-License-Identifier: Apache-2.0
"""Check an ordinary closed Rattle command against its packed MIR and run it in WasmEdge."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

import machine
import reference
from execution import parse_outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="single Rattle source file with a u8 main")
    parser.add_argument("--stack-size", type=int, default=64, help="guest stack bytes (default 64)")
    args = parse_outcome(parser)
    if not 0 <= args.stack_size <= 2**30 - 1024:
        parser.error("--stack-size outside the compiler's command range")
    source = args.source.resolve()
    if source.suffix != ".rt" or not source.is_file():
        parser.error("expected a Rattle source file")
    # Match the backend's 16-byte stack rounding for the initial globals.
    stack = (args.stack_size + 15) // 16 * 16
    with tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory() as project:
        module = Path(work) / "candidate.wasm"
        table, statics = machine.compile_tables(source, module, stack)
        theory = reference.prepare(Path(project))
        expected = "overflow" if args.overflow else args.expect
        if args.growth_bytes is not None:
            machine.verify_refusals(theory, module, table, stack, expected, args.refused_map,
                                    growth=args.growth_bytes, growth_budget=args.growth_budget,
                                    budget=args.fuel, source=source, statics=statics)
        elif args.summarize:
            machine.verify_summaries(theory, module, table, stack, expected, args.fuel,
                                     source=source, statics=statics)
        elif statics:
            machine.verify_statics(theory, module, table, statics, stack, expected,
                                   cycle=args.cycle, budget=args.fuel, source=source)
        elif args.cycle:
            machine.verify_cycle(theory, module, table, stack, *args.cycle, source=source)
        else:
            machine.verify_replay(theory, module, table, stack, expected, budget=args.fuel, source=source)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Replay failed: {error}")
