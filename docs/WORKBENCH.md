# The matching workbench

Twelve `xbx` commands for the last part of matching a function: the unit
compiles, the difference is small, and the question is which spelling makes
the compiler emit retail's bytes. The workbench scores variants of a unit
against retail without touching the tree, explains the difference, remembers
every variant it has scored, and can search source rewrites on its own. Four
of them (`callsites`, `calls`, `frame`, `blocks`) read retail's evidence
outside the function's body: see [Strategies outside the body](#strategies-outside-the-body).

`xbx match` and the merge gates stay the judge of what matches. The workbench
compiles and compares through the same code (`xbx.match.check`), so `MATCH`
here means what it means there.

## Requirements

What `xbx match` needs, and nothing else: the project's `xbx.toml`, your own
copy of the retail executable, the pinned compiler (under Wine on Linux), and
capstone. The ledger is SQLite from the standard library.

Run the commands from anywhere inside the project. The settings are the
project's (`xbx/project.py`):

| variable | default | used for |
| --- | --- | --- |
| `XBX_ROOT` | the nearest directory with `xbx.toml` | the tree to work on |
| `XBX_OUT` | `<root>/build/xbx` | variants, the ledger `xbx.db`, the corpus index, search results |
| `XBX_TOOL_TIMEOUT`, `XBX_TOOL_ATTEMPTS` | 120, 3 | seconds per compiler run and how often it is retried (`search` uses 30 seconds unless the variable is set) |

Nothing limits memory or the number of jobs for you. Every command compiles
one variant at a time; one compile takes a second or two and little memory.

## Layout

| file | what |
| --- | --- |
| `xbx/workbench/cli.py` | the workbench commands |
| `xbx/workbench/scorer.py` | one path: write the variant, compile and compare it (`match.check`), measure, record |
| `xbx/workbench/asm.py` | one disassembler and one normaliser with masking levels |
| `xbx/lockstep.py` | the lockstep instruction comparison |
| `xbx/workbench/metrics.py` | the metric vector of a variant |
| `xbx/workbench/ledger.py` | the SQLite record of every variant |
| `xbx/workbench/classify.py` | diagnosis: difference classes, register map, observations, side-by-side |
| `xbx/workbench/corpus.py` | index of the retail code of every matched function |
| `xbx/workbench/mutators.py`, `local_mutations.py`, `permute_lib.py` | source rewrites of a function body: the techniques below as enumerations, and random-sampled mutations |
| `xbx/workbench/static_order.py` | the parameter order of a static function, changed with its calls |
| `xbx/workbench/levers.py` | rewrites taken from the levers the jsrf-decomp lanes found by hand |
| `xbx/workbench/legal.py` | what review accepts: refuses a candidate that adds a banned form |
| `xbx/workbench/steering.py` | the mutators `--fakematch` adds: one-pass loops, volatile reads and locals, copies |
| `xbx/workbench/equiv.py` | whether a rewrite does what its start does (symbolic paths: stores, calls, returns) |
| `xbx/workbench/riders.py` | the sweep for callee bodies that have to be in the same unit |
| `xbx/workbench/search.py` | beam search over those rewrites; `search-all` over a list |
| `xbx/workbench/mine.py` | the kinds of source change that came with matches in ledgers |
| `xbx/workbench/evidence.py` | retail's evidence outside the body: call-site argument setup, call sets, stack cells, global blocks |

## Variants

A variant is the full text of a unit file: the `/* cflags: */` and
`/* sym: */` lines, the declarations, and the one function named
`func_XXXXXXXX`. Write it anywhere outside the source tiers; the convention is
`<XBX_OUT>/<addr>/name.cpp`. The workbench compiles its own copy of the text in
`<XBX_OUT>/<addr>/` with the project's flags and include directories, and
keeps it there as `v_<hash>.cpp`, so the tree is never edited while you
experiment, and several people or agents can work on one checkout.

A header change cannot be tried from a variant file: paste the changed
declarations at the top of the variant instead.

## The numbers

Every variant gets a vector, not one number:

- `MATCH`: `match.check` proves the unit under the gate's rules: every byte of
  the function equals retail's, every relocation resolves to the address
  retail holds, and nothing unverified rides along in the object. It is not a
  byte compare with the address fields masked.
- `lock`: the lockstep count plus the length difference in bytes. Both sides
  are decoded from offset 0 and compared instruction by instruction with no
  alignment, so one instruction inserted early counts everything after it.
- `dist`: aligned edit distance between the two instruction listings,
  registers kept.
- `sem`: multiset difference of the instructions with registers, stack slots
  and labels masked: operations one side has and the other lacks, whatever
  their order.
- `frame`: our prologue's `sub esp` minus retail's.
- `first`: retail offset of the first aligned difference.

Steer by `sem` and `dist`, confirm by `lock`, and let `xbx match` be the
judge. `sem` falling means the right operations are appearing; `dist` falling
with `sem` at 0 means the order and the registers are converging; `lock` can
jump either way while both improve, because it is positional.

All of `lock`, `dist` and `sem` can be 0 without a `MATCH`: the instructions
are retail's and something else is not (a call or a global that resolves to
another address than retail's, a constant, a size, a leftover `/* sym: */`
line). `score` and `diff` print each such problem on a line starting with `!`;
no rewrite of the body fixes those.

## Commands

ADDR is hex, with or without `0x`.

| command | example | what it prints |
| --- | --- | --- |
| `score ADDR [FILE...]` | `xbx score 00011070` | the vector of the tree's unit, or of each variant file given, and the problems under it (`-q`: one line each) |
| `diff ADDR [FILE]` | `xbx diff 00011070 build/xbx/00011070/a.cpp` | vector, difference classes, retail-only and ours-only instructions, the retail-to-ours register map, observations, then the aligned side-by-side (retail left, `!!` = differs) |
| `try ADDR VARIANTS.txt [--start BASE.cpp]` | `xbx try 00011070 build/xbx/00011070/v.txt` | one line per variant. Variants are separated by a line of `=====`. Each is a complete unit text, or, with `--start`, a replacement for the function's body that is put into BASE.cpp (with or without its outer braces). `-v` adds each variant's problems |
| `history ADDR` | `xbx history 00011070` | the best variants in the ledger, with their files |
| `triage [ADDR\|FILE...] [--owner P] [--limit N]` | `xbx triage --owner game` | the `diff` header of every unit of the non-matching tier (or of the addresses and unit files given), best first |
| `idiom ADDR [FILE]` | `xbx idiom 00011070` | each instruction only retail has, looked up in matched functions of the same owner: read their source for the spelling |
| `exemplars ADDR [FILE]` | `xbx exemplars 00011070` | matched functions whose retail code contains retail's sequence at each divergent region, and the nearest matched functions overall |
| `search ADDR [--start F] [--also F...] [--ancestors N] [--time-limit S] [--beam N] [--seed K] [--only m1,m2]` | `xbx search 00011070 --time-limit 600` | beam search over the source rewrites; improvements are reduced to the hunks that matter and written to `<XBX_OUT>/<addr>/search/` |
| `search-all --list FILE [--budget S] [--workers N] [--wrap CMD]` | `xbx search-all --list park.txt --budget 300 --wrap 'memgate --need 1 --'` | one search per line of FILE (`ADDR [START_FILE [ALSO_FILE...]]`, the extra files passed as `--also`), N at a time, then `<XBX_OUT>/search-all/summary.txt` (and `.json`): matches first (tagged ones after the clean ones), then by dist removed, with the best file, any hint that the difference is outside the body, and any declaration conflict |
| `riders [ADDR...] [--workers N] [-v]` | `xbx riders --workers 4` | the functions that get closer, or match, when the compiler can see the body of a function they call, best first. The composed source is a probe, never a unit (`--show ADDR CALLEE...` prints it): write a hit by hand with one set of types. A callee marked `n` is not matched yet |
| `mine --db DB [--db DB...] [--json OUT] [--top N]` | `xbx mine --db build/xbx/xbx.db` | every text in the ledgers paired with its nearest earlier text of the same function, each pair's change classified (statement order, declaration moved, compare flipped, local added or inlined, ...), the kinds ranked by the matches they came with, and the search mutators' success rates |
| `callsites ADDR [--top N]`, `calls ADDR [FILE] [--window N]`, `frame ADDR [FILE]`, `blocks ADDR [FILE]` | `xbx calls 00011070` | retail's evidence outside the body: see [Strategies outside the body](#strategies-outside-the-body) |

`xbx asm ADDR` prints the retail listing with nothing masked and each address named.

The fastest way to use `score` and `try` is to generate a family of variants
with a few lines of Python (`itertools.product` over independent choices) and
score them in one call. The ledger answers a repeated text at once.

### What `diff` prints

    00011070 build/xbx/00011070/a.cpp size 47  lock    1  dist    1  sem   2  frame +0  first +0xc
      classes: semantic   frame retail 0x0 ours 0x0
      ! code differs: 1 bytes, first at +0xc
      retail only: js L x1
      ours only:   jl L x1
       0000 push esi                                       | 0000 push esi
       0001 mov esi, ecx                                   | 0001 mov esi, ecx
       ...
       0007 mov eax, dword ptr [esi + 4]                   | 0007 mov eax, dword ptr [esi + 4]
       000a test eax, eax                                  | 000a test eax, eax
    -- semantic
    !! 000c js L26                                         | 000c jl L26
       000e call ADDR                                      | 000e call ADDR
       0013 mov eax, dword ptr [esi]                       | 0013 mov eax, dword ptr [esi]
       ...

The header is the function, the file, the function's size in the function
table and the vector; `triage` prints the lines down to the `HINT:` lines for
each unit. In the listing an address reads `ADDR` (the target of a call, a
global), a branch target inside the function `L<offset>`; everything else is
as the disassembler prints it. Lines starting with `!` are the problems
`xbx match --strict` reports for the same text.

The classes (a function can carry several):

| class | meaning |
| --- | --- |
| `semantic` | operations one side has and the other lacks |
| `width` | the gap is `movsx`/`movzx`/operand size only |
| `fold` | retail keeps an `fdiv`/`fmul`/`imul`/shift/`lea` that ours folded, or the reverse |
| `stack` | the prologue's frame differs |
| `regs` | the same operations in different registers (the register map says which) |
| `schedule` | the same instructions in a different order |
| `convention` | retail takes a value in a register at entry and ours takes none there |

`REGISTER INPUTS [...]` after the frame lists those registers. `ecx` is `this`
of a member function (ours takes `ecx` when the unit declares its function as
a member; the decorated name in the object says so), `ecx` and `edx` are the
register arguments of `__fastcall`. `eax`, `ebx`, `esi` and `edi` come from the
`conv` column of the function table: registers no standard convention passes
arguments in. A declaration cannot ask for those; the workbench reports them
and does nothing about them.

`HINT:` lines are observations: what the two listings show and the source
shape that has been seen to produce retail's side. They are leads, not
instructions.

### search

`search` takes the unit in the tree (or `--start FILE`), and works on the body
of its `func_XXXXXXXX` only; the rest of the unit is carried along unchanged.
The rewrites read a body whose block braces stand on their own lines, so the
body is first put in that form (the search checks that this does not change
the score, and keeps the body as written if it does). The results are
therefore in that brace style: carry the change into the unit by hand.

- Candidates come from the enumerated techniques (`t1_inplace`, `t2_byref`,
  `t4_decl_move`, `t4_arg_local`, `t4_member_local`, `t5_tail_dup`, `t7_base`,
  `t9_width`, `t11_constref`, `t11_member_alias`, `sse_splat`, `loop_forms`,
  `loop_cursor`: the numbers are those of "Source techniques" below) and from
  mutations sampled at random (`up_*`: operand swaps, statement moves,
  temporaries introduced and inlined, loop and branch forms) and from the
  levers of `levers.py` (`split_expr`, `merge_expr`, `fold_init`,
  `swap_operands`, `swap_stores`, `else_unwrap`, `else_wrap`, `return_chain`,
  `tail_into_arms`, `tail_out_of_arms`, `mask_split`, `case_order`, `unroll`,
  `post_increment`, `signedness`, `decl_order`, `if_to_switch`, and the
  hand levers below). `--only` restricts the search to the mutators named.
- Three more plain rewrites: `update_to_local` and `local_to_update`
  (`x -= y;` <-> `T next = x - y;` with x read as next from there on),
  `t2_address` (the address a call takes of a local, through an inline
  helper), and `static_order` (the parameters of a static function the unit
  defines, in another order there and at every call; only for one called from
  this body alone). In the log such a call carries the order in its name,
  `f__o10(b, a)`; the files written have the plain name.
- The hand levers the jsrf-decomp lanes found, each both ways and each read
  by `equiv.py`:
  - `zero_fill`: a zeroing `for` over an array <-> `memset(a, 0, sizeof(a))`
    (`N * sizeof(a[0])` when no declaration gives N; a per-element memset for
    elements that are not scalars). The loop counts as one more memory
    reference than the memset, which flips the base/index order of later
    `[base+index]` operands in some functions (jsrf 121980, 45B70).
  - `zero_rows`: `for (j...) memset(a[j], 0, sizeof(a[j]));` <-> one memset
    of the whole 2-D array (the row size may be its byte count).
  - `copy_fill`: a copy loop `d[i] = s[i]` <-> `memcpy(d, s, sizeof(d))`, and
    a struct copy `d = s;` <-> `memcpy(&d, &s, sizeof(d))` (same types).
  - `split_expr` / `merge_expr` (above) give `a = b * k;` <-> `a = b; a *= k;`
    and `x = a * k + c;` <-> `x = a * k; x += c;`.
  - `else_wrap` / `else_unwrap` (above): the code after an `if` that returns
    in an `else`, and back; `else_if_chain`: `else { if ... }` <-> `else if`.
  - `sign_test`: in a condition, `x < 0` <-> `x & 0x80000000` and `x >= 0`
    <-> `!(x & 0x80000000)`, only where x is a signed 32-bit int or long by
    its declaration (the `& 0x80000000` form gives `test; js/jns` where the
    compare gave `cmp; jl/jge` against a zero register).
  - `found_flag`: a tail repeated at the end of some arms of an if <-> a flag
    set in those arms and one `if (found) { tail }` after it.
  For these, `equiv.py` reads memset/memcpy whose extent the text tells, a
  counted fill or copy loop and a run of element stores `a[0] = 0; ...` as
  one form, resolves a whole-array `sizeof` from the unit's declarations
  (`equiv.array_table`), and reads `x & 0x80000000` as `x < 0` in a
  condition when the declared type of x is a signed 32-bit integer
  (`equiv.Facts`, which the search builds from the unit and its headers). A
  memset/memcpy counts for `legal.py` as a store to what it fills, and the
  search declares `memset`/`memcpy` before the function when the unit does
  not.
- `--fakematch` adds the steering mutators of `steering.py`, for a unit that
  will carry a `// FAKEMATCH:` note. None of them changes what the code does,
  and `equiv.py` checks that like any other rewrite:
  - `one_pass_loop`: `for (int pass = 0; pass < 1; pass++)` round one
    statement or a run of them, or empty before a statement (a block of its
    own until late; runs also with a flag, `while (!once)`). Made at every
    statement, not first near the difference: jsrf 178A00, 75D00, CFB40 and
    1BB410 matched with one, some of them far from what differed.
  - `volatile_read`: one read of a scalar through `*(T volatile *)&place`,
    which is then loaded there and shared with no other read (a loop's test in
    C3860, the first read of an escaped local in 17BC00, one operand of a
    float sum in B46E0).
  - `volatile_local`: a local kept in memory (`T *volatile p` for a pointer).
  - `volatile_pair`: two volatile reads in one statement, of two places or of
    one place it reads twice.
  - `slot_copy`: a parameter loaded once, at entry, into a local that takes
    its place (`T x_slot = *(T volatile *)&x;`).
  - `plain_read`: one read of a volatile local that goes round its volatile
    (`*(T *)&x`), alone or together with making the local volatile.
  - `float_bits`: a float copied as its bit pattern (`*(int *)&a = *(int
    *)&b;`). The owner's fakematch list does not name this form, so a match
    with it is tagged `MATCH UNLISTED` and the log says to report it before a
    PR.
  - A function called through a cast to another type is refused in every mode:
    it is an untruthful declaration of the callee, written at the call.
  - `alias_temp`: a value read through a second local, in one statement or to
    the end of the block.
- Each candidate must pass two checks before it is compiled. `legal.py`
  refuses what review would refuse when the candidate has more of it than the
  start: `goto`, `volatile`, inline asm, `naked`, `noinline`, `#pragma`,
  static data, bare `{}` blocks, redundant parentheses, alias temporaries (a
  new local set to a bare name, a one-use reference or pointer), a dropped
  call or store, a statement written twice, a statement that does nothing.
  `equiv.py` runs the start and the candidate symbolically along every path
  (locals replaced by their values, memory reads tagged by what was stored
  before them) and compares, for every assignment of the conditions, the
  stores, the calls with their arguments and the return value; a candidate
  it shows to differ is refused (`refused as not equivalent` in the log).
  Loops are compared as opaque effects except short constant ones, which are
  unrolled, and loops that a flag or a constant ends after one pass, which are
  their body. `volatile` does not change a value, `*(T *)&x` is x when T is
  its type, and a call that takes a local's address (or takes it by reference,
  by the unit's declarations) may write it. Reading a body has fixed bounds in
  time (5 s in a search) and in the nodes and size of its values: past them it
  counts as not provable, never as equivalent. Where one check of the start
  takes over 0.5 s, a candidate is checked only where it differs from the one
  it is made from, and as a whole (60 s) when it scores better than all before
  it or is the MATCH.
  A value put in a narrower place wraps (`short x = a + b;` is not `int x = a
  + b;`) unless its type or form shows that it fits; a float put in an integer
  loses its fraction; a loop is compared with what each pass leaves in the
  locals the next one reads.
  `a != b` and `a == b` are one test, a cast to the type a place has is
  nothing, and `x & 1 || x & 2` is `x & 3`.
  In a search a candidate is first compared with the proven body it was made
  from: when the one run of statements that differs does the same from any
  state (`equiv.local_change`), the rest of the function is not read at all.
  A body it cannot read is not checked: the log says so at the
  start, and a MATCH whose body differs from the start's is then reported as
  `MATCH UNCHECKED` (in the `== done` line, the written file's line and
  search-all's summary). Read such a match against the start before using it.
- The beam also starts from the files given with `--also` (other drafts of
  the unit) and from the `--ancestors N` (default 4) best variants of the
  function in the ledger that have a file, each kept only when the text
  outside the body is the start's and it passes both checks above.
- Mutators start from priors taken from `xbx mine` over the jsrf-decomp
  ledgers (statement order, declaration moves, compare flips and operand
  swaps came with the most matches on their own).
- With `--fakematch` the start, and each state that beats the ones before, is
  first swept: every steering candidate that changes a line whose code differs
  is scored (up to 400), and only then are candidates drawn at random.
- `drop_parens`: `x = (a + b);` without the outer parentheses, which can change
  the order of the operands (0xC8500).
- `--pairs P` (0.3): that share of the candidates gets a second rewrite before
  it is scored, for a match two steps away whose first step alone looks worse.
- `--stall N` (400): after N candidates without a gain the search goes on from
  a few states that score differently from each other, anywhere in the better
  half of what it has seen, and after the next N from all of them again.
- The rewrites of a state are made one mutator at a time, when drawn.
- Candidates that change a line whose code differs are drawn first: a second
  compile with `/FAsc` gives each source line's offsets, and the differing
  regions of the aligned listings (code before any switch table) name the
  lines.
- At the start the search reads retail's call evidence (as `xbx calls`) and
  prints a `HINT:` when a callee is called a different number of times, a call
  passes its arguments in another order (the values pushed, compared in
  order; instructions that only moved around the pushes, or pushes of equal
  values in another order, are scheduling and give no hint), or most of the
  differing retail instructions (at least four, each counted once) are within
  a few instructions of calls: see
  [Strategies outside the body](#strategies-outside-the-body).
- Each candidate is scored through the ledger with origin `search:<mutator>`.
  The mutators are weighted by the classes and observations of the starting
  diff and by how often each has improved its parent across every function in
  the ledger.
- The beam keeps the N best bodies by (match, `cdist`, `csem`, `jdist`, `dist`,
  `sem`, `lock`). `jdist` is `cdist` without the jumps whose target is the same
  instruction at another offset; the log gives it where it differs, since a long
  function with a few bytes too many has a `dist` that is mostly such jumps. `cdist` and `csem` are `dist` and `sem` over the code before the
  first switch table: a jump table or byte map decodes as instructions
  (`jg ADDR`, `adc al, [eax]`) and its relocated entries differ until the
  function matches, which no rewrite of the body changes.
- Each round compiles its candidates in one `cl.exe` run (up to 16 sources,
  grouped by flags; about 0.01 s a source against 0.1 s alone) and puts each
  object in the object cache under the key a single compile would use; the
  objects are byte-identical. Every
  improvement is ablated back toward the start (each changed hunk reverted
  alone, kept reverted when the result is no worse) and written to
  `search/best_NNNN.cpp` with a line in `search/log.txt`. `lock_NNNN.cpp` is a
  body with a lower lockstep count that is not the best by distance.
- A `MATCH` is checked as `xbx match --strict` checks a unit against the
  tree's other units (`names.conflicts`: one address, one declaration). An
  address the winner declares otherwise than a matched unit gives a
  `CONFLICT:` line and the tag `MATCH CONFLICT`; the gate would refuse it
  until the declaration is the tree's.
- It stops at a `MATCH`, when the time is up, or when nothing is left to try.
  The time is checked between compiles, and scoring the start counts. It
  stops at once when the start's code already equals retail's up to address
  fields, since no rewrite of the body fixes what is left.

`search` and `try --start` need the function to be named `func_XXXXXXXX` in
the text. A unit whose function is a special member placed by a `/* sym: */`
line can be scored and diffed, not searched.

Left out on purpose: rewrites that change behaviour or that review rejects
(`volatile`, retyping, argument swaps at calls, shared constants hidden behind
a variable). A candidate is dropped before it is compiled when it adds
`volatile`, `noinline`, a `#pragma`, a `goto`, a local declared twice, or a
local that is never read. A result that adds a local read in exactly one place
without reaching a match is written as `flag_NNNN.cpp`, not `best_NNNN.cpp`.

## Strategies outside the body

On the Halo 2 project these tools come from, about half of the late
matches, the ones left after every spelling of the body had been tried,
came from an edit **outside** the function: a callee's prototype, whether a
callee is inlined, or how a group of globals is declared. Such an edit moves
only a few instructions (2 to 11 in the cases measured), so it finishes a
function whose body is already right and does little for one that is far
off. Use these once `diff` shows a short difference that no body variant
moves.

| command | example | what it prints |
| --- | --- | --- |
| `callsites ADDR` | `xbx callsites 00011070` | every retail call of the function: each argument (constant, a local's address, a narrow value widened with `movzx`/`movsx`, a float stored with `fstp [esp]`, a member, a global), what `ecx` and `edx` hold, who pops the stack, a per-argument summary, and the declaration the tree uses. Matched callers are marked: read how their source writes the call |
| `calls ADDR [FILE]`, `calls --all` | `xbx calls 00011070` | call targets of retail and ours with their counts, the differing retail instructions within `--window` (default 8) instructions of its retail calls (each counted once), and the setup: `order` where the call pushes retail's argument values in another order, `schedule` where only the instructions around the pushes moved, `differs` otherwise. Indirect calls are counted per form: `[slot +0x14]` (a virtual call through that vtable slot, or a function pointer member), `[global data_X]`, `[table data_X]` (an entry of a pointer table), `[local]`, `[reg]`. `--all` compiles every non-matching unit and prints one line for each whose counts differ (`target:retail/ours`), a sweep for calls one side merged, duplicated or inlined |
| `frame ADDR [FILE]` | `xbx frame 00011070` | every stack cell each side touches (offsets from esp at entry: `-0x10` a local, `arg+0x4` the first argument), paired through the aligned listing, with access size and counts; `MOVED` cells and exchanged pairs |
| `blocks ADDR [FILE]` | `xbx blocks 00011070` | globals one side reaches through a base register (`mov ecx, offset g; mov [ecx+8], eax`), against the addresses the other side names directly |

They run on the same compile as `diff` (`calls`, `frame` and `blocks`) or
on retail and the function table alone (`callsites`). Our side's call
targets and global addresses come from the object's relocations, resolved
as the match resolves them, with one addition: a name the unit does not map
(a constructor's decorated name, say) is looked up in every unit's
`/* sym: */` lines and the shared table before the match's fallback, which
gives it the address retail has at the same place. That fallback makes a
wrong callee read as the right one, so `calls` names every symbol that only
it resolved (`guessed:` in `--all`): map those before trusting their counts.
The unit's own function is the one named `func_ADDR` (a
`func_ADDR_helper` in the same object is a different function), as in the
match.

### The strategies, and the command that finds each

1. **A callee's parameter order, read off retail's call setup** (`calls`,
   `callsites`). When `calls` marks a callee `order`, or the differences
   cluster around its calls, compare `callsites` with the declaration: the
   order of the pushes is the order of the parameters, last pushed first.
   Change the definition and every call site together; swapping the
   arguments at one call of a callee that does not match yet is a false
   match (the bytes can agree while the code passes the wrong values).
   Fixing one callee often matches several callers at once.
2. **Narrow, float and pointer parameters** (`callsites`). `movzx`/`movsx`
   before a push at every site is a `bool`, `char` or `short` parameter;
   `push ecx; fstp dword ptr [esp]` is a `float`; a local's address at every
   site is an out-parameter or a struct passed by pointer; `ecx` set at every
   site with `ret N` is a member function (`this`).
3. **Whether a callee is inlined** (`calls`). Retail calls it and ours does
   not: our compile can see its body (it is defined in the unit, or `inline`
   in a header) and expanded it; give the unit only its declaration. Ours
   calls it and retail does not: retail expanded it; write it as an inline
   helper the compiler can see, after checking that retail's code at that
   point is its body. In a project built with link-time code generation the
   same evidence decides the callee's own `inline` keyword and the flags of
   its file; there, changing `inline` on an existing helper is usually
   accepted only with a match.
4. **Globals that are one struct** (`blocks`). A base register loaded with a
   global's address and used with several displacements is a struct (or an
   array of structs) in retail's source; separate globals cannot produce it.
   Declare one struct covering the whole block and reach every field
   through it. The other direction (ours uses a base register, retail names
   each address) means retail declared them apart.
5. **Stack layout** (`frame`). When the only difference is which cell a
   local gets, the cause is the local's size, use count, scope or
   declaration order, not the statement that touches it. MSVC 7.1 was seen
   to pack locals smaller first, then by more uses, then in declaration
   order; to reuse the slot of a local whose lifetime has ended (a block
   scope makes the lifetimes disjoint); and, past about 0x80 bytes of
   locals, to sort the slots by uses per byte. To move a local: change its
   use count (a value read twice against held in a local), its scope, its
   type's size, or merge two locals that hold the same value. Check these on
   your compiler: they are observations, not documentation.
6. **A note that names a blocker.** When a function's notes say it waits on
   another function (a callee's prototype, a shared header, a file someone
   else holds), measure it again whenever that one matches. On the Halo 2
   project nearly half of the late matches were leads written down earlier
   and finished once their blocker had moved.

What was tried there and did not help, so you need not: `__assume(...)`,
rewriting a value through a temporary (`t = v + k; x = t - k`), taking an
address, `__noop` and pass-through inline helpers all leave MSVC 7.1's
register allocation as it was (it never counts them as uses), and large
permutation searches over already accepted spellings stop finding anything
long before the last functions.

## Benchmark

60 functions that ended matched in the jsrf-decomp lanes, each searched from
its last draft at dist 1 to 40 (random sample, seed 1210), 90 s each, three
searches at a time (`bench/` scripts in the PR that added this):

| search | MATCH | acceptable (text rules + equivalent) | candidates per second per search |
| --- | ---: | ---: | ---: |
| before (d56a8a5) | 14 | 12 | 2.8 |
| checks, levers, batched compiles | 17 | 17 | 15.8 |
| + region targeting, priors, equiv fixes | 21 | 21 | 13.0 |

## What the ledgers say (`xbx mine`)

Over the three jsrf-decomp lane ledgers (December 2026: 10394 pairs of a text
and its nearest earlier text, 600 of them reaching a match, 850 functions),
the kinds of change that came with matches, with in brackets the matches
where that kind was the only change:

| kind | matches | alone |
| --- | ---: | ---: |
| an expression rewritten (another test, index or mask form) | 160 | 19 |
| a local added | 129 | 2 |
| a member or array reached another way | 105 | 15 |
| a statement added | 94 | 2 |
| a declaration outside the body changed | 88 | 0 |
| a value read through an existing local | 86 | 1 |
| a local inlined | 80 | 9 |
| statements reordered | 76 | 54 |
| a local removed | 67 | 0 |
| a statement removed | 67 | 4 |
| a branch reshaped (else, early exit) | 66 | 0 |
| a type changed | 37 | 5 |
| signedness | 35 | 0 |
| a declaration moved | 32 | 20 |
| a loop's form | 32 | 0 |

Statement order and declaration position are what most often finishes a
function by itself. The search mutators, over about 470,000 tries recorded in
those ledgers, improved their parent rarely (ablation 3%, tail duplication
1.2%, inlining a temporary 0.9%, the rest below); that is what the priors and
the levers above are for.

## Worktrees

`toolchain/` is not tracked, so a new `git worktree` of a project has no
compiler and no Wine prefix. With `XBX_MSVC` unset the commands fail at once;
with the compiler linked but no prefix, Wine builds a new prefix on the first
compile, which takes minutes and looks like a hung `cl.exe` (and every
timeout retries it). Link both to the main clone before the first compile:

    ln -s /path/to/main-clone/toolchain/msvc       toolchain/msvc
    ln -s /path/to/main-clone/toolchain/wineprefix toolchain/wineprefix

(or set `XBX_MSVC` and `XBX_WINEPREFIX`). The commands print a warning when
the project is a worktree whose prefix does not exist.

## The ledger

`<XBX_OUT>/xbx.db` holds one row per (function, variant text): the vector,
the problems, where the variant came from (`file`, `try`, `search:<mutator>`),
its parent in a search, and its file. `history` reads it; `search` takes its
mutator success rates from it.

The key of a row is a hash of the variant's text together with everything
else that decides its score: the compiler profile and flags, the executable,
the function and symbol tables, and the names, sizes and modification times
of the headers. A change to any of them starts a new cache; old rows stay in
the file and are simply not found. `history` still lists them, marked
`(scored before the flags, headers or tables changed)`.

A compile that the toolchain gave up on (a wedged Wine, a missing tool) is not
recorded, so the next run tries again. A compiler error is recorded like any
other result.

## Reading a diff

- Find the first divergence and the retail-only instructions, and ask what
  source would make the compiler emit exactly that: an extra load is a
  separate read; an address formed is a reference; a different block order is
  a different statement structure; a different frame slot is a different local
  or scope.
- Register-only differences usually follow from which values are named locals
  and from helper shapes. Reordering statements rarely helps.
- `das`, `add byte ptr [eax], al` and similar at the end of a listing are
  jump tables decoded as code.

## Source techniques

Each line is a source shape that produced a match or a large drop. They were
collected with MSVC 7.1 on another Xbox project; your project's compiler may
be a different version, so read them as things to try, and trust the listing.
The first group is also enumerated by `xbx/workbench/mutators.py`, which is
what `search` runs.

Shapes that point at their source:

1. Retail updates memory in place (`dec dword ptr [reg+N]`) where ours loads,
   changes and stores: `long &size = points.size; --size;`.
2. Retail forms a member's address and reads through it (`add reg, N; mov reg,
   [reg]`): the member is passed by reference to an inline helper. An index
   evaluated before the object is the argument evaluation order of such a
   helper.
3. Reciprocal then multiply (`fdivr [1.0]; fmulp`) where ours divides once: a
   named reciprocal.
4. A call argument read into a local declared at the right place. Sweep which
   reads become locals and where they are declared.
5. Retail puts the shared loop step right after the first branch and later
   branches jump back to it: write the step in each branch and the compiler
   merges them into the first.
6. A loop helper called with a count of one whose retail code has a different
   operand order is a separate single-element helper.
7. A base pointer read once per pass (`T *base = array; base[i] = base[i +
   1];`) fixes `lea [eax+ecx]` against `[ecx+eax]`.
8. A struct with a zeroing constructor gives one zero register for several
   zero stores.
9. Retail without `movsx`: the local is `long`, not `short`.
10. Temporaries and the call using them in a bare `{}` block; a member read
    into a named const local right before its use; `_mm_store_ps` and
    `_mm_load_ps` to force a store or a reload; parenthesised float products; a
    result variable declared before a loop (a dead stack store); a count-first
    index search helper.
11. Retail forms `base + K` early in its own register (`lea esi, [eax+0x30]`)
    where ours folds the offset late: bind the member with a constant reference
    to the pointer, `unsigned char const *const &nodes = tree->nodes;`. A
    by-value local is folded back. Its position among the opening statements
    matters.
12. When only registers or order differ, run `exemplars` and rewrite the body
    statement by statement in the style of a matched function with the same
    retail shape: which values are named, which variables are reused for later
    terms, pointer locals for outputs, operand order of the final adds.
13. A guard that repeats a loop's own entry test, `if (0 < count) { for (i = 0;
    i < count; i++) ... }`, emits no code and can change which values get esi,
    edi and ebx in the whole function. The spelling matters: `0 < count`
    worked; `count > 0`, `count != 0` and `count` added code.

The reference barrier (a local with a reference or pointer bound to it is not
substituted back into the expressions that use it):

14. It keeps two sub-expressions apart that would fold into one tree, sets the
    destination of an SSE operation, keeps a pointer chain in one register,
    and keeps a value's register occupied past its last use so the next value
    goes elsewhere. Helpers taking `long &` fold back.
15. A barrier that is not needed can be what breaks retail's assignment: try
    removing barriers as well as adding them.
16. A float store scheduled before an integer operation that retail does
    first: read the float's bits through a reference bound to the float local.

Helpers, accessors and constructors:

17. A trivial accessor or by-value setter shifts the scratch rotation without
    emitting code. Sweep accessor and setter combinations when only a scratch
    register differs.
18. A loop bound or start taken through a trivial inline accessor that takes a
    const reference fixed scratch registers swapped inside a loop where a
    hundred local spellings did not.
19. An accessor used for the loop bound gives `mov eax, [mem]; cmp eax, ecx`
    instead of `cmp [mem], eax`.
20. A call through a table entry scheduled wrongly: fetch the entry through an
    inline accessor returning the function pointer.
21. An inline helper's parameter order sets the order in which the caller sets
    up its register arguments.
22. A constructor body, not an initialiser list, in store order; a field read
    through the stored member is pinned after that store, one read through the
    parameter is free to move.
23. Retail loads several values into registers before a sum that ours folds:
    a derived struct whose constructor takes them as parameters; the parameter
    order matters.
24. A member address in the wrong register with stores in the wrong order can
    be a derived-to-base conversion: make the member a base class and pass
    `this`.
25. A fresh `xor reg, reg` on a failure path with the result pointer in eax:
    the body is a `__forceinline` member returning a literal, and the outer
    function returns the pointer it was given.
26. Naming a copy-constructor source as a reference (`T const &source =
    *p->q; T copy(source);`) moves the argument load by one scratch register.
27. A global read through an inline accessor is loaded earlier than a direct
    read.
28. `mov rB, rA` right after `lea rB, [..]; mov rA, [rB+N]` is a second source
    read of the same element: write it through the original array expression,
    not through the reference or a local.

Statements, loops and blocks:

29. Moving a loop's final `return` inside an endless loop (`for (;;) { ...; if
    (--tries <= 0) return 0; }`) moves the shared return block.
30. `do { ...; goto outside; } while (--n >= 0)` rewritten as `if (n >= 0) {
    for (; n >= 0; n--) { ...; return 0; } }` gave retail's loop bottom and
    result-block order in every inlined copy.
31. Failures leaving a loop by `break` with one `if (failed != 0) { restart }`
    after the loop place the shared failure block after the restart code;
    `goto restart` from inside does not.
32. `x = (float)a - b;` split into `x = (float)a; x -= b;` moves where an
    integer operation or a cursor step lands.
33. A float sum written as one expression is put in the compiler's own order,
    so permuting its terms does nothing; written as `x = p1; x += p2; ...` it
    keeps the source order.
34. Operand order of commutative intrinsics and float operators is the only
    spelling inside a block that changes code (`_mm_mul_ps(b, scale)` against
    `_mm_mul_ps(scale, b)`). Count the instructions of each block against
    retail first (padding can hide a different count), then enumerate the
    commutations of that block's products and sums. Integer `+ & |` and
    pointer-add commutation never changed code; flipping a comparison did.
35. Replacing an `_mm_store_ps`/`_mm_load_ps` round trip with a plain
    assignment plus `T const &ref = local;` references.
36. Field-wise fill of a local struct followed by a whole-struct assignment
    gives `lea` and `[reg+4]` reads.
37. The emission order of an OR chain of byte loads follows the base the
    offsets are relative to, not source order or tree shape; an `x ^= key;` in
    its own statement turns it into a Horner chain.
38. Shift count `mov ecx, eax` rather than `mov cl, al`: keep the byte as a
    byte variable and widen both the switch value and the count from it.
39. Per-group block scopes with their own locals move stack slots.
40. A commutative x87 product or compare whose two operands come out swapped:
    the order depended on how many initialised locals were defined before the
    local's own definition. Folding one-use locals into their uses fixed it
    where moving the declaration alone did nothing.
41. Two words passed to an inline helper both by reference, assigned in the
    same order in both arms of an `if`/`else`, decided which one took a dead
    argument's home and which a frame cell.

What the compiler could see (a unit holds one function, so every callee that
is declared and not defined in it is opaque to the compiler; these say when
retail's code shows that it was not):

42. Retail reloading pointers after every store where ours caches them: the
    callee was in another translation unit in retail, and ours shows the
    compiler its body.
43. Arguments arriving in eax/ebx with caller cleanup: a `static` function
    whose callers were all in its translation unit. `__fastcall` is not it.
44. A store to an address-taken local stays ahead of later loads through
    pointers read from memory, unless every callee that receives the local's
    address is visible to the compiler.
45. A user-written destructor, even an empty one, stores the class vtable; an
    implicit one does not.
46. In `/GX` code, `throw()` on a callee's declaration tells the caller it
    cannot throw (seen to fix a stack home).

Instruction patterns and the source that produced them:

| retail pattern | source |
| --- | --- |
| `mov r, [m]; dec r; js` | `for (int k = array->size - 1; k >= 0; k--)` with the member read inside the loop's initialiser |
| `dec r; jns` | the close of the same loop |
| `add r, x; jns` | a sum tested as one expression, `if ((steps[k] + value) < 0)` |
| `mov r1, r2; cmp r1, [m]` | a call result compared and then consumed by a `switch` |

## Compiler behaviour seen in the generated code

These are observations of MSVC 7.1 (13.10.3077) output on another project,
made by compiling small sources and many variants and comparing the code.
None is taken from any documentation, a rule that held many times can still
fail, and another compiler version can differ: check each against the
listing.

Callee-saved registers (which long-lived value gets esi, edi, ebx, ebp):

- A value's priority grows with its uses, each weighted by 2 to the power of
  its loop depth. Conditionals do not change the weight of a use, and neither
  does the way a loop is spelled.
- The term a block contributes also scales with the number of register
  candidates referenced in that block. A named local that holds a load result
  and is used across instructions is a candidate. A named sum or size that
  folds into its uses is not. The return value of an inline helper is a
  candidate; parameters that fold are not.
- An `if` placed inside a value's live range, with no use of the value in it,
  lowered that value's priority; the same `if` outside the live range had no
  effect.
- Equal priorities go to the value whose last definition comes first; for
  single-definition values, the one declared first. Prologue push order says
  nothing about it.
- Extra uses do not move a value steadily up through ebx, edi, esi: in one
  function one extra use of a parameter gave ebx, two edi, three esi, while
  one to four extra uses of `this` left it in ebx.
- So to move a value from one callee-saved register to another: give it one
  more weighted use than its rival, take one from the rival (often a temporary
  at loop depth two), or change how many candidates its blocks reference.

A shared constant kept in a register (typically zero):

- A store of the constant to memory counts as a use. Compares against it and
  register copies of it do not.
- When uses minus reloads is not positive, the compiler reloads the constant
  at each use instead of keeping it in a register.
- An unfused compare against zero is one more use and leaves the instructions
  the same. A loop start read through a size accessor that takes a const
  reference produces one.

Values split between a register and memory:

- When a value is reloaded on a control-flow edge together with others, the
  reloads appear in the order in which the pieces came into being. A named
  local declared between two others can flip that order.
- A value retail keeps in a scratch register with a stack home is not reached
  by adding uses: that difference is a split value, not a priority contest.

Scratch registers:

- eax, ecx, edx are handed out in turn, skipping busy ones. A value that needs
  a fixed register (a call receiver in ecx) takes it without advancing the
  turn. A scratch swap at one call therefore often depends on how many scratch
  values were allocated earlier in the function, not on code near the call.
- Of two independent values, the one used last is allocated first; load order
  in the source does not decide.
- XMM: the lowest free register, the right operand of an intrinsic first, the
  result in the left operand's register. A `_mm_set_ss(constant)` named as a
  local is a real operation and its declaration order sets the registers;
  plain loads and named copies move nothing.
- A global 16-byte constant is loaded at the top of its block in every
  spelling; a local in memory is loaded late, at its use.

Stack layout:

- Four-byte cells (address-taken scalars, spills, argument homes) are at the
  bottom, aggregates above them in ascending size. With equal sizes, more
  references in the source text (no loop weighting) means a lower address,
  then the earlier last reference.
- Declaration order, names and first use of uninitialised locals move no slot.
- Locals whose address escapes share a slot only across disjoint `{}` scopes;
  arrays and spills that do not escape share by liveness. Spills reuse dead
  parameters' argument homes first, lowest address first.
- A one-byte struct result used through an inline member is laid out as an
  aggregate; read as a field it is a narrow scalar at the bottom.
- A copy into a `const` local passed by address in two places lets the
  compiler reuse a computed vector across the stores in between.

Folding:

- A test against a sentinel that an inlined helper stored is folded away.
  Retail not folding it means the value was not trackable in that caller. A
  float to double to float round trip inside a bool helper hides a stored
  float constant from that folding.
- Store operand order `[cursor+offset]` against `[offset+cursor]` in
  strength-reduced loops followed function-wide structure (code after the
  loop, grouping of frame locals), never the loop's own spelling.

Transplanting:

- Copying the helper shape of a matched sibling word for word, redundant
  tests included, transplants its code generation into the function that
  inlines the copy. When a sibling with the same retail shape is matched,
  start from its helpers before trying anything else.

## Source rules

The workbench will happily score source your project does not accept. Its
rules for what a unit may contain still hold for anything proposed. The
matches these techniques come from kept to: no `volatile`, no
`__declspec(noinline)`, no pragmas in bodies, no argument swaps at calls, no
dead locals, names that describe behaviour. `search` holds its candidates to
the same (see above), and flags a result that adds a one-use local without
reaching a match.

## Equivalence: bisim

`xbx bisim ADDR [FILE]` or `xbx bisim UNIT.cpp` compiles the unit and asks
whether it does what retail does, not how close its bytes are. Use it on
every unit before it goes to the non-matching tier, and on the tier itself
now and then: a score-driven search never sees a constant one ulp off or a
test that is wrong only for a NaN, because those change one or two bytes.

An earlier draft of one unit, with a degrees-to-angle constant spelled
`182.04444f` where retail has `182.04445f` (fuzzy score unchanged by the fix):

    $ xbx bisim 000B8A60 draft.cpp
    bisim 000B8A60 draft.cpp: 101 path pairs walked; 0 control/NaN difference(s), 9 path(s) with a value on one side, 4 token(s) on one side of the whole function
    VALUE    retail +0x2d6  ours +0x2db  (entry/f/case3/t/f/f)
             retail: =4:43360b61
             ours:   =4:43360b60
    one-sided tokens (fields [off], immediates #, addresses @, constants =size:value):
      retail only: =4:43360b61 (182.04445) =4:c3360b61 (-182.04445)
      ours only:   =4:43360b60 (182.04443) =4:c3360b60 (-182.04443)

What it does (xbx/workbench/bisim.py):

- **The walk.** Both control-flow graphs are walked in lockstep from the
  entry. Unconditional jumps are followed, so block order, tail merging and
  jump threading do not matter. A conditional branch must test the same
  condition on both sides; `je` against `jne` pairs retail's taken arm with
  our fall-through. Calls are sync points, returns and tail calls must agree,
  and a switch is compared case by case through both tables (a byte index
  table included). The path printed with each finding (`entry/f/case3/t`)
  is how to get there: false, case 3, taken.
- **x87 compares.** A branch on `fnstsw ax; test ah, M; jcc` (or
  `and ah, M; cmp ah, K`) is read as the set of compare outcomes that take
  it, out of less, equal, greater and unordered. Sides that agree on the
  ordered outcomes but not on unordered are reported as `NAN`: `x < c`
  (`test ah, 5; jp`) against `!(x >= c)` (`test ah, 1; jne`).
- **Values per path (`VALUE`).** Between control points, instructions are
  compared with registers as R and stack offsets as S (an `ebp` frame
  included). A field reached through a register that `lea` moved is written
  at its offset from where the register came from. For each path, the
  tokens that carry meaning (field offsets `4:[0x48]`, immediates `#0x134`,
  globals and call targets `@001EB938`, constants `=4:43360b61`) are
  compared as sets; a token one side has on a path is excused when the other
  side has it on an enclosing or enclosed path (hoisted or sunk), or when
  this side has it in both arms of the branch above and the other side in
  one (computed before the branch). One arm alone is not excused: that is
  how an inverted test shows when the arms otherwise look alike.
- **Constants by value.** A read of memory nothing writes (a section without
  the writable flag) is keyed by the bytes it reads: retail's from the
  image, ours from our own object (`__real@...`) or from the image for an
  `extern` constant. Float values are printed in their shortest spelling.
  Our other blocks (strings, vtables, EH handler stubs) count as the address
  the matcher placed them at only when retail's bytes there are ours,
  relocation fields aside.
- **Selects.** A branch on one side whose two arms differ only in the
  constant they put somewhere and then meet (`jg; push 0 / push 1`) is read
  as the `setcc` the other side has.
- **One-sided tokens.** The same tokens over the whole function: present on
  one side only.

Exit status 1 when anything is flagged, 0 when the walk agrees everywhere
and no token is one-sided. `--all` also prints the differing segments that
only reorder.

What it flags that is still codegen (read the segment before changing the
source), from a pass over 349 non-matching units of one project:

- the same counter compared signed on one side and unsigned on the other
  (`jl` against `jb`) for a range where both agree;
- `?:` or `if` arms the compiler duplicated, or call tails it cross-jumped,
  on one side only;
- a pointer strength-reduced (`add R, 0x134` per step) against an index
  multiplied (`imul R, R, 0x134`);
- a sign-bit test written `and 0x80000000; je` against `test; jns`, or a
  word read against a masked dword read;
- the link-time convention of a `conv` row (`ret` against `ret 0xc`).

What it does not see: anything the walk cannot pair (it reports a CONTROL
difference and stops that path), loop-carried values (each segment is read
on its own), and stores through pointers it cannot tell apart.

## Small models: objdis

`xbx objdis FILE.cpp [NAME...]` compiles a scratch file with the project's
flags and lists every function in it; `xbx objdis FILE.obj` reads an object
`xbx cc` wrote. It is for questions about the compiler rather than about one
retail function (does a constant stay in a register with five uses across
calls, when do two locals share a slot): a few functions in a file, no
retail counterpart, so `xbx diff` and `xbx asm` do not apply. Offsets are per
function, relocation targets are named after the instruction, alignment nops
are kept, and switch tables are listed as data:

    $ xbx objdis models.cpp w6v
    ?w6v@@YAXPAUS@@@Z:  (0x80 bytes)
      0000  push esi
      0001  mov esi, dword ptr [esp + 8]
      0005  mov eax, dword ptr [esi + 0x20]
      0008  cmp eax, 5
      000b  ja 0x65
      000d  jmp dword ptr [eax*4]  ; $L377
      0014  call 0x19  ; ?q@@YAHXZ
      0019  mov dword ptr [esi], 4
      ...
      0068  dd $L309 (+0x14)

`objdump -d` on the same object restarts decoding at every `$L` label the
compiler leaves in the symbol table, inside instructions too, so its listing
of these objects is mostly `.byte` and wrong instructions.

## Switch case order: cases

`xbx cases ADDR [FILE]` or `xbx cases UNIT.cpp` compiles the unit and compares
the order of its switch case bodies with retail's. The compiler lays out case
bodies in source order, so where retail's jump table sends case 0x50 to a body
that comes before case 0x30's, the source has `case 0x50` first. Every table
jump (through a byte map too) is read case by case on both sides; each
distinct target is a body, named by the cases it serves; the bodies are put
in address order and the fewest that explain the difference are listed:

    $ xbx cases 0014DB70 draft.cpp
    cases 0014DB70 draft.cpp: 2 switch(es) in retail, 2 in ours; order differs
      switch 1 at +0x26 / +0x35 (retail / ours), 7 / 7 case(s)
      switch 2 at +0x198 / +0x131 (retail / ours), 113 / 113 case(s)
      placed differently: 2:0x11..0x7f (105), 2:0x30, 2:0x40, 2:0x10
      retail bodies: 1:0x1 ... 2:0x11..0x7f (105) 2:0x20 2:0x50 2:0x60 2:0x70 2:0x80 2:0x30 2:0x40 2:0x10
      ours bodies:   1:0x1 ... 2:0x10 2:0x20 2:0x30 2:0x40 2:0x50 2:0x60 2:0x70 2:0x80 2:0x11..0x7f (105)

`2:0x30` is case 0x30 of the second switch; `0x11..0x7f (105)` is one body
that 105 cases share (here the default). A body serving a set of cases that
only one side has a body for is listed as `bodies retail only` / `ours only`:
a whole run of those shifted by one is a wrong set of case labels
(func_00129180 had its phase switch one label off), two cases sharing a body
on one side only are merged on that side (identical bodies under separate
labels are merged by the compiler; grouped labels give a range compare
instead). Case values are the table index plus the bias the code subtracts
before the jump. Switches compiled to compare sequences have no table and are
not listed. Exit status 1 when the order differs.
