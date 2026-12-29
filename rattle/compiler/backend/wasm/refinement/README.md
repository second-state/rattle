# Phase one checklist for MIR to WebAssembly

**Goal.** Given a verified MIR program and the exact module bytes produced from it, show that every execution allowed by the Wasm and host models has an observable behavior allowed by MIR. State the resource and progress assumptions explicitly. The native backend's [`IsBuiltFrom`](../../codegen/specs/Program.antt) and [behavior relation](../../refinement/behavior/src/Behavior.antt) are the starting points.

## Wasm machine and MIR simulation

The general path targets the output of [ordinary codegen](../src/lib.rt). Both the constant-return certificate and the scalar command test use it. The two output examples below retain their specialized instruction models.

### P0.1 · Machine

[Module.antt](src/Module.antt) defines the supported i32 and i64 instructions and encodes the code section from a function list. Local declarations preserve their i32/i64 runs, and the machine allocates the same number of typed locals on a call. [Machine.antt](src/Machine.antt) runs that same list. A frame carries the remaining code, locals, operands and labels. A direct call saves the caller's continuation and stack tail, reverses the popped arguments into parameter order and zeroes the extra locals. A label saves the enclosing operands. Branching to a loop re-enters its opener, while branching to a block continues after its matching end.

[Memory.antt](src/Memory.antt) models a single unshared memory32. An effective address includes the offset before the bounds check. A failing store traps without changing a byte. The model proves a bound on accepted addresses and the little-endian word round trip. [Checks.antt](src/Checks.antt) exercises nested control, malformed accesses, unaligned stores, arithmetic at the page boundary and fuel exhaustion.

[LinearMemory.antt](src/LinearMemory.antt) relates the remaining bytes of each live MIR block to linear memory, including blocks with [unmapped pages](#releasing-part-of-a-mapping). `MemoryImage` checks the memory32 page limit and every live block's bounds and contents. `MemoryStateImage` also requires MIR's `Disjoint` property. A pointer's provenance must name a live block containing the whole access, and the access must avoid every released range. Given those facts, `pointer_image` derives the Wasm bounds and byte relation for the requested subrange. Initialized bytes agree modulo 256. The relation leaves uninitialized bytes and bytes outside live blocks unconstrained.

For any positive access size, `store_matches` proves that MIR's `perform_memory` succeeds and preserves the state image given a matching Wasm `StoreEffect`. That effect specifies the new bytes, the unchanged bytes outside the interval and the unchanged page count. Disjointness protects neighboring live blocks. MIR's `stays_disjoint` proves the updated memory still has that property. `pointer_after_store` recovers the pointer for a subsequent access. The transition model now covers one-, two-, four- and eight-byte little-endian accesses, with the eight-byte computed write exercised in `Checks.antt`.

[PointerOffset.antt](src/PointerOffset.antt) shifts a represented pointer to any in-block subrange, preserving the block ID, provenance, liveness and byte relation. For a positive access that fits memory32, narrowing the address through `i32.wrap_i64` preserves it exactly. [ByteAccess.antt](src/ByteAccess.antt) applies the read and write rules to these shifted pointers. [WideWord.antt](src/WideWord.antt) extends them to eight-byte little-endian accesses.

[Wide.antt](src/Wide.antt) evaluates the array initialization, both computed addresses and the exit path. [DynamicMir.antt](src/DynamicMir.antt) checks the corresponding MIR requests and replays the packed entry. The [integration test](../../../../tests/wasm/machine.py) checks that the array fixture has the same packed payload and typed Wasm image as an ordinary build, then [certifies the whole command](#replaying-a-compiled-command).

For a pointer spanning a whole live stack block, `free_matches` proves that MIR releases it and preserves the state image with unchanged Wasm memory. MIR keeps the dead block at its original index. Given a pointer into any other block, `pointer_after_free` preserves its provenance, bounds and byte relation across this release.

[Word.antt](src/Word.antt) proves the four-byte effect of Wasm's `put_word`. `WordImage` relates each MIR byte to the corresponding little-endian digit. `encoded_word` establishes this relation for MIR's `number_bytes` with any provenance. `load32_matches` recovers the relation for the bytes returned by a load. If all four are initialized and in range, `decoded_load32` proves that MIR's little-endian `read_number` returns the exact Wasm word.

The machine assumes a validated, instantiated module with i32 or i64 parameters and results, mutable i32 globals and empty block signatures. A return delivers the declared number of results in stack order. An implicit return must have exactly that many operands. The only modeled host call here is a terminating `proc_exit`. It distinguishes a live state, an invalid step, a trap, a normal return and a host exit. A finite evaluation budget can leave a live state. The model does not validate arbitrary binary input or model engine resource limits.

### P0.2 · Simulation

[Simulation.antt](src/Simulation.antt) follows the native [function simulation](../../refinement/function/src/Function.antt) design. The native [Processor](../../refinement/function/src/Processor.antt) interface expects a byte-addressed executable image, per-instruction memory rights and a witness table cache. Wasm has indexed functions, structured labels and separate linear memory. We relate its states directly to [RattleMachine](../../../../logic/semantics/machine/src/Machine.antt) and reuse [RattleBehavior.Allows](../../refinement/behavior/src/Behavior.antt).

[Invariant.antt](src/Invariant.antt) packages the initial MIR state, its `StartsIn` witness and the control relation in `StateInvariant`. Every `Simulation` requires a `MemoryStateInvariant` showing that the relation implies `MemoryStateImage` at each running MIR and active Wasm pair. Each finite `Path.segment` carries this witness. The constant and scalar commands have empty MIR memories and prove the Wasm page limit from the stack bound.

1. Supply an initial MIR state satisfying `StartsIn` and an invariant relating it to the launched Wasm state.
2. At every live synchronization point, advance both sides. A `Move` consists of one or more genuine single-thread MIR scheduling steps. Wasm takes one step plus a finite delay. Every intervening step decreases the remaining delay. `Pending` requires the memory image where the delay ends. Intermediate instructions may temporarily change memory.
3. For any fuel, `explains` gives a reachable MIR state and a pending synchronization or a matching terminal state. Invalid states, traps and stray results at command exit are excluded by this pure relation.
4. For a normal return or host exit, `allowed` constructs a fair MIR run explaining the same status and empty observable trace. [Termination.antt](src/Termination.antt) also handles the finite trace of the single-write example. Its `finish_as` rule requires evidence that memory and thread requests were never refused. The more general `finish_counted` rule accepts a ledger covering all refusals.

The [constant entry](src/Mir.antt) instantiates this relation at call, frame reservation, return and halt. Its [certificate](src/Lib.antt) also proves that the model reaches its expected outcome within 40 steps. A conditional result about exits alone would allow an infinite loop.

### Observing the full execution

[Observation.antt](src/Observation.antt) defines a behavior indexed by the number of Wasm steps from launch. A live frame reports `running`. A normal return from `_start` reports exit 0 and `proc_exit` reports its argument. Only a trap following a recognized failing stack guard reports `overflowed`. Other traps, invalid states and stray results report `crashed`. These pure commands have no observable system calls or host resource requests, so their trace and ledger stay empty.

[The reference checker](reference/src/Lib.antt) combines the three forms of execution evidence in `verify`. Its common conclusion, `Verified`, requires the complete encoded file, every packed row's agreement with the compiler and `Observation.Refines` for the launched machine. This proves `Allows` for every nondecreasing, unbounded sampling of the behavior, including every individual instruction. One fair MIR run explains all snapshots. The sampler may pause or skip steps. It cannot stop permanently before a terminal result.

For finite runs the proof extends the terminal explanation backwards over each running observation. It can reuse MIR time zero until the command ends because the prefix is silent. The state simulation separately accounts for intermediate memory and control. For divergent runs the productive invariant supplies a fair, continuously running explanation. The tests check the snapshots at launch, immediately before termination, at termination and one step later. The array example also samples steps 0, 0, 2, 4 and so on.

### Reusable instruction rules

[ByteAccess.antt](src/ByteAccess.antt) matches a plain MIR request to a single Wasm `store8`, unsigned `load8`, `store16`, unsigned `load16`, `store32`, `load32`, `store64` or `load64`. Each transition schedules thread 0, executes the instruction and supplies the next memory image to the continuation. Each operation records a single access of the corresponding width in the MIR history. The thread must be awake, the history must accept the access, and the Wasm base plus offset must equal the MIR address. MIR alignment and write permission remain explicit obligations. Wasm memory instructions encode power-of-two alignment hints up to the natural width, as in [the compiler](../src/code.rt). The hint affects the binary. Only the effective address and access width determine whether the Wasm bounds check succeeds.

[Checks.antt](src/Checks.antt) composes a store and a load with a halt in two fixtures. Both use two adjacent live blocks. The byte case stores the low byte of 263 at 3 + 1, reads it at 2 + 2 and passes 7 to `proc_exit`. The word case stores `0x89abcdef` at unaligned address 5 with MIR alignment 1 and Wasm hint `align=1`. It compares all 32 bits of the loaded word and exits with 1 on equality. [machine.py](../../../../tests/wasm/machine.py) assembles both fixtures with WABT, checks the entire binaries and their six-step and eight-step executions with AnTT, and compares interpreter, JIT and AOT outcomes. Both MIR paths start at the store request after Wasm prepares its operands. The [stack slot proof](#checking-a-compiled-stack-slot) uses the same byte rules starting from a compiled entry.

[Scalar.antt](src/Scalar.antt) relates wrapping `u32` addition, subtraction and multiplication to MIR's `binary_value` for all input pairs. The instruction rule preserves the rest of the operand stack, locals, labels, callers and store. A second rule composes it with the compiler's two-argument helper body and the calling convention at any matching function index.

[Locals.antt](src/Locals.antt) relates each initialized MIR `u32` or boolean to its Wasm local through an injective slot map. An assignment checks the MIR expression and destination type and preserves the other bindings. The rule covers `local.set` and the fused store and reload `local.tee`. Straight-line prefixes compose with arbitrary remaining code and additive step counts. [Checks.antt](src/Checks.antt) uses a layout with one scratch slot to compose a constant assignment and an equality test.

The following rules apply to any matching instruction sequence and MIR fragment. The step counts include the instructions executed inside callees.

| Fragment | Wasm steps | MIR correspondence |
|---|---:|---|
| [Guard](src/Guard.antt) | 5 | Read a local and an immediate, compare with `eq`, `ne` or `lt_u`, assign a boolean and enter the selected arm. The label points past the matching end, including for nested conditionals. |
| [Arithmetic helper](src/Leaf.antt) and [call](src/Call.antt) | 6 | Check the two parameters, assignment and return with `run_function`. The helper carries one internal type term. MIR takes four scheduling steps to call, reserve a frame, reserve table space and return. |
| [Direct call site](src/CallSite.antt) | 10 | Fetch both operands, call the helper, store its result in a temporary and copy it to the destination. The destination can overwrite an input. |
| [Conditional with a call in each arm](src/Join.antt) | 16 | Combine the guard, selected call site and closing delimiter. Both paths restore the enclosing stack and labels and resume the same MIR continuation with the selected result. |
| [Loop control](src/Loop.antt) | 2 to enter, 3 to repeat, 1 to break | Unfold the MIR loop once. On normal completion, crossing `else`, branching to depth 0 and reopening the loop match the silent scheduling step of `iterate`. In the other arm, `br 2` crosses the Wasm conditional, loop and block for a MIR `exit 1`. |

### Growing linear memory and mapping fresh pages

The machine models `memory.size` and `memory.grow` for one unshared memory32 with no declared maximum. It assumes enough host resources for growth up to 65,536 pages. The unsigned page count is added without wrapping. Success returns the previous count. Exceeding the limit returns `i32(-1)` with the original store. A request for zero pages succeeds even at the limit.

[Growth.antt](src/Growth.antt) proves that all old live blocks retain their byte images and that every newly accessible byte is zero, even when the previous contents function was nonzero outside its bounds. A positive, non-null, 4 KiB-aligned subrange of the new space can implement a MIR `map_pages` request. The rule schedules thread 0, derives disjointness, records a write of exactly the requested size and returns a writable pointer with a fresh block ID. Old pointers retain their provenance. The refusal rule resumes MIR with `none` and appends `map_refused size` to its trace.

[GrowthCheck.antt](src/GrowthCheck.antt) connects a MIR mapping request, load and halt to a seven-instruction Wasm fixture. It multiplies the old page count by 65,536 and reads the new page's last byte. A second fixture checks preservation of a sentinel across growth by one, zero and `0xffffffff` pages. The integration test checks both complete binaries and runs them in three WasmEdge modes. The 4 GiB boundary cases run in AnTT only.

These instruction rules cover fresh memory. The [runtime allocator](../../../../library/wasi/src/pages.rt) also maintains free runs, rounds requests, clears reused bytes and reserves the final host page. Standalone growth is a synchronization barrier for pure replay. Bulk fills and copies require a matching request or [checked stack temporaries](#passing-large-values-through-memory).

### Replaying a compiled page mapping

[The page example](../../../../tests/wasm/replay_pages.rt) requests 4,096 bytes, stores 42 through the returned pointer and reads it back. The ordinary compiler emits 21 defined functions, including the allocator, its memory helpers and `_start`. The replay checks every instruction on the actual path and re-encodes all function bodies. The type section includes an auxiliary signature interned for a host intrinsic. The runtime reads a free run's length and link through a helper returning two i64 values.

```sh
./wasm.sh verify-mir tests/wasm/replay_pages.rt build/pages.wasm --stack-size 512 --expect 42 --fuel 1024
./wasm.sh recheck-mir tests/wasm/replay_pages.rt build/pages.wasm --stack-size 512 --expect 42 --fuel 1024
```

[ReplayEvent.antt](src/ReplayEvent.antt) requires an i64 → i64 call with the original MIR byte count on the operand stack. The pending mapping spans the runtime's internal calls and memory operations. Only the matching outer return supplies the nonzero address to the MIR machine. MIR checks the placement, creates a zero-filled block with its own provenance and records the access. The next synchronization checks the live memory image, including the new block. A prefix cannot end inside the runtime call.

With 512 bytes of stack the first terminal step is 964. Tests reject a budget of 963, a different aligned address and an 8-byte MIR request paired with the same Wasm. Both requests round to the same allocation and produce exit 42. A failed request has an observable refusal event and falls outside pure command replay.

The [reuse example](../../../../tests/wasm/replay_reuse.rt) writes 37 at offset 24, beyond the free list's 16 bytes of metadata. It releases the entire 32-byte block, requests 32 bytes again and adds 42 to the byte at the same offset.

```sh
./wasm.sh verify-mir tests/wasm/replay_reuse.rt build/reuse.wasm --stack-size 512 --expect 42 --fuel 2048
```

Replay checks the address and original size at entry to the `unmap_pages` call. It schedules the MIR release while the old bytes still agree, then follows the allocator through the matching return. The allocator can now write free-list metadata over the released bytes. At the second mapping the usual memory check requires zeroed bytes and MIR assigns a new block ID. The test pins both results to 65,536 and checks the exit at step 1,778. Using the old pointer in MIR or passing 31 to the Wasm release still gives the same Wasm result and fails replay.

### Releasing part of a mapping

The [partial release example](../../../../tests/wasm/replay_partial.rt) maps 4,097 bytes, writes 37 to its last byte and 91 to its first, and releases only the first 4,096 bytes. A new mapping at the original address receives a fresh block ID and stores 5. The old pointer to the last byte remains valid. The command returns 42 at step 1,641.

```sh
./wasm.sh verify-mir tests/wasm/replay_partial.rt build/partial.wasm --stack-size 512 --expect 42 --fuel 1641
```

[LinearMemory.antt](src/LinearMemory.antt) proves `unmap_matches` for any represented range that starts on a page boundary and ends on a page boundary or at the end of the mapping. The rule permits arbitrary changes inside the released range with the page count and all other bytes unchanged. The replay check separately allows allocator metadata outside live blocks. It checks bounds on the full block and skips only the specific bytes the block no longer owns. A new owner of the same address must satisfy its own byte checks.

A pointer witness rules out overlap with any hole across the entire access. [PointerOffset.antt](src/PointerOffset.antt) carries this evidence into a computed subrange. The tests release a middle page, overwrite it, and reject changes to the bytes immediately before and after it. MIR rejects a read spanning the hole even when both endpoints are live. Reading the reused address through the old block also fails replay despite the same Wasm exit.

### Resizing and moving a mapping

```sh
./wasm.sh verify-mir tests/wasm/replay_move.rt build/move.wasm --stack-size 512 --expect 42 --fuel 2365
./wasm.sh recheck-mir tests/wasm/replay_move.rt build/move.wasm --stack-size 512 --expect 42 --fuel 2365
```

The compiler lowers `remap_pages` to an `(i64, i64, i64) → i64` call. Replay checks the pointer and both byte counts before the allocator rounds them. Moving can overwrite the old block before returning. [Placement.antt](src/Placement.antt) therefore looks ahead within the remaining budget to propose the result at call entry. Replay then executes every instruction and checks the actual result at the matching return depth.

[ReplayMir.antt](src/ReplayMir.antt) schedules the compound MIR request once. On success the world reads the old bytes, releases the old mapping, maps the new block and writes the retained bytes. The proof carries disjointness through each operation. Bytes gained on growth are uninitialized in MIR. A zero result selects the refusal branch, which leaves the original world intact and emits no event. A refused initial `map_pages` request emits an event and uses a [separate rule](#checking-memory32-capacity-refusals).

| Compiled example | Checked result with a 512-byte stack | First exit step |
|---|---|---:|
| [Shrink](../../../../tests/wasm/replay_remap.rt) | 32 bytes become 16 at address 65,536 with a new block ID | 1,077 |
| [Move](../../../../tests/wasm/replay_move.rt) | A neighbor at 69,632 forces growth to 4,097 bytes to move to 73,728 | 2,365 |
| [Refusal](../../../../tests/wasm/replay_refused.rt) | A 4 GiB request returns zero and the old pointer still reads 42 | 1,057 |

[Memory.antt](src/Memory.antt) defines `memory.copy` using the original contents for both directions of overlap. [Machine.antt](src/Machine.antt) checks both ranges before writing, even for an empty copy. Tests reject a stale pointer after shrinkage, a one-byte error in the new size and a copy that loses the byte at offset 24. All three still produce exit 42 in WasmEdge.

### Checking memory32 capacity refusals

The [capacity example](../../../../tests/wasm/replay_capacity.rt) requests one byte above the runtime limit of 4,294,901,760 bytes, then 4 GiB. Both calls return null. The command exits with 42 when it observes both failures.

```sh
./wasm.sh verify-mir tests/wasm/replay_capacity.rt build/capacity.wasm --stack-size 512 \
  --expect 42 --refused-map 4294901761 --refused-map 4294967296 --fuel 116
./wasm.sh recheck-mir tests/wasm/replay_capacity.rt build/capacity.wasm --stack-size 512 \
  --expect 42 --refused-map 4294901761 --refused-map 4294967296 --fuel 116
```

Supply one `--refused-map` for each refusal in execution order, using the original byte count. The report stores these counts in `refused_map_bytes`. This form supports direct exit replay, including requests loaded from statics. It expects zero host growth unless you also supply `--growth-bytes`. Each oversized request must return zero and each positive request within the runtime limit must succeed. Call summaries, stack overflow and divergence remain outside this rule.

- [Refusal.antt](src/Refusal.antt) observes the Wasm machine independently of MIR replay. It reads the operand at the named allocator call and waits for an explicit return at that depth. A nested return cannot supply the result. Losing the frame or ending with a pending request fails the check. [Loaded.antt](reference/src/Loaded.antt) checks the function name and signature at this index, file encoding, initial memory and compiler declarations.
- [ReplayMir.antt](src/ReplayMir.antt) runs with a policy that permits nonempty histories. The MIR world must produce exactly the same sequence of `map_refused` events. The silent policy remains mandatory for the silent divergence proof.
- Refusals enter the observable ledger on return, at steps 37 and 74 in this example. [The MIR budget](../../refinement/behavior/src/Budget.antt) rounds sizes to 4 KiB pages and excludes requests outside its address limit. The raw counts are checked before rounding. No host memory growth is requested on this path. These counts describe guest allocator refusals and make no claim about host exhaustion.
- `Refusal.Refines` derives a fair MIR explanation for every nondecreasing unbounded sampling of the Wasm behavior. Each running snapshot must agree on the exact refusal history. Tests reject a missing event, reversed order and a changed size with identical rounding.

### Checking host growth against MIR usage

[The mixed example](../../../../tests/wasm/replay_growth.rt) requests one whole host page between two refusals. It checks the address and releases the mapping. The host retains the added page.

```sh
./wasm.sh verify-mir tests/wasm/replay_growth.rt build/growth.wasm --stack-size 512 \
  --expect 42 --refused-map 4294901761 --refused-map 4294967296 --growth-bytes 65536 --fuel 1215
./wasm.sh recheck-mir tests/wasm/replay_growth.rt build/growth.wasm --stack-size 512 \
  --expect 42 --refused-map 4294901761 --refused-map 4294967296 --growth-bytes 65536 --fuel 1215
```

| Wasm step | Observed event | Cumulative bytes requested | Refusals |
|---:|---|---:|---:|
| 37 | First oversized request returns zero | 0 | 1 |
| 382 | `memory.grow` requests one page | 65,536 | 1 |
| 1,173 | Second oversized request returns zero | 65,536 | 2 |
| 1,215 | Exit 42 | 65,536 | 2 |

AnTT checks the complete list of indices named `wasi::pages::map` and `wasi::pages::remap` against the encoded file. Each name may be absent or identify one function with the expected signature. A module with neither helper can prove `--growth-bytes 0` under either budget. Any `memory.grow` outside a tracked request still fails the check.

The report records `memory_grow_bytes`, the sum of the actual page operands times 65,536. A growth request counts when the instruction runs, even if it fails. The meter rejects growth outside a pending in-range allocator call. It observes no host unmaps or new threads. The proof still assumes sufficient host resources up to the memory32 limit.

[The remap example](../../../../tests/wasm/replay_extend.rt) extends a 65,536-byte allocation by one byte, releases the new mapping and exits with 42 after 2,126 steps. The first page is requested at step 345. A second page is requested inside `wasi::pages::remap` at step 1,191. Use `--stack-size 512 --expect 42 --growth-bytes 131072 --fuel 2126` to check both requests. The checker verifies the names and signatures of both allocator functions against the encoded file. When a remap calls map internally to relocate a block, growth still counts against the outer operation. A null remap leaves the prior block live and adds no map refusal.

[Timeline.antt](src/Timeline.antt) constructs a clock from actual MIR scheduling steps. It proves that accumulating requests from the front of a finite schedule gives the same usage as [the shared budget](../../refinement/behavior/src/Budget.antt). Each Wasm instruction may spend time at the current MIR state. Each MIR batch advances the clock by its actual turns. The final MIR return waits until the exit instruction. At every running snapshot the requested bytes must fit the previous allowance plus the current awake thread's pending request. A refused map adds no allowance for later growth.

The default `--growth-budget mir` uses the shared `Allows` relation unchanged. [A 4 KiB mapping](../../../../tests/wasm/replay_pages.rt) returns 42 in all three WasmEdge modes and satisfies the memory relation. The runtime requests a full 64 KiB page. With `--growth-bytes 65536` the independent meter agrees, but the proof of `audited` fails because only 4 KiB is available at that point.

### Allowing whole Wasm pages

Use the Wasm-specific budget to verify the same mapping with an explicit allowance for the difference in page sizes.

```sh
./wasm.sh verify-mir tests/wasm/replay_pages.rt build/pages.wasm --stack-size 512 \
  --expect 42 --fuel 964 --growth-bytes 65536 --growth-budget wasm
./wasm.sh recheck-mir tests/wasm/replay_pages.rt build/pages.wasm --stack-size 512 \
  --expect 42 --fuel 964 --growth-bytes 65536 --growth-budget wasm
```

[PageBudget.antt](src/PageBudget.antt) proves two bounds on the actual cumulative requests at every running snapshot of the same fair MIR run. If the current MIR allowance is `B` bytes, the host may request at most `ceil(B / 65536) * 65536` bytes and at most `B + 61440` bytes. The rounding applies once to the cumulative allowance. Further calls cannot accumulate additional rounding allowances.

The proof uses `PageExplanation` for this policy. For each nonzero cumulative request it charges the minimum whole number of 4 KiB guest pages that would fund the host pages. Zero costs zero. The charge is sufficient and necessary for a whole guest-page allowance. All other resource counters, refusals and exit observations keep their original meaning. The report records the selected `growth_budget` alongside the raw `memory_grow_bytes`. A certificate for `wasm` does not establish the stricter `mir` bound.

Changing the runtime's page conversion to request two pages for this 4 KiB mapping still gives exit 42. Even with the correct total of 131,072 bytes supplied to the meter, the Wasm budget rejects that execution.

### Splitting the memory checks

[The full-page example](../../../../tests/wasm/replay_fullpage.rt) writes 41 to the last byte of a 64 KiB mapping and returns 42 from the first byte. It exits after 932 instructions with a 512-byte stack.

```sh
./wasm.sh verify-mir tests/wasm/replay_fullpage.rt build/fullpage.wasm --stack-size 512 \
  --expect 42 --growth-bytes 65536 --fuel 932
```

Repeated checks of a live page can exceed the work limit of one AnTT simplification. [ReplayRange.antt](src/ReplayRange.antt) proves that a list of separate checks implies the original `replay_with` equation. Every pass uses the same placements, scheduling policy, fuel and Wasm image. A memory check may reject a move. It cannot change the next state or select a different path.

For positive `--growth-bytes`, the checker splits each block at offsets 16,384, 32,768 and 49,152. Each pass checks the full address bounds and the live bytes of its interval. The last pass extends through the end of the block, whatever its size. Large blocks and long executions can still exceed the proof budget. Changing the unread byte at offset 65,535 preserves the exit and growth totals in all WasmEdge modes but fails the last pass.

### Counted loops and a complete function call

[Countdown.antt](src/Countdown.antt) proves a loop rule by induction on the `u32` local read by a nonzero guard. Supply an invariant, show that the guard's boolean assignment preserves it and prove that the body reestablishes it with the counter decreased by one. The body has a fixed step count and must make MIR scheduling progress. The zero case exits after the guard and break. It extends an incoming MIR move without adding an artificial pause.

[Count.antt](src/Count.antt) applies the rule to `loops::count`. Its invariant tracks the counter, the accumulator, their agreement with Wasm locals and the saved stack pointer. Both arms preserve the counter. The positive guard makes wrapping subtraction by one an exact predecessor. Each iteration takes 34 Wasm model steps, comprising 5 for the outer test, 16 for the conditional and its selected helper, 10 for the decrement and 3 for the back-edge.

[CountCall.antt](src/CountCall.antt) starts at the caller's `call` instruction. For every `u32` input `n`, the model returns to the caller in `34 * n + 29` steps. The fixed cost covers 14 steps through initialization, 2 to open the block and loop, 6 for the last test and break, and 7 for the epilogue. A matching MIR `Move` resumes the caller with the same value. The Wasm caller recovers its operand stack with that value on top, and the original globals and memory are restored. The theorem requires one awake MIR thread and at least 16 bytes of guest stack at the call.

### From packed MIR to the call theorem

The [machine test](../../../../tests/wasm/machine.py) passes `--project-mir main` to an ordinary build. This reaches `main`, `count` and its three wrapping helpers. The [compiler](../../../cli/wasm/src/projection.rt) walks statically resolved calls from that root in the same MIR units it passes to codegen. It prints one JSON array per function with its 64-bit item ID and the bytes of `encoding::to_payload` for its `PackedFunction`. The option adds no export. The test compares the resulting module byte for byte with a second build without the option.

[Packed.antt](src/Packed.antt) decodes these bytes into the function table used by the MIR machine. The test proposes the three helper IDs in discovery order. AnTT checks every lookup, including the IDs embedded in the calls, the entry, type terms, parameters, result, all local types and the complete nested bodies. The injective layout for `count` maps MIR local 0 to Wasm local 0, return local 1 to slot 7 and locals 2 through 7 to slots 1 through 6. The unused scratch locals remain uninitialized. Wasm slot 8 holds the saved stack pointer.

After the function rows, the projection prints [named types](#checking-named-type-layouts) as `["type", id, payload]`, [trait implementations](#resolving-static-trait-methods) as `["impl", id, payload]`, [thread locals](#looking-up-thread-local-storage) as `["thread_local", id, payload, address, size]` and [statics](#following-pointers-between-statics) as `["static", id, payload, address, size]`. A static or thread local that codegen never placed has only the first three fields. The reader also accepts earlier rows with an address alone. Addresses propose memory32 placements. Sizes guide proof splitting and can propose a block header. Both are separate from the packed declarations.

The projection visits at most 1024 concrete function instances and includes up to 512 distinct functions, 64 named types, 32 impls, 32 thread locals and 32 statics. Each payload can use up to 4096 bytes. A generic declaration appears once regardless of how many instances codegen emits. The decoder accepts direct and method calls with known generic arguments, calls through Rattle function pointers, `Entry::Start` and up to 16 nested body levels including the outermost body. It reads type, named, array, const, impl, part and apply terms. Unsupported tags, malformed lengths and trailing bytes fail the lookup.

The scalar fragment includes strict and wrapping arithmetic, `repeat`, `size_of`, `align_of`, address operations and the three page operations. For `store`, `address_of` and `load`, the decoder applies each `Field`, `Element`, `Further` or `Unaligned` projection in order. Decoding a place still requires the MIR machine to resolve its type and validate the access.

### Checking against the compiler's MIR semantics

[RattleWasmReference](reference/src/Lib.antt) reads the same bytes with the compiler's [`read_all`](../../../encoding/specs/File.antt) and [`PackedFunction` format](../../../mir/specs/Formats/PackedPackedFunction.antt). For every row, `Aligned` requires a successful parse and equality of the scalar decoder's result with the compiler's [`function_of`](../../../mir/specs/Items.antt) applied to that item. If both decoders reject a row, the proof fails. The `payload` lemma relates this check to the postcondition of [`encoding::to_payload`](../../../encoding/src/file.rt).

For any table satisfying `Aligned`, induction proves that every function lookup agrees, including a lookup of a missing ID. The resulting equality of MIR sources transports the simulation, progress bound and all successful exits to the compiler's interpretation of the table. The certificate retains the equality with the entire Wasm file. AnTT checks each concrete table independently. Agreement on arbitrary input bytes remains open.

[The reference checker setup](../../../cli/wasm/mir_reference.py) uses the [native recheck script](../../../../bootstrap/recheck/claim.sh) to stage the compiler specs and their [type declarations](../../../../bootstrap/recheck/README.md#what-is-trusted) in a private directory. We trust those declarations, the selection and extraction of packed items, and the closed program context in [`Mir.command`](src/Mir.antt). The proof job accepts an `Element` projection and a generic declaration. It rejects a truncated row, trailing data and an unsupported `u128` result. Integration also changes the meaning of `<` in a private copy of the compiler specs. The scalar execution still succeeds, but the correspondence proof must fail and block the certificate.

### Extending the MIR function table

Every execution replay certificate includes `linkable`, a theorem about larger MIR programs. [Extension.antt](src/Extension.antt) requires the same declarations, the same statics in the same order and the same function at every ID defined by the projection. Additional functions may occupy other IDs. The larger program may supply platform and foreign definitions. The entry invocation and runtime configuration are fixed.

1. `path` recovers a finite simulation path from the successful exit and its simulation invariant. A delay past the exit is harmless because stopped states are absorbing.
2. A call to an absent function in the closed projection can only reserve a frame and fault, or fail the reservation. Neither outcome leads to a successful return. Induction backwards from the exit rules out both and transfers every MIR move, including calls, to the larger program.
3. `linked_memory` proves that both passes of the MIR loader produce the same result at the same placements. This includes nested initializers, repeated fields and references to other statics. `extend` reconstructs the simulation at the original entry and fuel. `Linkable` gives the full observation theorem for every permitted sampling of that execution.

To apply the theorem, `Covers` and `includes` reduce the function lookup condition to one equality per projected row. The [integration test](../../../../tests/wasm/machine.py) adds a definition at a fresh ID to the [indirect-call example](../../../../tests/wasm/replay_indirect.rt) and checks the observation against the compiler's interpretation of the larger table. Giving the extra definition the entry ID shadows `main` and fails the row check even though the original certificate and Wasm bytes are unchanged. The [static example](../../../../tests/wasm/replay_static.rt) also accepts an extra function and rejects removal of its static declarations.

The same transfer covers the other replay outcomes.

- **Stack refusal.** A missing definition can be the last call before overflow. [Transport.antt](src/Transport.antt) proves that a replacement starts with the same frame reservation. The continuation may differ. If the reservation had been granted, the old continuation would have faulted, so only a refusal can follow on this path. The proof keeps the guard, live memory, time of the trap and exclusion of every successful exit. [ExtensionCheck.antt](src/ExtensionCheck.antt) links a returning definition into an empty function table when the first frame is refused.
- **Silent divergence.** A missing definition can make at most two further scheduled turns after entry. The productive invariant supplies three consecutive nonempty batches at every point. This rules out such a call even for a nonperiodic simulation. The transferred batches preserve missed writes, so the fair execution argument still applies.
- **Growth and map refusal.** [Timeline.Plan](src/Timeline.antt) retains the scheduled batches, pauses, credit bounds and final trace. `Extension.metered` transfers this derivation and the memory path independently. `Metered` preserves the selected exact or whole-page allowance for every sampling. Switching the allowance after linking fails the observation check.

The general theorems `returning`, `refused`, `infinite` and `metered` also accept programs with external definitions via `Compatible`. Every existing system call must keep its implementation. Where a function lacks a MIR definition and has a foreign implementation, the larger program must keep that foreign implementation and leave the MIR ID vacant. An ID with the standard faulting fallback can be filled freely. The CLI starts from a closed projection, so these conditions follow directly from `Contains`.

The report sets `function_extensions_checked` for all replay certificates, including recursive summaries and commands with statics.

### Checking the application unit

Add `--check-unit` to any replay outcome to include the application’s original codegen payload in the certificate. Parsing the whole unit can cost more than checking the reachable functions alone.

```sh
./wasm.sh verify-mir tests/wasm/replay_static.rt build/static.wasm --stack-size 512 --expect 42 --check-unit
./wasm.sh recheck-mir tests/wasm/replay_static.rt build/static.wasm --stack-size 512 --expect 42 --check-unit
```

[Application.antt](reference/src/Application.antt) parses the unit and the list of foreign names using the compiler's formats. `read_file` checks the payload checksum and rejects trailing data. The driver selects the application file and skips the header, versions and depth limit checked by the compiler. AnTT checks distinct function IDs and requires the projected entry ID to have the expected `crate::main` name in the unit.

The unit’s functions take precedence over the projection. The proof checks every projected lookup against this combined table. `application_observation` then transfers the full observation, including the selected memory budget, and the report sets `application_functions_checked`. A different function body can invalidate the proof even if both commands return the same byte.

Imported functions still use their projected definitions. The unit parser reads all declarations, but the observation uses the projection’s type, impl, thread-local and static declarations. This check alone does not establish a link of every dependency or verify source contracts.

### Linking local MIR units

`--link-units` includes the checks from `--check-unit`. It also checks the application and all dependencies freshly compiled by `wasm.sh` in dependency order. The report lists these files in `linked_mir_units`. Prebuilt libraries such as `core` and `wasi` are outside this list. Each projected function and declaration must be defined in the local units. Use a self-contained `FOLDER:NAME` target. A standalone `.rt` file normally brings in a default allocator that needs library definitions.

[Native.antt](reference/src/Native.antt) parses the checksummed units and links the compiler’s [`code_of`](../../codegen/specs/Program.antt) results. The driver proposes all local declarations in that order. AnTT checks them against both the packed declaration format and the linked program. The native lookup supplies types, impls and thread locals. The native ordering of statics fixes their MIR block IDs. Wasm addresses still come from placement hints keyed by ID. The loader, disjointness and initial byte checks use the resulting memory from the beginning of replay. `linked_declarations` includes declarations outside the projection.

The native linker specification imports the x86 and Linux models. On a clean checkout, `--link-units` and `--prove-total` generate `build/x86-model` and `build/call-table` from `../x86-model` (or `X86_MODEL`) with the bootstrap's lock checks. The verifier checks the model against [model.lock](../../refinement/model/source/model.lock) before reuse.

`native_observation` checks the same execution against this link for exit, stack refusal, silent divergence and metered growth. `native_inherits` accepts a native `IsVerified` proof for those exact crates and entry under the bare loader. This step is conditional. The [tests](../../../../tests/wasm/machine.py) cover multiple statics in a different discovery order, an extra impl outside the projection, a loop reading a static, an overflowing recursive call and a page mapping.

### Inheriting a verified MIR contract

Each execution replay certificate also includes `inherits` and sets `conditional_contract_transfer_checked`. [Contract.antt](src/Contract.antt) fixes the entry ID, the absence of loader inputs and the observed Wasm behavior. Given a larger MIR program satisfying `Contains` and a proof of [`IsCorrect`](../../../../logic/guarantees/src/Guarantee.antt) for its `main`, every nondecreasing, unbounded sampling keeps these properties.

- No sample shows a crash. Every sample satisfies `always` on its visible system calls.
- Every exit satisfies `ensures` for its status and visible calls. MIR returns supply a byte directly. An explicit platform exit hides the final request and uses its argument modulo 256. A stack refusal has no return postcondition. A panic requires `may_panic`.
- A claim of totality rules out a run whose samples are all running or deadlocked. [Silence.antt](src/Silence.antt) proves that a running sample with no visible calls cannot hide a completed call in earlier MIR steps. Unbounded sampling covers every MIR step, so the fair run meets the claim's assumptions on completed calls. This applies to silent divergence as well as terminating commands.

Exact and whole-page budgets have identical statuses and call traces. Map refusals remain visible in the resource ledger. The theorem covers the current silent observations. It does not derive an operation limit for a general WASI runtime.

`Contract.verified` takes the native [`IsVerified`](../../../../logic/guarantees/src/Verified.antt) theorem for crates linked with a bare loader. The projected declarations use the native linker's `any_trait_id`. Applying this to a particular source build still requires matching its definitions, declarations, ordered statics and entry. The CLI does not consume an arbitrary source verdict and keeps `source_contracts_checked` false.

The native Linux loader adds argument and environment statics and installs a syscall table. For a pure route, [PureLoader.antt](src/PureLoader.antt) also supports arbitrary loaders. It constructs a successful MIR run from the verified input's initial state. Each call uses the same function definition. The route makes no memory or host requests, so it works for any initial memory. The native verdict on this run supplies the input's invariant and postcondition. The Wasm proof supplies safety, progress, absence of panic and agreement on the returned byte and empty trace.

### Proving a total contract for linked MIR

```sh
./wasm.sh verify-mir tests/prover/claims/total:total build/total.wasm --expect 3 --prove-total 3 --fuel 40
./wasm.sh recheck-mir tests/prover/claims/total:total build/total.wasm --expect 3 --prove-total 3 --fuel 40
```

`--expect` states the observed Wasm exit. `--prove-total BYTE` independently proves a fixed contract for the linked MIR. The program performs no system calls, never panics, terminates under fair scheduling and returns that byte on success. A stack or table reservation may fail. For example, `--overflow --prove-total 42` requires both a Wasm guard refusal and a proof that a successful MIR return would be 42. A silent infinite execution contradicts totality.

This option includes `--link-units`. [Native.antt](reference/src/Native.antt) proposes signatures with type parameters and makes earlier headers available to later crates. The native checker verifies all bodies and header agreement, including definitions outside the observed path.

[PureRun.antt](src/PureRun.antt) computes a route through calls, frame and table reservations, loop iterations and returns. Each step uses the actual denotation and caller continuation. A loop step has one legal choice. The evaluator rejects unresolved choices, memory and host requests, suspended subtrees and exhausted fuel. `--fuel` bounds this search separately from the Wasm replay.

[Pure.antt](src/Pure.antt) checks every possible MIR scheduling step against the remaining route. A pause preserves the rank, each scheduled step decreases it and a refused reservation ends the run. Fairness rules out endless pauses. This gives native `IsVerified` under the bare loader. `kept` transfers that proof to every allowed sampling of the checked module.

### Proving the Linux loader contract

The same `--prove-total` certificate proves `IsVerified` with the native compiler's Linux syscall table and [Linux loader](../../../../logic/linux/inputs/src/Inputs.antt). The program must have no statics of its own. Linux adds three read-only arrays even for an empty argument list and environment.

1. [InputArray.antt](src/InputArray.antt) and [InputImage.antt](src/InputImage.antt) check every byte, pointer and bound against MIR's constant evaluator and array encoder. Each string ends in NUL. Each pointer vector ends in a null pointer. The six bounds include one-past-the-end addresses.
2. [InputPlace.antt](src/InputPlace.antt) constructs a successful placement in the x86-64 MIR address space for **every** input satisfying `are_possible`. The string bytes occupy less than 2³¹ bytes, the pointers less than 2³⁵ bytes and the bounds 48 bytes. Wasm never needs to allocate these arrays for a pure route.
3. [InputLoad.antt](src/InputLoad.antt) checks **all** placements. An impossible placement cannot start the program. A successful first pass supplies bounds for the second pass, ruling out undefined behavior during initialization. [StaticStart.antt](src/StaticStart.antt) proves that none of the loaded blocks can trigger thread-local cleanup on return.
4. [PureLinux.antt](src/PureLinux.antt) applies the scheduling proof to every allowed input. `Pure.Holds` supports input-dependent invariants and postconditions when they hold on the empty trace and the computed return value, with no builtin limit. The CLI proves `NoIo`, no panic, totality and the specified return byte. This has the form of the [total entry's claim](../../../../tests/prover/claims/total/proofs/Lib.antt).

[PureTrace.antt](src/PureTrace.antt) lifts a fair MIR run to the same entry with the Linux input arrays. The proof first links the replay with the native syscall table. It then replaces the running world's memory, preserving the active thread, continuation, pauses, reservation failures, trace and observation clock. The route has no memory effects or outstanding writes. Each step preserves the resource charges and each snapshot keeps the bounds on new requests and refusals. For whole-page metering the same witness supplies the ceiling on actual host requests.

`linux_observation` therefore gives `Observation.Refines` or the selected `Refusal.Refines` for every input satisfying `are_possible`. The report sets `linux_mir_execution_checked`. This is a relation between one Wasm execution and the possible MIR launches of a program that never reads its input. It makes no claim about how WASI marshals arguments.

`linux_kept` applies the native verdict and the Linux observation to every sampling of the Wasm behavior for every valid Linux input. The report sets `linux_mir_contract_checked`. The more general `linux_inherits` accepts a separate Linux `IsVerified` verdict for these crates and entry and transfers its claim. The report sets `conditional_linux_contract_transfer_checked` for that theorem.

The report sets `application_contract_checked` and records `total_return`. The checker derives both contracts from MIR. It does not read the source prover's verdict, so `source_contracts_checked` stays false.

The [integration test](../../../../tests/wasm/machine.py) checks a two-crate loop with a generic call and recursion. It instantiates the Linux theorem with an empty argument, a high byte and an environment variable, then rejects an embedded NUL. WasmEdge also runs the module with arguments and an environment variable. Changing a dependency to return the same byte by a different path invalidates the link. A second check rejects a false return contract even when the Wasm run ends at a stack guard.

### Resolving generic calls and raw pointers

[Instances.antt](src/Instances.antt) constructs the expected call targets from the packed bodies. Starting at `main`, it instantiates the caller's environment and uses MIR's `read_callee` to resolve the arguments of each direct call. It visits the emitted branches, assigns each new instance a number on discovery and expands the most recently discovered pending body first, following the [compiler](../src/generator.rt). It also reserves indices for page operations and follows calls in their emitted bodies to account for private runtime helpers. A gap in that numbering fails the lookup.

The `exact` and `unique` lemmas show that a successful check fixes the full callee at an index, including its type, const and witness arguments. Replay separately checks its Wasm signature, operand values, execution and return. A witness can pass through a direct call such as `read<T: Copy>`. A statically known witness can also select a method.

```sh
./wasm.sh verify-mir tests/wasm/replay_generic.rt build/generic.wasm --stack-size 512 --expect 42 --fuel 109
./wasm.sh verify-mir tests/wasm/replay_mapped_ptr.rt build/mapped.wasm --stack-size 512 \
  --expect 42 --fuel 1348 --growth-bytes 65536 --growth-budget wasm
```

| Program | What the check distinguishes even when WasmEdge returns 42 | Steps |
|---|---|---:|
| [Three declarations, six guest instances](../../../../tests/wasm/replay_generic.rt) | `identity<u8>` and `identity<u32>` have identical Wasm bodies and signatures | 109 |
| [Generic pointer arithmetic](../../../../tests/wasm/replay_pointer.rt) | Both `add<u32>` helpers must use a four-byte stride even when the writer and reader make the same mistake | 132 |
| [Mapped byte](../../../../tests/wasm/replay_mapped_ptr.rt) | The const pointer helper at index 16 and the mutable helper at index 4 return the same address | 1,348 |
| [Pointer from an integer](../../../../tests/wasm/replay_exposed.rt) | `addr` and `expose_provenance` give the same number, but only the latter exposes the live block for the cast back | 92 |
| [Unaligned word](../../../../tests/wasm/replay_unaligned.rt) | The four-byte load at offset one requires explicit permission for unaligned access in MIR | 136 |

### Resolving static trait methods

The [projection](../../../cli/wasm/src/projection.rt) visits each function with its concrete generic arguments. For a method call it uses the compiler's layout environment to find the impl and the next function. When a `Part` term can inspect a witness, the projection also follows impl references through the reachable declarations. The report counts distinct impls in `projected_impls`.

[Loaded.antt](reference/src/Loaded.antt) requires the impl rows to decode to the compiler's `impl_of` on the same bytes. The MIR machine and [instance discovery](src/Instances.antt) both use these declarations. MIR's `read_callee` checks the trait ID and method index, instantiates the impl and prepends the method's own arguments to those supplied at the call site. Replay then checks every guest call against the concrete instance at the Wasm index. Calling through a pointer and dynamic dispatch through `dyn` remain open.

```sh
./wasm.sh verify-mir tests/wasm/replay_dispatch.rt build/dispatch.wasm --stack-size 512 --expect 42 --fuel 87
```

| Program | What the proof checks | Steps |
|---|---|---:|
| [Two implementations](../../../../tests/wasm/replay_dispatch.rt) | Both methods return 21. Redirecting the first call to the second still returns 42 and fails verification. | 87 |
| [Receiver](../../../../tests/wasm/replay_method.rt) | The impl must belong to the trait named by the caller. | 73 |
| [Generic method](../../../../tests/wasm/replay_generic_method.rt) | Slot 1 combines the impl's `u32` and the caller's `u64`. | 97 |
| [Associated type](../../../../tests/wasm/replay_associated.rt) | `size_of` reads an associated type without calling a method. | 67 |
| [Supertrait](../../../../tests/wasm/replay_supertrait.rt) | The method needs both the supplied witness and the supertrait it selects. | 59 |

### Taking a function address

```sh
./wasm.sh verify-mir tests/wasm/replay_function.rt build/function.wasm --stack-size 512 --expect 42 --fuel 118
./wasm.sh recheck-mir tests/wasm/replay_function.rt build/function.wasm --stack-size 512 --expect 42 --fuel 118
```

[Projection](../../../cli/wasm/src/projection.rt) follows the targets of `FunctionPointer` assignments as well as direct calls. [Instances.antt](src/Instances.antt) allocates an instance once per concrete target. Taking its address also assigns it a slot in first-use order. [File.antt](src/File.antt) uses that order to encode the fixed table size and the active element segment starting at slot one. Slot zero is null. The check covers the entire module, including functions outside the executed branch.

MIR allows a function pointer to have any nonzero address. [ReplayEvent.antt](src/ReplayEvent.antt) uses a nonzero `i64.const` to propose the corresponding finite choice. At a call or return, a scalar function pointer must have an origin naming the concrete callee at that slot. The ABI check also compares the address to the Wasm operand.

| Program | Check | Wasm steps |
| --- | --- | ---: |
| [Repeated addresses](../../../../tests/wasm/replay_function.rt) | Pass slots 1, 2 and 1 to a direct callee that ignores them. The second target also has a direct call. | 118 |
| [Inactive branch](../../../../tests/wasm/replay_cold_function.rt) | Take an address only in the arm skipped by the static flag. | 50 |

Both exit 42. Swapping the element entries, changing a pointer argument to the other valid slot, or changing the unused element still gives 42 in all three WasmEdge modes. AnTT rejects the argument during replay and both element changes during file reconstruction.

### Calling through a function pointer

```sh
./wasm.sh verify-mir tests/wasm/replay_indirect_mem.rt build/indirect.wasm --stack-size 512 --expect 42 --fuel 123
./wasm.sh recheck-mir tests/wasm/replay_indirect_mem.rt build/indirect.wasm --stack-size 512 --expect 42 --fuel 123
```

[File.table_agrees](src/File.antt) proves that a successfully reconstructed file carries exactly the active entries derived from MIR. The machine and encoder share that immutable table and the ordering of signatures in the type section. [Link.selected](src/Link.antt) proves that successful dispatch selects the actual entry at the operand index and that the requested and actual parameter and result types agree.

The machine pops the selector before passing the arguments. [Simulation.indirect_path](src/Simulation.antt) lifts a direct-call simulation path to a call through the table with the same MIR move and delay. Replay separately checks the concrete function instance selected by MIR, its arguments and its return, including any result slot. Indirect calls are synchronization points. An empty function can reserve its MIR frame in the same turn as the call.

| Program | Check | Wasm steps |
|---|---|---:|
| [Same signature](../../../../tests/wasm/replay_indirect.rt) | Call two different functions with identical bodies. Forcing both calls to slot 1 preserves exit 42 but fails replay. | 107 |
| [Stack slot](../../../../tests/wasm/replay_indirect_mem.rt) | Load and invoke a pointer, overwrite its slot, then load and invoke the new target. | 123 |
| [Empty callee](../../../../tests/wasm/replay_indirect_empty.rt) | Invoke a function whose first instruction is a return. A second table entry takes an argument. | 61 |

Changing the empty callee's selector to zero, the incompatible second slot or the out-of-bounds third slot traps on step 29 in the machine. All three WasmEdge modes report the corresponding trap. These checks cover machine behavior only. An invalid table dispatch cannot justify a MIR stack refusal. C function pointers, mutable tables and dynamic trait dispatch remain outside this rule.

### Following a switch

[Packed.antt](src/Packed.antt) decodes `VariantOf`, `VariantAt`, the ordered key lists of each `Switch` arm and its fallback body. The compiler reference parser checks the same tagged u128 keys and nested bodies. A compiler-generated `Unreachable` remains a MIR fault if selected. The MIR machine reads its own operand and chooses the first matching arm.

[Instance discovery](src/Instances.antt) follows calls in all arms of a dynamic switch. When the [compiler](../src/statements.rt) folds a constant choice it emits only the selected branch. To preserve the Wasm function indices, discovery follows literal values, copies, supported unsigned comparisons and layout constants from earlier single assignments in the enclosing sequence. It counts writes across the whole function. Arguments and locals with multiple writers stay dynamic. A missing or mismatched call target fails replay.

[Machine.antt](src/Machine.antt) implements `select` and `br_table`. The latter pops the i32 selector, looks up the branch depth or its default, then takes the same structured jump as `br`. The encoder includes the ordered depths and the default in the checked file.

| Program | Control flow | Steps |
|---|---|---:|
| [Returned option](../../../../tests/wasm/replay_opt.rt) | Read the variant after a generic call | 69 |
| [Borrowed option](../../../../tests/wasm/replay_option_at.rt) | Read the tag in memory, then the payload | 75 |
| [Optional pointer](../../../../tests/wasm/replay_niche.rt) | Distinguish a null niche and a live borrow with `select` | 106 |
| [Dense switch](../../../../tests/wasm/replay_dense.rt) | Shared keys, a hole, the default and a call inside a selected arm | 164 |
| [Wide keys](../../../../tests/wasm/replay_dense64.rt) | Reject an out-of-range key before narrowing the index to i32 | 92 |
| [Constant switch](../../../../tests/wasm/replay_fold.rt) | Skip earlier arms when assigning the selected function its index | 41 |
| [Constant comparison](../../../../tests/wasm/replay_foldcmp.rt) | Follow the emitted branch after folding equality | 41 |
| [Mutable selector](../../../../tests/wasm/replay_reassigned.rt) | A conditional reassignment keeps both calls in the image | 83 |

The dense switch test redirects key 13 to the default. Both arms return 42. Every WasmEdge mode still exits 42, while replay detects the missing call.

### Checking integer operations

[Scalar.antt](src/Scalar.antt) relates MIR's leading zeros, trailing zeros, population count and wrapping unsigned right shift to individual Wasm steps for arbitrary operands at both widths. Each rule preserves the rest of the operand stack and the surrounding frames. [Machine.antt](src/Machine.antt) treats a zero divisor as a trap. An arithmetic trap cannot justify a stack overflow certificate.

Saturating multiplication on `u64` and `usize` can reserve a widening helper even in a branch the program never takes. [Instances.antt](src/Instances.antt) reserves that function and follows the calls in its body. At runtime [ReplayEvent.antt](src/ReplayEvent.antt) checks the helper's signature, records the full product of its operands and waits for its return at the original call depth. It permits nested calls to private helpers with the same signature and rejects memory accesses. The two words must equal the quotient and remainder modulo 2⁶⁴. Both stack globals must be restored.

Given that check, [Product.saturating_product](src/Product.antt) proves that the helper return and the wrapper's following twelve instructions deliver MIR's saturated result to any caller. The helper body itself is checked by executing it for the concrete arguments. The test changes each word separately on an overflowing product. Both changes leave the final exit at 42 in all three WasmEdge modes. AnTT rejects each at the helper return.

The [integration tests](../../../../tests/wasm/machine.py) pin the first exit step on ordinary builds. Replacing the MIR operation `x | 4` by `x & 4` leaves a valid packed function. Its result disagrees with the unchanged Wasm file and replay fails.

| Program | Operation | Steps |
|---|---|---:|
| [u32](../../../../tests/wasm/replay_bits32.rt) and [u64](../../../../tests/wasm/replay_bits64.rt) | Division, remainder, ordering, bitwise operations and shifts by an i32 | 128 and 130 |
| [Bit counts](../../../../tests/wasm/replay_zeros.rt) | Count both ends of zero and a single set bit | 144 |
| [Rotations](../../../../tests/wasm/replay_rotate.rt) | Move the high bit across the word boundary with amounts beyond the width | 121 |
| [Casts](../../../../tests/wasm/replay_casts.rt) | Widen u8 and u32 to u64 | 60 |
| [Full-width shifts](../../../../tests/wasm/replay_boundary.rt) | Mask the shift amount and complement a word | 105 |
| [Signed argument](../../../../tests/wasm/replay_signed_arg.rt) | Preserve the i32 representation of −42 across a call and return | 51 |
| [Saturating multiplication](../../../../tests/wasm/replay_saturating.rt) | Saturate an overflowing u64 product and then compute 6 × 7 | 377 |

### Checking a compiled stack slot

The [machine test](../../../../tests/wasm/machine.py) compiles this entry with and without `--project-mir main`. Both builds must emit identical Wasm. AnTT checks the complete file against [the three-signature command encoding](src/Module.antt) and the packed entry against the compiler's MIR semantics.

```rattle
fn main() -> u8 {
    let mut slot = 7u8;
    let ptr = &mut slot;
    *ptr = 42;
    *ptr
}
```

[SlotMir.antt](src/SlotMir.antt) proves the sequence of requests from the entry's denotation for any pair of `u8` literals. [Slot.antt](src/Slot.antt) starts the MIR machine and launches Wasm at `_start`. The two frames for `main` and WASI `finish` reuse the same space. The proof requires `16 ≤ stack` and `1024 + stack < 2^32`.

| Wasm model steps | What the simulation checks |
| --- | --- |
| 14 | Call and reserve the frame. Allocate one uninitialized MIR byte at the frame base, `1024 + stack - 16`, and prepare the first store. |
| 3 | Store the initializer and prepare the second store. The mutable reference retains the same live MIR block and Wasm local 0 supplies its address. |
| 2 | Overwrite the byte through the reference and push the address for the load. |
| 1 | Load the byte and pass the MIR load result to the continuation. |
| 6 | Free the MIR block, restore the Wasm stack pointer and return the loaded byte. |
| At most 23 | Complete the WASI exit and match a fair MIR run with that status and an empty trace. |

Each MIR memory operation passes the history check. The certificate proves progress within 49 steps and explains every successful exit. With less than 16 bytes, a separate Wasm proof reaches the guard trap in eight steps. The test checks the minimum stack, two memory pages and a trap with a would-be return value of 134. It also pairs MIR and Wasm from builds with different initializers. Both builds return 42, yet both mismatches must be rejected.

[StackFrame.antt](src/StackFrame.antt) supplies the common entry, first allocation, final release and execution proof for the stack examples. These commands share the indices and signatures of `proc_exit`, `main` and `finish`. Additional helpers precede `_start`. The tests generate certificates locally.

### Checking two live stack slots

The [machine test](../../../../tests/wasm/machine.py) also builds this entry through ordinary codegen. Both locals stay live through the last load.

```rattle
fn main() -> u8 {
    let mut tag = 42u8;
    let t = &mut tag;
    let mut slot = 7u32;
    let p = &mut slot;
    *p = 0x89abcdef;
    let value = *p;
    let result = *t;
    if value == 0x89abcdef { result } else { 0 }
}
```

[PairMir.antt](src/PairMir.antt) derives both allocations, three stores, two loads and both releases from the packed entry's denotation. The tag may be any `u8`. The initial word, replacement word and comparison target are independent `u32` literals. The result is the loaded tag on equality and zero otherwise.

[Pair.antt](src/Pair.antt) places block 0 at the frame base and block 1 at `base + 4`. Both addresses come from Wasm local 0, with the offset encoded in each word instruction. The effective stack size must be divisible by four in addition to the size bounds above. The compiler rounds it to a multiple of 16. AnTT proves the blocks are disjoint, checks each access against its provenance and history, and uses the word store's footprint to show that both writes preserve the tag. The [reload lemma](src/LinearMemory.antt) recovers the exact MIR bytes for a stored range of any size.

The two loads complete by step 26. Either branch restores the stack pointer and returns to `_start` by step 41. The certificate gives a bound of 64 steps including WASI termination, and explains every successful exit with a fair MIR run. A separate proof covers the guard trap below 16 bytes.

The tests compare values differing only in the highest bit, exercise `0xffffffff`, and redirect the overwritten initializer from offset 4 to 8. The changed file still validates and returns 42 in all three WasmEdge modes. AnTT rejects its encoding.

### Keeping a caller pointer across a nested call

```rattle
fn inner() -> u8 {
    let mut slot = 7u8;
    let ptr = &mut slot;
    *ptr = 99;
    *ptr
}

fn main() -> u8 {
    let mut tag = 42u8;
    let t = &mut tag;
    let value = inner();
    let result = *t;
    if value == 99 { result } else { 0 }
}
```

[NestedMir.antt](src/NestedMir.antt) follows the caller's MIR through the actual call and return continuation. The four literals can vary independently over `u8`. [Nested.antt](src/Nested.antt) specializes the [finite chain proof](#preserving-live-blocks-across-a-chain-of-calls) to two frames. It checks both functions in the packed table and the entire five-function Wasm image.

With `32 ≤ stack` and `1024 + stack < 2^32`, the two 16-byte frames fit. Block 0 holds the tag at `top - 16` and block 1 holds the callee byte at `top - 32`. The proof checks disjointness and the MIR access history, releases block 1, restores the caller's stack pointer and uses the original reference to load block 0. The callee's bytes can remain in linear memory after release.

The caller reloads the tag by step 44 and returns to `_start` by step 59. The bound including WASI termination is 82 steps. Equality returns the caller's tag and a mismatch returns zero. Every successful exit has a matching fair MIR run. A separate Wasm proof covers a trap within 23 steps when the stack is too small for either frame.

The [machine test](../../../../tests/wasm/machine.py) independently evaluates each concrete image one step before termination and at termination. This distinguishes `proc_exit(134)` from the two guard traps even though WasmEdge reports status 134 in all three cases.

| Guest stack | First terminal step | Outcome in the test |
|---:|---:|---|
| 0 bytes | 8 | Trap in `main` |
| 16 bytes | 23 | Trap in `inner` |
| 32 bytes | 79 | Host exit with the caller's byte, 42 or 134 |
| 65,536 bytes | 82 | Normal return after a comparison mismatch |

Swapping the callee's packed MIR or the Wasm file between two builds with different overwritten initializers must break the proof even though both return 42.

### Preserving live blocks across a chain of calls

[FrameChain.antt](src/FrameChain.antt) proves execution refinement by induction on a finite chain. The leaf initializes, overwrites and reloads a byte. Each enclosing caller saves a byte, calls the next function, reloads its own byte and returns it if the child result equals its target. Otherwise it returns zero. This includes a single leaf and chains of any finite depth that fit the stack and memory32 bounds.

The proof checks each packed MIR function and its callee ID. It derives the Wasm indices from the function order, including the intervening `finish` function and the final `_start`. The same image drives the complete file encoder, the evaluator and the simulation.

- [FrameMemory.antt](src/FrameMemory.antt) permits any number of older blocks. Each live block must start at or above the incoming stack pointer. A new block gets the next MIR ID and a lower Wasm address. The proof keeps every older block at its original ID with unchanged contents. Returned descendants leave dead blocks behind, so a caller releases its own saved ID even when it is no longer the last entry. Thread 0 sees every earlier access in the history and each operation still passes the machine's race check.
- [StackCall.antt](src/StackCall.antt) proves that a call preserves all linear bytes at and above its incoming stack pointer. The caller uses `preserved_pointer` to recover its reference from the post-call memory image. The rule works for any represented pointer width. The compiled callers currently allocate one byte each. The proof also restores the Wasm frame and operand stack, adds the result and resumes the MIR continuation.

For `d` frames including the leaf, the command requires `16 * d ≤ stack` and `1024 + stack < 2^32`. The leaf takes 26 steps. Each caller adds 15 steps through its tag store and 18 steps after the child returns. With up to 23 more steps for WASI termination, the bound is `49 + 33 * (d - 1)`. Every successful exit has a matching fair MIR run. A separate theorem reaches a guard trap within `8 + 15 * (d - 1)` steps on a short stack with a representable top.

The [integration test](../../../../tests/wasm/machine.py) checks concrete executions at the step before termination and at termination, and compares the outcomes with WasmEdge interpreter, JIT and AOT. It also swaps an intermediate caller's MIR or Wasm between builds that both return zero after a comparison miss. Both mismatches must fail.

| Frames | Stack in bytes | First terminal step | Outcome |
|---:|---:|---:|---|
| 3 | 48 | 112 | Host exit 42 |
| 4 | 64 | 145 | Host exit 134 |
| 4 | 48 | 53 | Trap in the leaf |
| 4 | 32 | 38 | Trap before reaching the leaf |
| 4 | 65,536 | 148 | Normal return after an intermediate miss |

This inductive bound applies to nullary functions with one direct child per caller and a fixed frame layout.

### Replaying a compiled command

[Replay.antt](src/Replay.antt) proves a single rule for finite, pure, single-threaded executions. The [execution checker](../../../cli/wasm/execution.py) also uses replay to certify a stack overflow or silent divergence. From `rattle/`, use a source checkout with the Wasm compiler, AnTT and WABT (`wasm2wat` and `wasm-objdump`).

```sh
./wasm.sh verify-mir tests/wasm/replay_copy.rt build/copy.wasm --expect 42
./wasm.sh recheck-mir tests/wasm/replay_copy.rt build/copy.wasm --expect 42
./wasm.sh verify-mir tests/wasm/replay_tree.rt build/tree.wasm --stack-size 48 --overflow
./wasm.sh verify-mir tests/wasm/replay_loop.rt build/loop.wasm --stack-size 64 --cycle 26 2
```

Choose one outcome to enable replay. `--expect` takes an exit byte. `--overflow` requires a proved refusal at a stack guard. `--cycle` takes a prefix length and a positive period, both in Wasm steps. The default `--fuel 512` must cover termination or the sum of prefix and period. The stack follows the ordinary build, including the target's setting or the default 8 MiB. Without any replay options, `verify-mir` retains the constant and literal-write checks.

The `execution-replay-v1` report records the requested outcome, budget, number of projected functions and the AnTT certificate. Recheck with the same options. WABT reads only the fresh compiler output. AnTT compares the entire encoding of the proposed image with the saved bytes. The checker also regenerates the report and requires that it match the saved report exactly. These commands do not execute guest code.

To compare the proof with real WasmEdge runs, use the test driver instead.

```sh
python3 -B tests/wasm/replay.py tests/wasm/replay_tree.rt --expect 42
python3 -B tests/wasm/replay.py tests/wasm/replay_tree.rt --stack-size 48 --overflow
python3 -B tests/wasm/replay.py tests/wasm/replay_loop.rt --cycle 26 2
python3 -B tests/wasm/replay.py tests/wasm/replay_scaled.rt --expect 42
python3 -B tests/wasm/replay.py tests/wasm/replay_copy.rt --expect 42
```

[The driver](../../../../tests/wasm/replay.py) accepts a single `.rt` file with a closed `u8` entry. Choose an expected exit byte, a guest stack overflow or a [repeating execution](#proving-silent-divergence). The defaults are 64 bytes of stack and `--fuel 512`. The driver stages a fresh projection, checks it with AnTT, compares the complete Wasm file with an ordinary build, then runs the module in all three WasmEdge modes. It keeps generated files in a temporary directory.

- [Machine.antt](src/Machine.antt) computes the number of steps to the first inactive state within the budget. `within` proves that this count is bounded and `same_end` proves that the machine reaches the same state at the full budget. Both finite claims require a terminal outcome. For [the recursive sample](../../../../tests/wasm/replay_tree.rt), `--fuel 146` falls one step short and the proof fails.
- [Placement.antt](src/Placement.antt) proposes an address at each stack allocation during replay. It looks ahead up to 16 instructions for the prologue's stack-pointer update, rounds the address up to the requested alignment and skips overlapping live slots in allocation order. This heuristic targets ascending frame layouts and can miss valid placements. Replay checks inferred and explicitly supplied addresses against the same MIR operations and Wasm accesses. Explicit lists must be consumed exactly.
- [ReplayMir.antt](src/ReplayMir.antt) uses the real MIR entry, continuations, silent loop choices and world operations. Every successful step is a scheduled move of the awake thread. The world checks memory access history and the proof preserves disjointness of live blocks.
- [ReplayEvent.antt](src/ReplayEvent.antt) checks call depth, projected target, parameter types, arguments in operand-stack order, result type and return values. For each load or store it checks the direction, width and effective address including the instruction offset. A delay before the next MIR move can include the remaining parts of the current memory access or a pending [runtime page mapping](#replaying-a-compiled-page-mapping). The initial move admits no delay.
- At each synchronization point the proof checks the page bound, every live block's bounds and each initialized byte the block still owns. `prefix` extends a proof of the remaining execution through an accepted prefix, absorbing a finite delay into the preceding segment. `prepend` specializes this rule to successful simulation paths. `prove` gives bounded progress and a fair MIR explanation for every successful exit at any fuel.
- The certificate checks every packed function against the compiler's MIR semantics and re-encodes the complete module, including inactive functions. The test checks the step immediately before termination and compares the result with WasmEdge interpreter, JIT and AOT.

| Compiled entry | Stack bytes | First terminal step | Exit |
|---|---:|---:|---:|
| Array with index `1 + 1` or `1 + 6` | 64 | 101 | 42 |
| Zero store and load at index 7 | 64 | 104 | 0 |
| Two live caller blocks, recursive base case | 64 | 89 | 42 |
| Same branch with two self calls | 64 | 147 | 42 |
| Alternate branch calling a different helper | 64 | 63 | 38 |
| Seven loop iterations with two-argument helpers | 32 | 314 | 42 |

Each branching module includes both arms. One uses a loaded word as the argument of a recursive call. The other calls a separate function. Both paths reload a live caller byte after the call. A further test allocates a byte and a word in every recursive frame and reads the saved byte after each child returns. The tests cross builds with different computed indices or recursive arguments, shift an all-zero array, overlap allocations and edit an unused function. All of these changes preserve the sample exit and must fail the corresponding proof.

Replay covers a concrete run of each closed command. The general theorem is conditional on successful replay and a matching machine outcome. It assumes the ordinary `proc_exit` layout and the projected root first. Missing or extra placements, unsupported operations and exhausted fuel before termination cannot establish the certificate.

### Computing finite MIR executions

```sh
./wasm.sh verify-mir tests/wasm/replay_empty_vec.rt build/empty.wasm --stack-size 512 --expect 42 --fuel 237
./wasm.sh recheck-mir tests/wasm/replay_empty_vec.rt build/empty.wasm --stack-size 512 --expect 42 --fuel 237
```

The [empty vector](../../../../tests/wasm/replay_empty_vec.rt) calls `Vec::<u8>::new()`, checks `is_empty()` and drops the vector. The drop path brings in 145 packed functions, 24 named types, two impls, one thread local and 11 statics, including an 82,432-byte array. The command returns 42 in 237 Wasm steps. The empty vector never needs a heap allocation. Its allocator thread local stays on an inactive path.

For ordinary returning commands the checker computes a finite part of the MIR tree. This avoids applying tree laws repeatedly to the full program inside a single tactic.

- [Fragment.antt](src/Fragment.antt) relates each finite tree to the original interaction tree. Sequencing preserves equality. Loop expansion uses the tree's iteration law and keeps the silent choice between iterations. At the bound it retains the remaining tree as a suspended subtree.
- [Preview.antt](src/Preview.antt) constructs these proofs for MIR bodies and calls. The Wasm step count bounds each loop expansion. A suspended subtree cannot supply a scheduling step. An unsupported operation on an inactive branch can stay suspended.
- [Snapshot.antt](src/Snapshot.antt) projects the pending fragment, callers and world back to the MIR machine. Every successful step must have the same result as the original scheduler, including its memory history.
- [Compute.antt](src/Compute.antt) uses the same instruction decisions and batch boundaries as [Replay.antt](src/Replay.antt). It records a memory check at each move. The proof discharges the whole list, either directly, by reusing the initial comparison for protected statics, or by tracking changes between moves. All three methods derive the original `scan` equation. The ordinary simulation and file correspondence theorems then apply unchanged.

A zero-sized stack object still receives a fresh MIR block. Its address follows the alignment rule in [the compiler](../src/function.rt). MIR checks each zero-byte access even when codegen emits no load or store. The replay keeps an explicit zero-length bulk transfer pending for its Wasm instruction. Changing the allocator argument from 1 to 2 preserves the sample exit in all three WasmEdge modes and fails the call check.

### Checking heap memory between moves

The [Box example](../../../../tests/wasm/replay_box.rt) allocates a byte, reads it back and drops the box. Its projection includes 267 functions, 31 named types, three impls, three thread locals and 13 statics. AnTT checks all 22,200 Wasm steps, including the allocator, and derives exit 42 from the original MIR execution.

The [vector example](../../../../tests/wasm/replay_vec.rt) pushes the bytes 0 through 9. The ninth push grows the original eight-byte buffer. The command reads indices 3 and 9 and drops the vector. The proof follows 23,939 Wasm steps across a projection of 299 functions, 33 named types, three impls, three thread locals and 14 statics.

```sh
./wasm.sh verify-mir tests/wasm/replay_box.rt build/box.wasm --stack-size 8192 --expect 42 --fuel 22200
./wasm.sh recheck-mir tests/wasm/replay_box.rt build/box.wasm --stack-size 8192 --expect 42 --fuel 22200
./wasm.sh verify-mir tests/wasm/replay_vec.rt build/vec.wasm --stack-size 8192 --expect 42 --fuel 23939
./wasm.sh recheck-mir tests/wasm/replay_vec.rt build/vec.wasm --stack-size 8192 --expect 42 --fuel 23939
./wasm.sh verify-mir tests/wasm/replay_sparse.rt build/sparse.wasm --stack-size 512 --expect 42 --fuel 922
```

For ordinary return proofs of modules containing `memory.grow`, the checker splits the work into three declarations.

- `effects` uses [Dirty.antt](src/Dirty.antt) to compare the proposed memory after **every** instruction with the actual machine memory. Stores, copies and fills contribute destination ranges even during a Wasm delay. Growth retains old bytes and supplies zeros up to the new end. The zero suffix starts at the initial end of memory and advances past each write.
- `compared` uses [Delta.antt](src/Delta.antt) to check each live block against its previous image at the same MIR block ID. The candidate byte function must equal the actual MIR contents. Every byte in the block affected by either the MIR overwrite or a Wasm write is checked again. The proof preserves the other bytes and requires every old hole to remain released. A fresh mapping must have the MIR zero initializer. The checker inspects the part below the proven zero suffix, including reused addresses. A moved mapping or incompatible block gets a full comparison.
- `checked` uses [Incremental.antt](src/Incremental.antt) to discharge every pre-move synchronization in the finite MIR execution. A successful move resets the range list and starts tracking writes with that move's Wasm instruction. The original scheduler still checks loads, pointer provenance, disjointness and memory history.

The [sparse mapping](../../../../tests/wasm/replay_sparse.rt) writes 41 then 37 at the end of 2 MiB. Changing 41 to 40 leaves both the final bytes and the exit unchanged. AnTT rejects the intermediate mismatch. A second test releases the first 4 KiB of a 960 KiB mapping and reuses that address. Changing the allocator's fill byte to 1 fails the new owner's image check even though the program overwrites the only byte it reads.

The proof covers each accepted execution. It does not establish allocator correctness for every request sequence. Large copies, remaps or reused ranges may still exceed the kernel's computation budget. The separate growth-budget and refusal checks use their own replay path.

### Checking named type layouts

```sh
./wasm.sh verify-mir tests/wasm/replay_nested.rt build/nested.wasm --stack-size 512 --expect 42 --fuel 81
./wasm.sh recheck-mir tests/wasm/replay_nested.rt build/nested.wasm --stack-size 512 --expect 42 --fuel 81
./wasm.sh verify-mir tests/wasm/replay_mapped_record.rt build/record.wasm --stack-size 512 \
  --expect 42 --fuel 1312 --growth-bytes 65536 --growth-budget wasm
```

The [projection](../../../cli/wasm/src/projection.rt) follows named terms in functions, statics and the type definitions themselves. Each type row uses the ID of the named declaration in the compiler unit. [Loaded.antt](reference/src/Loaded.antt) requires the independent decoder to agree with the compiler's `type_definition_of` on the same bytes. This includes generic parameters, variants, field types, field orders, discriminants, tag, alignment, validity range and niche flag. The report counts type declarations in `projected_types` and statics in `projected_statics`.

[Statics.antt](src/Statics.antt) installs these definitions in the program before loading statics or scheduling any thread. MIR instantiates the type terms and calculates field offsets. The actual Wasm accesses must agree with the resulting addresses. Aggregate construction and extraction use MIR's value semantics. The direct call boundary still requires the supported scalar arguments and results.

| Program | Check | Steps |
|---|---|---:|
| [Stack record](../../../../tests/wasm/replay_record.rt) | The second field, a `u32`, starts at offset 0. The first field, a `u8`, starts at offset 4 | 65 |
| [Static record](../../../../tests/wasm/replay_static_record.rt) | The same field order determines the initialized bytes before the first instruction | 39 |
| [Nested fields](../../../../tests/wasm/replay_nested.rt) | A `Pair<u32>` inside a `Row` is constructed, stored in parts and read through a reference | 81 |
| [Layout queries](../../../../tests/wasm/replay_layout.rt) | Computing a size of 12 and alignment of 4 requires an inner definition only reachable through the outer type | 28 |
| [Mapped record](../../../../tests/wasm/replay_mapped_record.rt) | Nested field accesses between a page mapping and its release also satisfy the Wasm growth budget | 1,312 |

Reversing the field order in the packed declaration alone breaks the stack replay. For static data it already breaks the initial byte comparison. Removing the inner definition prevents the layout query from completing even though the Wasm file contains the same constants.

### Looking up thread-local storage

```sh
./wasm.sh verify-mir tests/wasm/replay_tls_pair.rt build/tls.wasm --stack-size 512 --expect 42 --fuel 72
./wasm.sh recheck-mir tests/wasm/replay_tls_pair.rt build/tls.wasm --stack-size 512 --expect 42 --fuel 72
```

[Loaded.antt](reference/src/Loaded.antt) checks the projected declarations against the compiler's `thread_local_of`. The report counts them in `projected_thread_locals`. The MIR loader leaves them out of the initial static image. At a `find_thread_local` request, MIR computes the size and alignment from the declared type. [ReplayMir.antt](src/ReplayMir.antt) performs the lookup for thread zero, even when the address is folded into a Wasm memory offset.

On first use [the memory model](../../../../logic/semantics/memory/src/ThreadLocals.antt) checks the proposed address and allocates a zeroed block. Later lookups return the same block with its original provenance. [The disjointness proof](../../../../logic/semantics/memory/src/Proofs/Memory.antt) covers both cases for any thread ID. Replay checks these blocks with the live dynamic memory. This covers one scheduled thread. It does not cover destruction or switching between threads.

- [A byte](../../../../tests/wasm/replay_tls.rt) reads zero through a folded offset and exits 42 after 30 Wasm steps.
- [Two cells](../../../../tests/wasm/replay_tls_pair.rt) read and update the first cell across calls, write zero to the second, and read the first again. The program exits 42 after 72 steps. Moving the zero store one byte past the second cell leaves the bytes and exit unchanged but fails replay. Missing, overlapping and below-stack placements also fail.

### Loading statics and active data segments

```sh
./wasm.sh verify-mir tests/wasm/replay_static.rt build/static.wasm --stack-size 64512 --expect 42
./wasm.sh recheck-mir tests/wasm/replay_static.rt build/static.wasm --stack-size 64512 --expect 42
python3 -B tests/wasm/replay.py tests/wasm/replay_static.rt --expect 42
python3 -B tests/wasm/replay.py tests/wasm/replay_static_tree.rt --stack-size 64 --expect 42 --summarize --fuel 125
python3 -B tests/wasm/replay.py tests/wasm/replay_static_tree.rt --stack-size 32 --overflow --summarize --fuel 44
python3 -B tests/wasm/replay.py tests/wasm/replay_static_loop.rt --cycle 9 2
```

[The example](../../../../tests/wasm/replay_static.rt) reads a four-byte word, two elements of the same array and a zero-initialized byte. With a 64,512-byte stack the first static starts at address 65,536, so the file must provide a second page. The execution report records three projected statics.

- [Loaded.antt](reference/src/Loaded.antt) parses each packed declaration with the compiler's own format and checks the embedded static ID against the projection. The [independent decoder](src/Packed.antt) must produce the same declarations. Initializers can nest aggregates, repeats, scalars and static pointers up to 16 levels deep. An uncounted byte string supplies one `u8` per byte. A repeat must have exactly one element.
- [Statics.antt](src/Statics.antt) takes addresses from the projection or infers them in declaration order from MIR type layouts. An address below the stack top becomes a null placement, which MIR rejects. MIR's `initial_memory` checks alignment and non-overlap and builds the initial blocks, including access permissions. [Data.antt](src/Data.antt) applies the actual active segments to zero-filled memory in file order. The proof checks segment bounds, stack separation, block disjointness and every initialized byte before execution. Zero-filled objects may have no segment.
- [ReplayMir.antt](src/ReplayMir.antt) allows a finite sequence of real MIR turns at a synchronization point. A Wasm load can encode the static address as an offset. Up to 32 consecutive type-table reservations and static lookups can therefore follow a turn without spending another Wasm instruction. Commands without statics use the same policy because array types may also need table reservations. Loads, stores, calls and frame reservations retain their own checks. The final theorem relates the entire file to the compiler's MIR semantics with the loaded statics attached.

The [recursive example](../../../../tests/wasm/replay_static_tree.rt) reads its depth from a static. At depth 2 the command returns 42 in 125 Wasm steps on a 64-byte stack. With 32 bytes it traps on step 44. Both outcomes use the same initialized states for direct replay and for [proved calls](#composing-replay-with-call-proofs). The [loop example](../../../../tests/wasm/replay_static_loop.rt) reads its condition once and then takes a static address on every iteration. The lookup is present in MIR even though only loop control remains in the Wasm body.

The tests cross initializers from two builds that differ only at an unread byte. They also shift a load between two elements with the same value. Both changes preserve the exit byte and fail different proof obligations.

### Checking large static objects

```sh
./wasm.sh verify-mir tests/wasm/replay_static_buffer.rt /tmp/buffer.wasm --stack-size 512 --expect 42 --fuel 34
./wasm.sh recheck-mir tests/wasm/replay_static_buffer.rt /tmp/buffer.wasm --stack-size 512 --expect 42 --fuel 34
```

The [buffer example](../../../../tests/wasm/replay_static_buffer.rt) has a 16 KiB uninitialized field, two initialized bytes in the same object and a separate static byte. The program reads 40 and 2. Changing the byte between them preserves the result, but fails the initial image proof.

[ReplayRange.antt](src/ReplayRange.antt) splits the initial comparison at offsets inside every live MIR block. Each part has its own kernel check. The last part always extends to the end of each block, even if the size hint is too small. `checked_image` combines all parts to prove the original `sync` condition. Padding and uninitialized bytes still follow the MIR byte relation.

For ordinary returning commands with a large static and no linear memory writes, the checker names the MIR contents separately and unfolds them on individual reads. It reuses the initial comparison only when both the MIR block prefix and the Wasm memory match. The rest of the blocks are checked at each synchronization point. `reuse` derives the same replay theorem with the full memory guard. A test replaces the Wasm memory after proving the initial comparison and checks that the saved proof no longer applies.

### Loading repeated arrays

```sh
./wasm.sh verify-mir tests/wasm/replay_repeated.rt /tmp/slots.wasm --stack-size 512 --expect 42 --fuel 34
```

The [slot example](../../../../tests/wasm/replay_repeated.rt) loads the last of 20,608 four-byte records, then reads a byte from the next static. With a 512-byte stack the array begins at 1536 and spans 82,432 bytes. Moving the load from 83964 to 83960 still reads zero. Replay rejects the wrong address even though the exit remains 42.

The MIR loader normally encodes a repeated array as one field per element. [Tile.antt](src/Tile.antt) proves that for a zero NaN seed the same bytes can be computed by encoding the element once and looking up the byte at its offset modulo the element size. The proof covers empty arrays, zero-sized elements and failure to encode. It preserves the entire MIR byte, including provenance.

[StaticArray.antt](src/StaticArray.antt) obtains the element layout at the same nesting depth as the MIR array layout. It uses this rule only for a whole static array whose initializer repeats exactly the declared number of elements. Other cases follow the ordinary encoder. In particular a nonempty array with a zero repeat count still fails initialization. `identical` proves equality with the result of both passes of `initial_memory`, including failures. The generated certificate still requires the original loader to succeed.

### Preserving statics across writes

```sh
./wasm.sh verify-mir tests/wasm/replay_static_stack.rt /tmp/stack.wasm --stack-size 512 --expect 42 --fuel 167
```

The [stack example](../../../../tests/wasm/replay_static_stack.rt) stores eight bytes on the stack, fills seven bytes, copies them one byte forward and passes a reference to the last byte to a callee. The callee reads another static. WasmEdge exits with 42 even if the first store moves 16 bytes higher into the static area, since the fill and copy overwrite the stack array before the callee reads it.

[Protected.antt](src/Protected.antt) checks the full Wasm memory after **every** instruction against a proposed update of the actual pre-state. Each proposal preserves the selected interval. It can describe a 1, 2, 4, 8 or 16 byte store, a bulk copy or fill outside the interval, or growth that preserves the old bytes. The changed first store fails this check before the later writes. An incorrect block length also fails when the proposed MIR block headers are compared with the loader.

For ordinary exit replay with writes or growth, the CLI selects the largest contiguous run of statics whose individual sizes are at least 512 bytes. AnTT checks the proposed headers against the MIR loader. At each synchronized move [Protected.antt](src/Protected.antt) partitions the actual static prefix by address. Only whole blocks inside the protected interval that fit current memory can reuse the saved image. Blocks outside the interval and all dynamic blocks still have to match current memory. The proof recombines the two checks in MIR block order and derives the ordinary replay equality. Writes changing the protected interval remain unsupported.

The [mixed example](../../../../tests/wasm/replay_tls_array.rt) reads the last slot of an 82,432-byte array and updates a thread local and an atomic static. The array alone uses the saved image. The command exits 42 in 83 steps. Making the atomic helper store 43 instead of 42 preserves the address, access width, call and final result. AnTT rejects the differing byte at the next synchronization, even though the program never reads the atomic static again.

```sh
./wasm.sh verify-mir tests/wasm/replay_tls_array.rt build/array.wasm --stack-size 512 --expect 42 --fuel 83
```

### Following pointers between statics

```sh
./wasm.sh verify-mir tests/wasm/replay_static_chain.rt build/chain.wasm --stack-size 512 --expect 42 --fuel 31
```

The [projection](../../../cli/wasm/src/projection.rt) reserves a slot on the first reference to each static. It visits pending initializers in reverse discovery order, as the [generator](../src/generator.rt) does. Repeated references share the slot even when a pointer leads back to an unfinished initializer.

Function discovery order and static placement can differ. In the [two-callee example](../../../../tests/wasm/replay_static_calls.rt) the first call reads a u32 and the second reads a u8. The backend compiles the second callee first. With a 512-byte stack it places the byte at 1536 and the word at 1540. Replay checks these addresses and exits with 42 in 58 steps. Omitting both hints fails the initial byte comparison. Moving the word onto the byte, misaligning it or putting it inside the stack fails MIR initialization.

The [MIR loader](../../../../logic/semantics/machine/src/Statics.antt) checks placement before initializing any block. It resolves a pointer using the target block's ID and base address plus the packed offset. A missing target fails initialization. Changing that offset from 1 to 2 in the chain example still points to a byte containing 42, but the pointer itself no longer matches the Wasm data segment. The proof fails before execution.

| Program | What the check covers | Wasm steps |
|---|---|---:|
| [Chain](../../../../tests/wasm/replay_static_chain.rt) | A repeated pointer, an intermediate pointer and an array | 31 |
| [Two roots](../../../../tests/wasm/replay_static_multi.rt) | Independent initializers and their target addresses | 40 |
| [Self-reference](../../../../tests/wasm/replay_static_back.rt) | A cycle through the sole static block | 28 |
| [Byte slice](../../../../tests/wasm/replay_static_slice.rt) | The slice pointer, length and raw bytes including zero and 255 | 42 |
| [Nested record](../../../../tests/wasm/replay_static_nested.rt) | A repeated aggregate inside another record | 47 |
| [Partially initialized record](../../../../tests/wasm/replay_static_uninit.rt) | A live tag next to three `MaybeUninit<u32>` fields | 25 |
| [Untaken abort](../../../../tests/wasm/replay_cold_abort.rt) | The packed abort in the unused branch and the returning path through `main` | 47 |

These checks do not cover function or table pointer initializers, dynamic linking or execution of the abort branch.

### Proving bounds for recursive calls

[Recursion.antt](src/Recursion.antt) composes a base case with the code before and after each recursive call. The first child decreases the rank by one. The target, argument list, result, frame size and instruction counts can vary with rank. The rule checks both the MIR scheduling steps and Wasm execution. The induction hypothesis covers every rank below the parent. When the first child returns, `space_le` proves that its stack interval can accommodate any of these ranks.

An `Effect` supplies the precondition for a successful call and describes how the MIR world and Wasm memory change at each rank. Its `Descent` describes the changes before the first child. The rule checks that the child receives matching memory, an awake thread and the same observable trace. The parent resumes with the child's changes, including MIR access history. Induction restores the caller's stack and globals. Pure calls preserve the world and memory as well.

On a short stack, a `Prefix` records the state transitions of exactly the frames that fit. A second induction joins these entries to a refused reservation and proves the final stack pointer and memory at the trap. The proof requires no precondition for the body of the refused frame.

[Descend.antt](src/Descend.antt) applies this rule to the zero test and self-call in [replay_tree.rt](../../../../tests/wasm/replay_tree.rt). For every `u32` input `n` and an initially valid stack pointer, the bounds start at the caller's `call` instruction.

| Available space | Wasm steps | Result |
|---|---:|---|
| At least `16 × (n + 1)` bytes | `29 × n + 26` | Resume the caller with the base-case byte |
| Exactly `k` whole frames of 16 bytes fit, with `k ≤ n` | `21 × k + 8` | Trap with the stack pointer lowered by `16 × k` bytes and MIR aborted with `stack_overflow` |

The [two-child example](../../../../tests/wasm/replay_branches.rt) calls `visit(n - 1)` twice, discards the first byte and returns the second. Both children use the same stack interval in sequence. The proof checks the distinct MIR continuations and the saved Wasm frame at each call. The time for a successful helper call satisfies `T(0) = 26` and `T(n + 1) = 31 + 2 × T(n)`. The 31 instructions consist of 21 before the first child, two between the children and eight after the second. The stack and overflow bounds above still apply because a short stack fails on the first descent.

The [unequal-rank example](../../../../tests/wasm/replay_split.rt) calls `visit(n - 1)` for every positive `n`. If that argument is zero the parent returns the base byte. Otherwise it calls `visit(n - 2)`. AnTT checks both strict subtractions, the nested labels and the saved caller's locals. Here `T(0) = 26`, `T(1) = 63` and `T(n + 2) = 40 + T(n + 1) + T(n)`. The 40 instructions include ten between the children and nine after the second. The checker carries two successive costs so it can calculate the total without visiting every node.

[RecursiveStore.antt](src/RecursiveStore.antt) checks a [helper with a mutable borrow](../../../../tests/wasm/replay_recursive_store.rt). It passes the same pointer to each child. The leaf writes a constant byte through the pointer and returns a second constant byte. For every `u32` input `n`, a successful call takes `33 × n + 30` steps and requires `16 × (n + 1)` bytes of stack. The proof uses the actual MIR store, including its access checks, and the Wasm `i32.store8` instruction. If only `k ≤ n` frames fit, the guard traps after `25 × k + 8` steps, before any write.

The [second helper](../../../../tests/wasm/replay_descent_store.rt) also writes a byte before each recursive call. These four extra instructions per edge bring the return cost to `37 × n + 30` and the refusal cost to `29 × k + 8`. [StorePrefix.antt](src/StorePrefix.antt) performs every executed MIR write, checks the live memory at each child and preserves access history. The `overwrite` lemma proves that the last write determines the Wasm byte. The example initializes the byte to 0, writes 7 on the way down and writes 41 at the leaf. The stopped Wasm machine contains 0 if no helper frame fits, 7 if the descent begins but fails, and 41 after the leaf returns.

The [integration test](../../../../tests/wasm/machine.py) checks the projected function body and the compiled Wasm definition, transports the bounds to the compiler's MIR semantics and verifies the entire encoded file. Changing the decrement or the second call argument on either side invalidates the bounds even when the command takes the other branch.

### Indexed writes through a mutable borrow

[StoreCall.antt](src/StoreCall.antt) factors out the calling convention for helpers taking a `u32` and one or more mutable pointers and returning a byte. [Borrows.antt](src/Borrows.antt) recovers a tuple of pointers from MIR, including provenance. It checks every address against the Wasm operand stack in reverse argument order. The `pop_push` lemma proves that reading the arguments recovers the original order and preserves the caller's stack suffix for any positive number of pointers.

A proof for a new body supplies a base case, a recursive edge, and checks for the full execution and its prefix. The shared proof derives exact instruction and stack bounds. The short-stack case uses only the MIR frame reservation and the Wasm allocation guard. It does not evaluate the refused frame's body.

[StorePath.antt](src/StorePath.antt) lets each write select a borrowed argument, offset and byte independently on descent and return. The selector is in range by construction. The proof checks each MIR access and the corresponding Wasm store against the memory left by the preceding operation. A returning parent resumes with its child's memory and MIR access history. A refused call keeps only stores from the descent.

[IndexedStore.antt](src/IndexedStore.antt) applies this rule to [an array helper](../../../../tests/wasm/replay_indexed_store.rt). Its packed MIR provides the array length. [ArrayIndex.antt](src/ArrayIndex.antt) derives the offset `base + i × element_size` from the MIR layout for any in-bounds index. For this byte array the proof also checks the conversion from `u32` to `usize`, the 64-bit addition, the wrap to a memory32 address and the access through the original pointer. An index equal to the array length fails the check even if the address fits in Wasm memory.

The helper takes `55 × n + 31` steps and `16 × (n + 1)` bytes of stack on success. A refusal after `k` successful frame allocations takes `35 × k + 8` steps. The table includes the caller's steps and its 16-byte frame. Ordinary replay and the summary agree on the stopping time. A WasmEdge host reads the exported bytes after exit or trap in interpreter, JIT and AOT modes.

| Stack bytes | Command steps | Outcome | Bytes at stop |
|---:|---:|---|---|
| 80 | 266 | Exit 42 | `[41, 9, 9, 9]` |
| 64 | 149 | Overflow before the leaf | `[0, 7, 7, 7]` |
| 48 | 114 | Overflow after two writes | `[0, 0, 7, 7]` |
| 16 | 44 | Overflow before the first write | `[0, 0, 0, 0]` |

### Writing to two borrowed arrays

The [two-array helper](../../../../tests/wasm/replay_paired_store.rt) writes `left[n]` before the child call, `left[0]` at the leaf and `right[n]` on return. [IndexedCode.antt](src/IndexedCode.antt) checks the packed body and exact Wasm instructions for both array layouts. The two arrays have the same MIR length. Each access uses the provenance and address of its own argument. Passing the second pointer costs three extra instructions per descent. The helper takes `58 × n + 31` steps on return and `38 × k + 8` steps when the next frame is refused after `k` successful allocations.

| Stack bytes | Command steps | Outcome | Left at stop | Right at stop |
|---:|---:|---|---|---|
| 80 | 300 | Exit 42 | `[41, 7, 7, 7]` | `[0, 9, 9, 9]` |
| 64 | 183 | Overflow before the leaf | `[0, 7, 7, 7]` | `[0, 0, 0, 0]` |
| 48 | 145 | Overflow after two writes | `[0, 0, 7, 7]` | `[0, 0, 0, 0]` |
| 16 | 69 | Overflow before the first write | `[0, 0, 0, 0]` | `[0, 0, 0, 0]` |

The test compares full replay with the summary and reads all eight bytes from the stopped WasmEdge instance in each engine mode. It also swaps the two arguments in a caller that reads both arrays. Both builds exit with 42. Combining either build's MIR with the other build's Wasm fails at the call.

### Composing replay with call proofs

Use `--summarize` with `--expect` or `--overflow` to apply the descending-call theorem inside a command. The flag requires at least one successful application. For an overflow, the refused reservation must occur in a summarized call. The fuel budget still covers every Wasm instruction, including those accounted for by induction.

```sh
./wasm.sh verify-mir tests/wasm/replay_tree.rt build/tree.wasm --stack-size 64 --expect 42 --summarize --fuel 147
./wasm.sh recheck-mir tests/wasm/replay_tree.rt build/tree.wasm --stack-size 64 --expect 42 --summarize --fuel 147
python3 -B tests/wasm/replay.py tests/wasm/replay_tree.rt --expect 42 --summarize
python3 -B tests/wasm/replay.py tests/wasm/replay_tree.rt --stack-size 48 --overflow --summarize
python3 -B tests/wasm/replay.py tests/wasm/replay_branches.rt --stack-size 80 --expect 42 --summarize --fuel 464
./wasm.sh verify-mir tests/wasm/replay_split.rt build/split.wasm --stack-size 96 --expect 42 --summarize --fuel 440
./wasm.sh verify-mir tests/wasm/replay_recursive_store.rt build/store.wasm --stack-size 80 --expect 42 --summarize --fuel 181
./wasm.sh verify-mir tests/wasm/replay_recursive_store.rt build/short.wasm --stack-size 64 --overflow --summarize --fuel 101
./wasm.sh verify-mir tests/wasm/replay_descent_store.rt build/descent.wasm --stack-size 80 --expect 42 --summarize --fuel 193
./wasm.sh verify-mir tests/wasm/replay_descent_store.rt build/partial.wasm --stack-size 64 --overflow --summarize --fuel 113
./wasm.sh verify-mir tests/wasm/replay_indexed_store.rt build/array.wasm --stack-size 80 --expect 42 --summarize --fuel 266
./wasm.sh verify-mir tests/wasm/replay_indexed_store.rt build/prefix.wasm --stack-size 48 --overflow --summarize --fuel 114
./wasm.sh verify-mir tests/wasm/replay_paired_store.rt build/paired.wasm --stack-size 80 --expect 42 --summarize --fuel 300
./wasm.sh verify-mir tests/wasm/replay_paired_store.rt build/short-pair.wasm --stack-size 48 --overflow --summarize --fuel 145
```

[Summary.antt](src/Summary.antt) combines any number of replayed instruction sequences with independently proved segments. Each segment supplies at least one actual MIR move and a positive number of Wasm steps. Each returning segment proves the memory relation at entry and return, including disjoint MIR blocks. Replay cannot stop halfway through a split transfer. The proof composes the time spent in the segment with the following silent instructions and derives the same `ExecutionOf` and sampled behavior as ordinary replay.

[SummaryRun.antt](src/SummaryRun.antt) evaluates the plan on [finite MIR fragments](#computing-finite-mir-executions). Each summary proves that its result resumes the original continuation with the returned value and updated world. The evaluator preserves that continuation across the call and checks that the preceding transfer is complete. Its `agrees` theorem converts an accepted computation into the original `Summary.check_with` equation on the full interaction trees. The driver uses this theorem for both returning and overflowing commands, including commands with statics.

The driver proposes helpers from self-calls with a constant base case. AnTT checks each selected definition against the full packed body and instruction sequence. [SummaryCall.antt](src/SummaryCall.antt) reads the argument and continuation from the running Wasm machine. At each proposed call it checks the actual MIR target, typed argument, Wasm index, stack capacity, caller depths and live bytes. A mismatch fails verification. The report lists the proposed helpers in `recursive_helpers` and records `"children": 2` for a two-child helper. It adds `"decrements": [1, 2]` when the second child skips a rank.

[SummaryStore.antt](src/SummaryStore.antt) matches the entire borrowed argument list and validates the updated live memory before resuming the caller. The report includes the leaf's `stored_byte` alongside `result`, plus `descent_byte` and `return_byte` for stores before and after the child call. Changing the destination or a byte written on return fails verification even when both builds exit with the same sum. These summaries prove the selected execution. The all-schedules `--prove-total` check still requires a pure route.

With enough space, both callers resume with the proved result. Otherwise [SummaryGuard.antt](src/SummaryGuard.antt) composes the preceding calls with the final descent up to the failing guard. The proof checks that exactly `k` more frames fit and that the input requires at least `k + 1`. It locates the guard before its first instruction and connects it to the pending MIR reservation. The [same seven-instruction rule](#refusing-a-frame-reservation) proves the trap and excludes a successful exit at any fuel.

| Arguments | Guest stack bytes | Total Wasm steps | Individually replayed steps | Outcome |
|---|---:|---:|---:|---|
| 4,096 loaded from the caller's live word | 65,568 | 118,873 | 63 | Read the caller's tag and exit 42 |
| 4,096 | 65,552 | 86,052 | 28 | Refuse the base case |
| 4,294,967,295 | 16 | 36 | 28 | Refuse the first helper frame |
| 128, 0, 256 | 4,128 | 11,269 | 55 | Exit 42 |
| 128, 0, 256 | 4,112 | 9,171 | 23 | Return twice, then overflow |
| 16, two children per non-leaf | 288 | 3,735,560 | 39 | Exit 42 after 131,071 helper calls |
| 16, two children per non-leaf | 272 | 357 | 13 | Refuse the first leaf |
| 4, unequal ranks | 96 | 440 | 39 | Exit 42, also checked by full replay |
| 22, unequal ranks | 384 | 2,546,668 | 39 | Exit 42 |
| 22, unequal ranks | 368 | 483 | 13 | Refuse the first leaf |
| 3, mutable borrow | 80 | 181 | 52 | Store 41, return 1, exit 42 |
| 3, mutable borrow | 64 | 101 | 18 | Refuse the leaf before writing |
| 2,048, mutable borrow | 32,800 | 67,666 | 52 | Read the changed caller byte and exit 42 |
| 2, 3, same mutable byte | 80 | 281 | 56 | Write twice and exit 42 |
| 3 from a static, 128 | 2,080 | 3,929 | 62 | Write, return from a pure call and exit 42 |
| 3 from a static, 128 | 2,064 | 2,855 | 30 | Write, then refuse the pure call's leaf |
| 3, writes at every level | 80 | 193 | 52 | Overwrite 7 with 41 and exit 42 |
| 3, writes at every level | 64 | 113 | 18 | Trap with the byte still 7 |
| 3, writes at every level | 16 | 26 | 18 | Trap before any helper write |
| 128, writes at every level | 2,080 | 4,818 | 52 | Check 129 writes and exit 42 |
| Loop over 0 through 3 | 80 | 468 | 126 | Resume four times and exit 42 |
| Loop over 0 through 3 | 64 | 375 | 79 | Three returns, then trap with the byte changed from 41 to 7 |
| 4,294,967,295, writes at every level | 32 | 55 | 18 | Write 7 once and refuse the child |

The interpreter, JIT and AOT agree on these outcomes. With the WasmEdge SDK and a C compiler, [retained_host.c](../../../../tests/wasm/retained_host.c) also reads the caller's byte from the exported memory after `proc_exit` or `unreachable` in all three modes. AnTT rejects a budget of 118,872 for the first case. It also rejects changing only the second MIR argument of the returning three-call command from 0 to 1, which preserves the final byte.

### Copying an aggregate across live blocks

The compiler's [memory lowering](../src/memory.rt) moves the bytes of a small aggregate in increasing address order. Each part uses the largest width that fits, chosen from 8, 4, 2 and 1 bytes. Partial i64 loads zero-extend the value. Partial stores write only the low bytes after the compiler shifts the desired part into position.

Replay schedules one complete MIR request at the first matching instruction. It records the next address, direction and remaining byte count until the last part. The prefix cannot end with a partial transfer. This preserves one access in the MIR history while permitting intermediate Wasm states with a partially updated memory. The next synchronization checks all live bytes.

[The copy example](../../../../tests/wasm/replay_copy.rt) modifies the last byte of a 15-byte array, copies it into an adjacent block at an odd address, overwrites the first byte and reads the last. Both the load and store require all four widths. A separate 16-byte zero initializer tests three edits to the second store. Repeating offset 0, writing only four bytes or dropping both operands all leave memory and exit 42 unchanged. WasmEdge confirms the exit in all three modes. Replay rejects each edit.

### Passing wide values across calls

The encoder and call checker share [the same signature](src/Module.antt), including ordered parameter and result types. Scalar MIR calls return at most one value. Small aggregates and runtime helpers can return multiple values. In this fragment booleans, `u8`, `u16` and `u32` use i32. Pointers, `usize` and `u64` use i64. The target uses 64-bit pointer values even though Wasm loads and stores consume a 32-bit effective address. The model assumes a validated module and stores raw bit patterns on the operand stack.

[The scaled-index example](../../../../tests/wasm/replay_scaled.rt) calls a helper with `(i64, i32) → i64`. Its returned index selects the second word of a two-element array. The compiler multiplies the index by four with `i64.shl`, adds the base and narrows the address. Replay checks both the store and the load at that address. Other tests pass a caller pointer through a `u16` swap and a `u64` overwrite. Two negative cases keep all numeric values and exit 42 unchanged but change just a parameter width or just the result width.

### Passing aggregates across calls

[Abi.antt](src/Abi.antt) checks the call signature, the actual operands and the results consumed by a return. For arrays and named aggregates up to 32 bytes it asks the MIR layout for the size and encoded bytes. Each eight-byte chunk becomes one little-endian i64. The final chunk of the final argument is on top of the Wasm operand stack. `word_at` locates each checked word above any other operands. `in_word` relates its bytes to the same `ByteImage` as linear memory, including unconstrained uninitialized padding. `past_end` requires zeroes after the end of the value. MIR keeps the provenance of any pointer fields.

A unit or zero-sized value takes no parameter or result slots. A leaf returning such a value can start with `return`. [Replay](src/Replay.antt) detects this case from the callee body. [The scheduler](src/ReplayMir.antt) combines the call and its actual frame reservation into one batch, with a separate synchronization at the return. Functions starting with a guard retain a separate reservation for the overflow proof.

| Program | Call boundary | Steps |
|---|---|---:|
| [Unit and empty struct](../../../../tests/wasm/replay_abi_zero.rt) | Two empty results and a single nonempty argument | 47 |
| [Reordered fields](../../../../tests/wasm/replay_abi_short.rt) | One word including padding | 72 |
| [Eleven-byte array](../../../../tests/wasm/replay_abi_array.rt) | Two words with five zero bytes after the array | 112 |
| [Two pairs and a byte](../../../../tests/wasm/replay_abi_words.rt) | Two i64s on each side of an i32 parameter | 107 |
| [Mutable borrow](../../../../tests/wasm/replay_abi_borrow.rt) | A returned pointer field updates the caller's live byte | 79 |
| [Trait receiver](../../../../tests/wasm/replay_abi_three.rt) | Three words through both a generic function and a method | 102 |
| [Four words](../../../../tests/wasm/replay_abi_quad.rt) | A change to the unused fourth parameter or result word still exits 42 and fails replay | 74 |

### Passing large values through memory

For an array or named aggregate larger than 32 bytes the [compiler](../src/calls.rt) passes a memory32 address in an i32 parameter. For a large result the caller pushes an extra address **before** the ordinary arguments. The Wasm signature then has no result words.

[Abi.antt](src/Abi.antt) checks the address, alignment, extent and MIR layout at each call. The `in_slot` theorem gives a `ByteImage` for every byte of the argument. [ReplayEvent.antt](src/ReplayEvent.antt) saves the destination from the caller's stack along with the expected return depth. On that return it checks the actual bytes at the saved address against the MIR result, even if the caller discards the value. Changing a callee local cannot redirect this check. A replay prefix can end with a pending destination only at a failing guard, where [Trap.forced](src/Trap.antt) proves that the next seven steps trap.

The compiler can copy values between temporaries without generating MIR memory requests. To count an access as a delay, replay requires the entire range to lie between the current stack pointer and the stack top at replay entry. It checks the memory bounds and every live MIR block. The `separate` theorem rules out even a one-byte overlap. With exactly one visible endpoint, a bulk copy must match a single MIR load or store at that address for the full size. The other endpoint must be private. A bulk fill of a visible block must match a store.

[Memory.antt](src/Memory.antt) proves a little-endian 16-byte round trip and preservation of bytes outside the store. A `v128.load` or `v128.store` checks the complete range before accessing either half. Replay accepts a 16-byte part of a larger MIR transfer and follows its remaining bytes. This covers vector instructions used to copy data. General SIMD expressions remain open.

```sh
./wasm.sh verify-mir tests/wasm/replay_large_nested.rt build/large.wasm --stack-size 512 --expect 42 --fuel 189
```

| Program | Checked behavior | Steps |
|---|---|---:|
| [Nested returns](../../../../tests/wasm/replay_large_nested.rt) | Two outstanding destinations and a mutable 40-byte record between a u32 and a u64 | 189 |
| [Two arrays](../../../../tests/wasm/replay_large_multi.rt) | Two indirect arguments separated by a boolean | 198 |
| [Borrowed array](../../../../tests/wasm/replay_large_borrow.rt) | A load from a caller's live block into private storage | 169 |
| [Bulk copy](../../../../tests/wasm/replay_large_bulk.rt) | A 72-byte store from a private result into MIR memory | 112 |
| [Odd length](../../../../tests/wasm/replay_large_tail.rt) | Two unaligned vector copies followed by 4, 2 and 1 bytes | 129 |
| [Discarded result](../../../../tests/wasm/replay_large_unused.rt) | Verify all returned bytes even though the caller ignores them | 98 |
| [Ignored argument](../../../../tests/wasm/replay_large_ignore.rt) | Verify the argument even though the callee ignores it | 57 |
| [Live neighbor](../../../../tests/wasm/replay_large_live.rt) | Preserve a borrowed u64 next to the temporary slots | 113 |

The [tests](../../../../tests/wasm/machine.py) change an unread argument, repeat a returned vector, move a destination above the stack and omit an already-zero byte from a bulk store. All four files still exit 42 and fail replay. With only 112 bytes of stack, the discarded-result program reserves 80 bytes and fails the callee's 48-byte guard.

### Copying and filling MIR byte ranges

```sh
./wasm.sh verify-mir tests/wasm/replay_bulk_move.rt build/move.wasm --stack-size 512 --expect 42 --fuel 195
```

For a copy between two live ranges, [ReplayEvent.antt](src/ReplayEvent.antt) matches the source address and byte count against the pending MIR load. If the destination starts in live MIR memory, [Replay.antt](src/Replay.antt) also requires a store at the destination for exactly that many bytes. Even a zero-length copy takes both turns. A fill takes just the store.

[ReplayMir.antt](src/ReplayMir.antt) combines the two batches of turns with `followed_by`. Its `intermediate` proof exposes the actual MIR state between them and preserves block separation across each batch. MIR checks the full ranges and records both accesses. The [MIR bulk operation](../../../../logic/semantics/denotation/src/Bulk.antt) reads the original bytes with their provenance before writing, so overlapping copies work in either direction. A `copy_nonoverlapping` on those same ranges fails the MIR check.

| Program | What replay checks | Wasm steps |
|---|---|---:|
| [Fill](../../../../tests/wasm/replay_bulk_fill.rt) | Both neighbors survive a six-byte fill | 158 |
| [Copy](../../../../tests/wasm/replay_bulk_copy.rt) | Three bytes from an offset in a different block | 183 |
| [Move](../../../../tests/wasm/replay_bulk_move.rt) | Overlap in both directions | 195 |
| [Empty ranges](../../../../tests/wasm/replay_bulk_zero.rt) | A zero-length copy followed by a zero-length fill | 126 |
| [Pointer](../../../../tests/wasm/replay_bulk_ptr.rt) | Dereference the copied pointer | 81 |
| [Mapping](../../../../tests/wasm/replay_bulk_map.rt) | Fill, copy and release with `--growth-bytes 65536 --growth-budget wasm` | 1,361 |
| [Equal bytes](../../../../tests/wasm/replay_bulk_equal.rt) | Changing either address or the count fails replay even when every byte stays 42 | 129 |

### Replaying atomic operations on one thread

```sh
./wasm.sh verify-mir tests/wasm/replay_atomic_add.rt build/add.wasm --stack-size 512 --expect 42 --fuel 105
```

In the absence of other threads, the [compiler](../src/intrinsics.rt) uses ordinary Wasm loads and stores for atomics. [ReplayEvent.antt](src/ReplayEvent.antt) checks their effective addresses and widths. For a read-modify-write operation the load starts a pending update. Only silent instructions may precede the matching store at the same call depth. The store consumes a **single** MIR atomic request. A failed compare-exchange still writes the old value in Wasm.

[ReplayMir.antt](src/ReplayMir.antt) chooses the most recent message. The MIR [progress lemma](../../../../logic/semantics/machine/src/Proofs/Progress.antt) proves that this choice passes over no write. The [world transition](../../../../logic/semantics/machine/src/World.antt) checks alignment, permissions, the message history and the requested ordering. [Atomics.antt](src/Atomics.antt) proves that the transition preserves disjoint live blocks for both acquire-release and sequentially consistent operations. A fence can take a MIR turn with the preceding batch even when it emits no Wasm instruction.

| Program | What the check covers | Wasm steps |
|---|---|---:|
| [Byte](../../../../tests/wasm/replay_atomic_bytes.rt) | Release store and acquire load in a static | 90 |
| [Stack](../../../../tests/wasm/replay_atomic_seq.rt) | Sequentially consistent operations on a local u32 | 147 |
| [Swap](../../../../tests/wasm/replay_atomic_swap.rt) | The old and new u64 values | 105 |
| [Add](../../../../tests/wasm/replay_atomic_add.rt) | A fetch returning 20 and a later read of 22 | 105 |
| [Compare-exchange](../../../../tests/wasm/replay_atomic_cas.rt) | A failed attempt followed by a successful update | 239 |

Replacing either access in `fetch_add` with a 16-bit operation preserves the returned value and all bytes in memory. Both files still exit 42 and fail replay. This argument assumes a single scheduled thread and does not justify interleavings with other threads.

### Refusing a frame reservation

[Trap.antt](src/Trap.antt) uses the same replay prefix as successful commands. At the end of the prefix the awake MIR thread must be about to reserve a frame. The Wasm caller depth and all live memory must still agree. The current Wasm instructions must compare the remaining stack with the requested size and enter the `unreachable` arm. The proof checks a representable stack pointer at or above the 1024-byte base and a strict shortage of room.

The guard takes seven steps and leaves the store unchanged. A successful exit at any other fuel is impossible because the machine preserves terminal outcomes. MIR permits `StepBy.exhausts` at this reservation. Scheduling that step yields `aborted stack_overflow`. [Termination.antt](src/Termination.antt) extends the resulting run fairly and proves that MIR allows the status `overflowed` with an empty trace. [OverflowCertificate](reference/src/Lib.antt) transports this result to the compiler's interpretation of the packed table and checks the whole file.

The recursive entry above uses the same source at four stack sizes. The test checks the instruction immediately before each outcome and compares interpreter, JIT and AOT diagnostics. Both a guard trap and a host exit of 134 can produce the same process status. Only the guard trap has an `unreachable` diagnostic.

| Stack bytes | Prefix steps | First terminal step | Outcome |
|---:|---:|---:|---|
| 0 | 1 | 8 | Refused entry frame |
| 16 | 29 | 36 | Refused first helper frame |
| 48 | 71 | 78 | Refused recursive base-case frame |
| 64 | — | 147 | Host exit 42 |

Changing the global read by the guard can preserve both trap and step count. The check rejects that change and also rejects a claim that an earlier guard failed when only a later one did. The proof covers explicit guest stack checks. Other traps, engine resource limits and the synthetic WASI finish frame remain outside this overflow rule.

### Proving silent divergence

[Serial.antt](src/Serial.antt) constructs a fair infinite MIR run from a relation that supplies a nonempty finite sequence of turns at every point. The only thread is awake and scheduled, its world has an empty trace and each step passes over no write. `fair_batches` expands every sequence into individual MIR steps in order. The clock advances at each turn. [Divergence.antt](src/Divergence.antt) requires the memory relation and one or more Wasm steps per sequence. Any invariant closed under this rule gives a simulation, a proof that Wasm is active at every fuel and an `Allows` witness for the continuously running behavior.

[Cycle.antt](src/Cycle.antt) constructs such an invariant from a finite prefix and a positive period. The driver accepts `--cycle PREFIX PERIOD` in Wasm steps with their sum bounded by `--fuel`. Replay checks the prefix from launch, then replays a full period from the resulting pair. Both complete states must return to the loop head, including locals, call stacks, memory and MIR access history. The first step of the period must schedule a MIR turn. The rule therefore excludes a halted or trapped fixed point. The driver can infer placements in the prefix and supplies no new allocations in the period. Loops with a growing access history need a different invariant.

| Compiled loop | Prefix | Period |
|---|---:|---:|
| Empty loop | 2 | 2 |
| Alternating branches assigning a local | 4 | 20 |
| Repeated call to a wrapping multiplication helper | 30 | 12 |
| [Loop with a live stack byte](../../../../tests/wasm/replay_loop.rt) | 26 | 2 |
| [Loop with repeated static lookups](../../../../tests/wasm/replay_static_loop.rt) | 9 | 2 |

The certificate checks the full file and the compiler's packed MIR semantics. Negative tests shorten the period, pair a looping file with terminating MIR and treat a stack trap as a fixed point. WasmEdge validation and one second of silent execution per mode provide independent smoke tests. Only the AnTT proof establishes divergence.

### Checking a complete scalar command

[Unary.antt](src/Unary.antt) specifies a pure `u32 → u32` call with one 16-byte guest frame and a cost that can depend on the input. The first call takes a literal. [Stages.antt](src/Stages.antt) lets the caller feed each result into another proved unary call or into a two-argument wrapping helper with a literal second operand. A finite list of these calls can mix both forms in any order. Each rule checks the MIR callee and the Wasm function at their respective indices.

[Entry.antt](src/Entry.antt) follows the MIR thread from entry, through each return continuation, to the final comparison. [Status.antt](src/Status.antt) checks the corresponding Wasm instructions. With `k` further calls pending, MIR writes the result to temporary `2 + k`. Wasm uses `local.tee` to store the word in the next ascending slot while leaving the same word on the operand stack. Induction preserves the saved frame pointer and proves that the next call consumes this word. The caller compares the final result with a literal using `==`, `!=` or unsigned `<`. It can join both branches before returning, return directly from each arm, or return early on a match and fall through on a miss.

[Command.antt](src/Command.antt) composes these steps into a simulation. The program needs `32 ≤ stack` and `1024 + stack < 2^32`. The two 16-byte frames are live together. Each subsequent callee reuses the space released by the previous call. The exit routine runs after `main` returns.

| Segment | Wasm model steps | MIR state reached |
|---|---:|---|
| Call `main`, reserve its frame and load the argument | 13 | Call the unary function with the return continuation installed |
| Run the first unary call | Callee cost | Resume with its result |
| Each additional unary call | 1 + callee cost on the previous word | Save the result and pass it to the next function |
| Each additional wrapping helper | 8 | Save the result, load a literal and call the helper |
| Compare and return | 14 with a join, 11 for direct or early returns | Return the selected byte to the initial thread |
| Call `finish` and either return from `_start` or terminate via `proc_exit` | At most 23 | Halt with that byte and an empty trace |

For a single `count(n)` followed by a join, the bound is `34 * n + 79` steps. For a chain, the proof constructs the intermediate arguments and adds each call's cost. For example, `count(count(2).wrapping_add(1)).wrapping_mul(3)` calls `count` on 2 and then 5. The final result is 90. With an early return the bound is `13 + 97 + 8 + 200 + 8 + 11 + 23 = 360` steps. The test compares 90 with 42 and falls through to a zero return. AnTT independently checks that the machine has no outcome at step 359 and returns normally at step 360.

A zero result restores the stack pointer and returns normally. A nonzero byte reaches the host exit unchanged. For any fuel, a successful exit has a matching fair MIR execution under `RattleBehavior.Allows`. The bound proves progress even if no earlier fuel reaches an exit. A separate Wasm theorem shows that below 32 bytes the guard in `main` or its callee traps within 21 steps. No successful MIR exit is claimed for a trap. The tests distinguish a stack trap from `proc_exit(134)` using the model outcome and WasmEdge diagnostics, since both give process status 134.

[File.antt](src/File.antt) checks a whole file using the same image, stack size and entry index as the simulation. WABT proposes the functions, names and disassembly. AnTT interns i32 and i64 signatures in discovery order, encodes the type and function sections, checks the single `proc_exit` import, table, memory, globals and exports, and re-encodes all bodies with their grouped i32/i64 locals and the name section. The proof assumes a validated module and faithful instantiation. [Active data segments](#loading-statics-and-active-data-segments) are checked for static commands. Additional imports, passive segments and general linking remain open.

Run `python3 -B tests/wasm/machine.py` from `rattle/` after building the Wasm compiler and AnTT. The test checks single and chained calls, all three return forms, wrapping across the `u32` boundary and a two-page memory. It checks the trap theorem with 0 and 16 bytes of stack. WasmEdge interpreter, JIT and AOT executions must agree with the model. The test pairs changed MIR with original Wasm and vice versa, and separately alters an intermediate operand, a tee destination, memory size, exit routine and custom sections. Every change preserves the observed status for the sample input 2 and must break the expected proof. This test generates its own certificates.

## Check Hello World

Use a source checkout with an [initialized WebAssembly compiler](../README.md) and AnTT. Run the following from `rattle/`. Set `ANTT` to an alternate checker path if needed. The default is `build/cargo/release/antt`.

```sh
./wasm.sh verify-mir examples/verified_hello.rt build/verified_hello.wasm
./wasm.sh recheck-mir examples/verified_hello.rt build/verified_hello.wasm
wasmedge build/verified_hello.wasm
```

[This program](../../../../examples/verified_hello.rt) requests one write of the 14 bytes `Hello, World!\n` to stdout, ignores the result and returns 0. With a full write these are exactly the bytes you will see. A short write, zero progress or an error also leads to exit 0. The claim assumes the call returns.

The [specialized lowering](../src/literal_write.rt) accepts this exact MIR shape with an immutable byte literal of length 1 through 64. It compares all five reachable functions, including the slice helpers and `start_for`, and checks the slice layout and static. It replaces that closed sequence with a straight-line `_start` importing only `wasi_snapshot_preview1.fd_write`. No guest frame is needed. The usual [`write_all` example](../../../../tests/programs/hello) and the [five demos](../../../../examples/WASM.md) are outside this fragment.

The kernel checks [`Refines`](hello/src/Verify.antt) for each file. The proof has three parts.

1. [Wasm.antt](hello/src/Wasm.antt) encodes the complete module and evaluates the same instructions. The call consumes the four operands from the stack. The evaluator reads the pointer and length from the active data segment, checks the vector, count slot, payload and page bounds, and obtains the requested bytes from memory.
2. [Host.antt](hello/src/Host.antt) projects the WASI errno and count into a Linux reply. On success the count must be at most the length requested. On failure the count slot is irrelevant. The projection maps missing rights to `EBADF`. The module drops the errno and never reads the count.
3. [Program.antt](hello/src/Program.antt) reifies the matching MIR. [Calls.antt](hello/src/Calls.antt) and [Machine.antt](hello/src/Machine.antt) follow the real MIR denotation through the static lookup, helper calls, Linux write and return. [Behavior.antt](hello/src/Behavior.antt) exhibits a fair run explaining the terminal request, reply and exit status under `RattleBehavior.Allows`.

## Check write_all

The [descriptor example](../../../../examples/verified_write_all.rt) returns 0 for `Ok(())` and 1 for `Err(_)`. The contract commands are deliberately separate from `verify-mir`. Each mode rejects an entry or report for the other scope.

```sh
./wasm.sh verify-write-all examples/verified_write_all.rt build/verified_write_all.wasm
./wasm.sh recheck-write-all examples/verified_write_all.rt build/verified_write_all.wasm
wasmedge build/verified_write_all.wasm
```

The [caller projection](../src/write_all.rt) checks the packed MIR of the entire entry, including the slice, descriptor, result switch and cleanup call. It accepts an immutable literal of 1 through 64 bytes. The specialized loop imports `fd_write` and `proc_exit`. AnTT checks [`Refines`](whole/src/Verify.antt) for the complete file against the descriptor contract.

| Host reply | Next action |
|---|---|
| Positive count within the request | Advance by that many bytes. Return 0 when the suffix is empty. |
| WASI `EINTR` (27) | Retry the same suffix. The Linux projection gives `EINTR` (4). |
| Zero progress or any other error | Stop with status 1. Ignore the count on an error. |
| Count exceeding the request | Reject with status 1. The host contract rules this out. |

[Module.antt](whole/src/Module.antt) encodes the instructions that [Machine.antt](whole/src/Machine.antt) evaluates. The evaluator checks both aligned stores to the vector, the call arguments, the count load, 32-bit arithmetic and the branch depths. For any live cursor the request contains the entire remaining suffix. The Linux write table permits each translated reply.

[Trace.antt](whole/src/Trace.antt) proves the loop invariant for arbitrary finite sequences of permitted replies. A successful trace satisfies `WritesOn` with no bytes left. Concatenating the acknowledged prefixes yields exactly the original bytes. A failed trace satisfies `GivesUp` and leaves a nonempty suffix. For a payload of length N, fewer than N non-interrupted replies can have occurred while the loop is still running. Termination requires returning host calls and only finitely many interruptions. There is no retry cap.

The [checker](../../../cli/wasm/checker.py) compares the standalone [contract definitions](whole/src/Contract.antt) with [the library's definitions](../../../../library/std/specs/System/Io.antt) before checking a certificate. This scope trusts the projection of the caller, the [function's I/O contract](../../../../library/std/src/io.rt) and cleanup of its result. It leaves the library's MIR machine steps, source contract verification and the buffered `stdout().write_all()` implementation open. The report records `mir_execution_checked: false`.

## Check a constant return

```sh
./wasm.sh verify-mir tests/prover/claims/total:total build/total.wasm
./wasm.sh recheck-mir tests/prover/claims/total:total build/total.wasm
wasmedge build/total.wasm  # exits with status 3
```

This case accepts an exact MIR entry returning any constant `u8`. It needs enough engine resources for the three functions and at least 16 bytes of guest stack after rounding.

[Constant.antt](src/Constant.antt) constructs a one-function crate from that projected entry, checks its MIR types and headers, and proves `IsVerified` for a fixed contract. The program makes no system calls, cannot panic and returns the projected byte on success. Its four scheduled turns enter the function, reserve the frame, return and halt. Each turn reduces a rank, including an early refusal at the reservation. Pauses preserve the rank, so a fair run must end. The `kept` theorem transfers this contract through `Contract.verified` to the exact module's sampled behavior. The report sets `projected_contract_checked`. The [projection](../src/lib.rt) and the identification of the original entry remain trusted.

## Build and recheck

Each command pair accepts a source file or a target, with an optional `--stack-size BYTES`. The first writes the checked bytes and an adjacent `.proof.json` only after a fresh AnTT verdict. The second rebuilds the MIR, checks the bytes **on disk** against a newly generated theorem, then compares the module and report with the rebuild. Use the same options. The checker never executes a proof from the report. Treat a missing or mismatched report as a failed recheck. The SHA-256 values identify the inputs and module for auditing.

All checks assume a single thread without foreign code. The pure Linux theorem permits arbitrary valid inputs that the program never reads. Replay supports [successful page mappings](#replaying-a-compiled-page-mapping). Crate names are limited to 128 UTF-8 bytes. The constant and specialized write checks require a nonzero stack and modules of at most 512 bytes. Replay accepts a zero stack for a guard refusal and bounds the saved file by the size of the fresh candidate. Ordinary `./wasm.sh INPUT OUTPUT` and the prebuilt SDK still skip verification.

## First milestone

- [x] **Model the exit path.** [`finish_shows_return`](src/Lib.antt) relates the effect of [`finish`](../../../../library/wasi/src/start.rt) to MIR's `Shows`. Zero restores the stack pointer and returns normally. Every nonzero byte reaches `proc_exit` unchanged. The separate `traps_without_room` lemma covers insufficient space.
- [x] **Relate emitted bytes to the model for each accepted module.** [Module.antt](src/Module.antt) encodes a closed instruction sequence and all sections, including type and function indices, globals, exports and names. [Execution.antt](src/Execution.antt) launches the shared machine at `_start`. The kernel checks equality of the complete file with this encoding and computes the result. A trap or exhausted evaluator cannot establish the required exit status.
- [x] **Exhibit a matching MIR run.** [Mir.antt](src/Mir.antt) uses Rattle's denotation of the reified entry, calls it from the initial state, reserves its frame, returns and halts. [`Refines`](src/Lib.antt) includes the encoding equality, successful execution and a fair MIR run explaining the terminal observation under `RattleBehavior.Allows`. The observable trace is empty and the status is the returned byte.
- [x] **Check the claim in CI.** [proofs.py](../../../../tests/wasm/proofs.py) checks the library and a false exit claim. [certificates.py](../../../../tests/wasm/certificates.py) builds and rechecks real modules for 0, 3 and 255, then changes the constant, guard, calls, import, trailing bytes and report. [finish.py](../../../../tests/wasm/finish.py) separately exercises the 0 and 16 byte stack boundaries in WasmEdge interpreter, JIT and AOT modes.
- [x] [Preserve all replay outcomes under function-table extension](#extending-the-mir-function-table), including static initialization and the full sequence of observations.
- [x] Preserve existing external definitions with [`Compatible`](src/Transport.antt) while adding functions and platform rows.
- [x] [Transfer a linked MIR contract](#inheriting-a-verified-mir-contract) to every sampling of a silent replay, given native correctness for the same entry.
- [x] [Prove the projected constant entry's contract](#check-a-constant-return) with the native MIR type checker and all-schedules semantics.
- [x] [Check the application unit](#checking-the-application-unit) and transfer replay to its complete function table with projected imports.
- [x] [Link local MIR units](#linking-local-mir-units) with their full declarations and native static order for every replay outcome.
- [x] [Prove total contracts for pure linked MIR](#proving-a-total-contract-for-linked-mir), including calls between crates, finite loops and recursion.
- [x] [Transfer input-specific Linux loader guarantees](#inheriting-a-verified-mir-contract) given a native verdict and a loadable input for a pure route.
- [x] [Prove the Linux loader contract](#proving-the-linux-loader-contract) for every valid input to a pure program with no statics of its own.
- [x] [Preserve the full execution for every valid Linux input](#proving-the-linux-loader-contract), including fair scheduling, the observation clock and both page budgets, on pure routes without program statics.
- [ ] **Link source contracts and whole-program proofs.** Match a specific verified source build to the entry projection, account for additional declarations and statics, and consume its native verdict.

## Trust boundary

The [existing trusted base](../../../../docs/THREAT_MODEL.md#what-is-trusted) applies. In particular, trust the frontend and the [MIR projection](../src/lib.rt) to identify the unique entry, check every local and statement, and discard only unreachable items. The [compiler](../../../cli/wasm/src/main.rt) reads the same MIR units for that projection and candidate generation. The [proof driver](../../../cli/wasm/verify.py) supplies the numeric constants, bytes and stack bounds to AnTT. The internal bootstrap link step uses `--unproved` to produce a private candidate. Its output alone carries no guarantee.

Assume successful instantiation, sufficient engine resources, agreement of the binary grammar and instruction model with WebAssembly, and faithful execution by WasmEdge. A normal return from `_start` counts as success. The constant path includes the generated exit code from [`library/wasi`](../../../../library/wasi) and assumes `proc_exit` terminates with the supplied status. The specialized write path assumes the host honors the buffer and reply contract above. Its error table defines how to observe replies. Proving the general runtime implements that projection remains open. Engine correctness, including interpreter, JIT and AOT correctness, belongs to phase two.

## Extending coverage

- [x] [Check the single-buffer write contract](write/src/Lib.antt) against the Linux syscall table used by MIR. Given a nonempty buffer with representable fields and matching memory, the model preserves the requested length. It admits partial writes, zero progress and translated Linux errors, including the mapping of missing rights to `EBADF`. A successful count larger than the request is rejected.
- [x] Connect the specialized `fd_write` module to the MIR trace for [Hello World](#check-hello-world). [hello.py](../../../../tests/wasm/hello.py) checks real modules, compares the ordinary build in all three modes, exercises the two length limits and rejects altered inputs, files and reports.
- [x] Prove the [descriptor write_all contract](#check-write_all) for the specialized loop. [write_all_host.c](../../../../tests/wasm/write_all_host.c) feeds the same scripted replies to this module and an ordinary build of the example under WasmEdge.
- [ ] Relate all iterations to the MIR machine and prove the general [WASI write implementation](../../../../library/wasi/src/files.rt). Cover the buffered path with its locking and flush behavior.
- [x] Run the ordinary constant-return build through the shared i32 machine and require its simulation in every constant certificate.
- [x] Prove wrapping arithmetic and instantiate the rules on ordinary compiled helpers.
- [x] Relate scalar assignments and unsigned comparisons to stack and local operations. Compose a guard with two direct arithmetic call sites through their join.
- [x] Relate block and loop entry, a normal back-edge and a break through a conditional to the MIR loop continuation.
- [x] Prove the [counted loop invariant](#counted-loops-and-a-complete-function-call) across both guards, the selected call, the decrement and the next visit. Connect initialization and the final return to a simulation of the complete `count` call.
- [x] [Decode the compiler's packed MIR](#from-packed-mir-to-the-call-theorem) for `count` and its three callees. Check the bodies, local layout and function table used by the instruction rules.
- [x] [Compose the `count` call with its caller, entry and exit paths](#checking-a-complete-scalar-command). Check the complete scalar module and prove the observed result.
- [x] [Compose chains of unary and binary calls](#checking-a-complete-scalar-command) with result forwarding, three comparisons and joined, direct or early returns.
- [x] [Check each packed function against the compiler's reference MIR semantics](#checking-against-the-compilers-mir-semantics) and transport the scalar command proof to that source.
- [x] Define a reusable MIR state and Wasm state invariant for execution simulations.
- [x] Define the explicit MIR block and provenance pointer boundary for Wasm32 linear memory.
- [x] Require disjoint memory images at simulation synchronization points.
- [x] [Relate a failed guest stack guard](#refusing-a-frame-reservation) to a permitted MIR frame refusal and prove that the command has no successful exit at any fuel.
- [x] Match one-, two-, four- and eight-byte MIR stores and loads with [Wasm instruction steps](src/ByteAccess.antt), including the access history, little-endian word decoding and preservation of unaffected bytes.
- [x] [Derive the memory requests from a compiled entry with a mutable byte](#checking-a-compiled-stack-slot). Prove allocation at the frame base, both stores, the load, release and return from the initial machine states.
- [x] [Check two live slots in one compiled frame](#checking-two-live-stack-slots), including four-byte stores and a load at offset 4, preservation of a neighboring byte and both outcomes of a full-word comparison.
- [x] [Preserve a live caller byte and its pointer](#keeping-a-caller-pointer-across-a-nested-call) across a direct call that allocates, overwrites, reads and releases a separate stack block.
- [x] [Preserve multiple live caller blocks](#preserving-live-blocks-across-a-chain-of-calls) across finite chains of direct calls. Prove the stack requirement, execution bound and short-stack trap by induction.
- [x] Check [split aggregate loads and stores](#copying-an-aggregate-across-live-blocks) against one MIR history entry per request.
- [x] Generate and recheck [execution reports](#replaying-a-compiled-command) for exits, refused frames and silent cycles.
- [x] Infer the execution length and aligned stack placements for supported closed programs, including multiple live slots in recursive frames.
- [x] [Replay a frame with multiple allocations](#replaying-a-compiled-command) across branches and recursive direct calls, including a computed exit byte.
- [x] Relate the dynamic array place in the projected fixture to Wasm effective addresses and prove when its in-block offset preserves the access.
- [x] [Replay variant reads and switches](#following-a-switch), including branch tables and constant choices.
- [x] [Check unsigned integer operations](#checking-integer-operations) across 32-bit and 64-bit operands.
- [x] [Resolve generic direct calls](#resolving-generic-calls-and-raw-pointers) across multiple specializations and interleaved runtime calls.
- [x] Replay raw pointer arithmetic, exposed addresses and unaligned loads and stores.
- [x] [Check named type layouts](#checking-named-type-layouts) for stack, static and mapped aggregates, including nested generic fields.
- [x] [Rebuild the function table](#taking-a-function-address) and check scalar function pointers passed across direct calls.
- [x] [Call through a function pointer](#calling-through-a-function-pointer) and reuse direct-call simulation paths after a checked table lookup.
- [x] [Resolve static trait methods](#resolving-static-trait-methods) against checked impl declarations, including associated types and supertraits.
- [x] Exercise two independently computed `usize` operands in the projected fixture and carry their strict addition into the dynamic `Element` address.
- [x] Execute the computed-array body in the Wasm machine model, including the minimal i64 address instruction subset.
- [x] Extract the computed-array fixture's complete MIR request sequence through its stack release and return.
- [x] Extend the memory transition model with eight-byte little-endian store and load effects.
- [x] Exercise an eight-byte computed-pointer store through the generic `ByteAccess` transition.
- [x] Certify the complete dynamic-array run from the compiler's packed MIR to the exact Wasm file, including the computed byte returned to the host.
- [x] Link a variable function list with [mixed i32 and i64 signatures](#passing-wide-values-across-calls) and locals into the full `proc_exit` binary. Check the code of both branches on each build.
- [x] Check [small aggregate parameters and results](#passing-aggregates-across-calls), including zero-sized values, mixed widths and returned pointers.
- [x] [Relate indirect argument and result slots](#passing-large-values-through-memory) for aggregates larger than 32 bytes to MIR values.
- [x] [Replay bulk copies and fills](#copying-and-filling-mir-byte-ranges) while preserving individual MIR accesses.
- [x] [Replay atomic operations on one thread](#replaying-atomic-operations-on-one-thread) with the MIR message history.
- [x] [Prove return and overflow bounds](#proving-bounds-for-recursive-calls) for pure calls that descend one rank at each recursive branch.
- [x] [Compose proved calls with replay](#composing-replay-with-call-proofs) across live memory and multiple call sites in a returning command.
- [x] [Compose a stack refusal with returning calls](#composing-replay-with-call-proofs) and derive the overflow behavior of the complete command.
- [x] Reuse the recursive hypothesis for [multiple children of the same rank](#proving-bounds-for-recursive-calls), including a compiled two-child helper and its stack refusal.
- [x] Prove recursive calls with [children of different ranks](#proving-bounds-for-recursive-calls), including the exact cost and stack refusal on the deepest branch.
- [x] [Carry memory changes through recursive calls](#proving-bounds-for-recursive-calls), including a compiled leaf store through a mutable reference and a refusal before the write.
- [x] [Allow effects on the way down](#proving-bounds-for-recursive-calls) and prove how a refused child preserves earlier writes.
- [x] Prove [indexed stores](#indexed-writes-through-a-mutable-borrow) to multiple offsets of a borrowed byte array during descent and unwinding.
- [x] Prove argument recovery for any positive number of borrows and check [compiled stores to two independent arrays](#writing-to-two-borrowed-arrays).
- [ ] Derive summaries for arbitrary computed places beyond the supported scalar and indexed byte stores.
- [x] [Check thread-local lookups](#looking-up-thread-local-storage) on one thread, including first use and reuse across calls.
- [x] [Load static declarations and active data segments](#loading-statics-and-active-data-segments) for ordinary compiled commands and match the initialized memory before replay.
- [x] [Resolve references between statics](#following-pointers-between-statics), including nested initializers, repeated pointers and cycles.
- [x] Check [static addresses from codegen](#following-pointers-between-statics) independently of projection order.
- [x] [Split initial memory checks](#checking-large-static-objects) and reuse the image proof for unchanged statics.
- [x] [Prove the repeated array encoder](#loading-repeated-arrays) equivalent to loading the original MIR statics.
- [x] [Preserve the static image across stack writes](#preserving-statics-across-writes) and check every intermediate Wasm memory.
- [x] [Relate memory growth to fresh MIR mappings](#growing-linear-memory-and-mapping-fresh-pages), including the explicit refusal event.
- [x] [Replay a successful page mapping](#replaying-a-compiled-page-mapping) through the ordinary compiler and runtime.
- [x] Replay whole-block release and reuse at the same address with fresh provenance.
- [x] [Replay remapping](#resizing-and-moving-a-mapping) with and without relocation, including refusal.
- [x] [Release part of a mapping](#releasing-part-of-a-mapping) and preserve the original provenance of remaining pages through reuse.
- [x] [Account for observable capacity refusals](#checking-memory32-capacity-refusals) before host growth, including multiple requests and static operands.
- [x] [Check host growth against MIR usage](#checking-host-growth-against-mir-usage) at every running snapshot, including successful mappings between refusals.
- [x] [Combine separate byte range checks](#splitting-the-memory-checks) into a full replay proof for a live Wasm page.
- [x] Include growth requests made during remapping in the cumulative host ledger.
- [x] [Bound the difference between 4 KiB and 64 KiB page budgets](#allowing-whole-wasm-pages) for cumulative host growth.
- [x] [Compute finite MIR trees](#computing-finite-mir-executions) and replay the compiled creation, inspection and drop of an empty vector.
- [x] [Check heap memory between moves](#checking-heap-memory-between-moves) and replay allocation, dereference and drop of a box.
- [x] Replay vector growth and drop, including discovery of [widening multiplication helpers](#checking-integer-operations).
- [ ] Prove the higher-level heap allocator correct for arbitrary request sequences.
- [x] [Observe the whole pure execution](#observing-the-full-execution) through one fair MIR run for every nondecreasing, unbounded sampling of the Wasm machine.
- [x] [Prove silent divergence](#proving-silent-divergence) for productive serial invariants, including replayed cycles with branching, calls and live memory.
- [ ] Define how other traps, resource refusals, observable infinite executions and scheduling relate to MIR. Restrict claims to supported programs until the serial scheduler can justify the required progress properties.

## Reproduce the checks

```sh
python3 -B tests/wasm/proofs.py
python3 -B tests/wasm/certificates.py
python3 -B tests/wasm/machine.py
python3 -B tests/wasm/hello.py
python3 -B tests/wasm/write_all.py
python3 -B tests/wasm/finish.py
```

The Bazel targets under `//compiler/backend/wasm/refinement` are `:refinement_test`, `/write:write_test`, `/hello:hello_test` and `/whole:whole_test`. The [workflow](../../../../../.github/workflows/wasmedge.yml) builds AnTT from source. Integration requires the proof job and checks each module with that checker. It saves each sample module with its report in the `verified-hello` and `verified-write-all` artifacts. The [local suite](../../../../tests/wasm/check.sh) runs the proof checks when AnTT is installed or `ANTT` is set. All verification commands require AnTT.
