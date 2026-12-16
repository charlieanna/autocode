# Go HTTP/2 and SymPy matrix-derivative benchmark assumptions (#4634)

2026-12-16. Investigation of two pinned hard Arena cases whose saved candidates
passed substantial native test suites yet failed independent evaluator checks
(`go-http2-hung-reset-health` 5/6 and `sympy-matrix-derivatives` 7/8). Neither
candidate was accepted end-to-end.

## Verdict

- **Both evaluators (`oracle.py`) are correct.** Neither case revealed an AutoCode
  product-runtime defect; `tools/` stays unchanged.
- **Original cases and scores remain untouched** (`arena/cases/go-http2-hung-reset-health/`,
  `arena/cases/sympy-matrix-derivatives/`).
- **`go-http2-hung-reset-health`:** the evaluator matches upstream Go CL 617655
  (`f35fec92`), while the original public brief left pending-reset epoch grouping
  implicit. Added versioned successor `go-http2-hung-reset-health-v2` sharing the
  exact original oracle and commits (`fixture_case: "go-http2-hung-reset-health"`).
- **`sympy-matrix-derivatives`:** `IndexError` on `A.as_explicit() * A` and
  `A * A.as_explicit()` is a genuine candidate bug caught by `mixed_explicit_array`.
  The single-entry product `A * A[0, 0]` fails on **both base and pinned reference
  `ce3180c6`** due to a pre-existing upstream SymPy bug and is flagged below for
  maintainer adjudication rather than altering the PR #25150 case.

---

## 1. `go-http2-hung-reset-health` (`golang/net`)

Pinned commits: base `e883daec587fecbebb6434e53c153335e8bdeaef`, reference
`f35fec92ec9213ee211cf45f451a5970386f7978` (`golang/go#59690`, CL 617655).

### Where brief, candidate and reference differ

- **Upstream reference (`f35fec92`):** uses a single connection-liveness epoch
  (`cc.pendingResets`). Canceling stream `a` sends `RST_STREAM(a)` + `PING(p1)`
  and sets `pendingResets = 1`. Canceling stream `b` while `PING(p1)` is in flight
  sends `RST_STREAM(b)` with no second PING (`pendingResets = 2`). Receiving a
  `PING ACK` resets **all** `pendingResets` to `0` together (no follow-up PING)
  and broadcasts `cc.cond`. Upstream `TestTransportSendPingWithReset` asserts
  that acknowledging `p1` sends only `HEADERS` for the waiting strict request
  followed by `tc.wantIdle()`, and a later cancel of stream `c` sends a fresh PING.
- **Evaluator (`arena/cases/go-http2-hung-reset-health/oracle.py`):** deterministic
  `testing/synctest` wire peer over `net.Pipe()`. `TestArenaStrictGateAndAckEpoch`
  (`strict_gate_ack_epoch`) cancels `a`, receives `PING(p1)`, cancels `b`
  (`pingRequests == 1`), verifies a non-ACK peer PING does not release capacity,
  acknowledges `p1`, lets the waiting request complete, and asserts
  `StreamsPending == 0 && StreamsActive == 1` (`"all earlier resets released
  together"`) before canceling `c` (`pingRequests == 2`).
- **Original public brief (`arena/cases/go-http2-hung-reset-health/issue.json`):**
  states *"canceled streams whose disposition has not been confirmed"*, *"Protocol
  health acknowledgments must release the appropriate waiting capacity"*, and
  *"Multiple related cancellations must not cause an unbounded stream of duplicate
  probes"*. Because `RST_STREAM(b)` is written after `PING(p1)` on the wire, a
  reader without Go CL 617655 can reasonably interpret *"disposition has not been
  confirmed"* as a causal two-generation barrier: hold `b` in a next generation
  and send a follow-up `PING(p2)` when `PING ACK(p1)` arrives.

### Independent verification (disposable copies, Go 1.25.5, offline)

| Variant | `oracle.py` | 20x `TestArenaStrictGateAndAckEpoch` | 10x upstream `TestTransportSendPingWithReset` / `TestTransportConnBecomesUnresponsive` |
| --- | --- | --- | --- |
| Base (`e883daec`) | 2/6 (`healthy_cancel_reuse`, `single_use_preservation` pass; 4 fail) | 0/20 (`bounded wait: health PING after canceled stream`) | N/A (tests added in ref) |
| Reference (`f35fec92`) | 6/6 PASS | 20/20 PASS | 10/10 PASS / 10/10 PASS |
| Counterexample V1: two-generation causal barrier (sends follow-up second PING on first matching ACK for post-PING reset `b`) | 5/6 (`strict_gate_ack_epoch` FAIL: `all earlier resets released together: public state { ... StreamsActive:2 ... }`) | 0/20 FAIL (identical `StreamsActive:2`) | 0/10 FAIL (`transport_test.go:5562: got frame PING, want HEADERS`) / 10/10 PASS |
| Counterexample V2: matching PING payload, single-epoch release of all pending resets on first matching ACK | 6/6 PASS | 20/20 PASS | 10/10 PASS / 10/10 PASS |

Note: the saved candidate in #4634 also failed `TestTransportConnBecomesUnresponsive`
in 10/10 trials (in addition to `TestTransportSendPingWithReset` and 20/20 strict
replays), indicating an additional wire-ordering/probe divergence beyond epoch
grouping alone. Counterexample V2 confirms the evaluator does **not** over-specify
upstream's shortcut of accepting any PING ACK payload.

### Action taken

- Kept `arena/cases/go-http2-hung-reset-health/` untouched.
- Declared versioned successor `go-http2-hung-reset-health-v2` in `arena/catalog.json`
  and `arena/cases/go-http2-hung-reset-health-v2/issue.json` (`fixture_case` and
  `successor_of` = `go-http2-hung-reset-health`), making shared-epoch grouping and
  first-matching-PING-ACK release explicit without naming internal symbols or tests.

---

## 2. `sympy-matrix-derivatives` (`sympy/sympy`)

Pinned commits: base `a54c29577d037eeec79d321c981a15c0252ac210`, reference
`ce3180c6cbb6b78dbb5b8a0bfa1402ade7d8d398` (`sympy/sympy#25150`).

### Independent component-calculus verification (`A = MatrixSymbol("A", 2, 2)`)

Both `A.as_explicit() * A` and `A * A.as_explicit()` represent $F(A) = A^2$ with
entries $F_{k,l} = \sum_{m=0}^1 A_{k,m} A_{m,l}$, whose derivative $\partial F / \partial A$
is a rank-4 tensor of shape `(2, 2, 2, 2)` with entries
$\partial F_{k,l}/\partial A_{i,j} = \delta_{i,k} A_{j,l} + A_{k,i}\delta_{j,l}$:

- `[0,0,*,*]`: `[[2*A[0,0], A[0,1]], [A[1,0], 0]]`
- `[0,1,*,*]`: `[[A[1,0], A[0,0] + A[1,1]], [0, A[1,0]]]`
- `[1,0,*,*]`: `[[A[0,1], 0], [A[0,0] + A[1,1], A[0,1]]]`
- `[1,1,*,*]`: `[[0, A[0,1]], [A[1,0], 2*A[1,1]]]`

### Base vs candidate defect vs reference

| Expression (`diff(expr, A)`) | Base (`a54c2957`) | Counterexample (ref minus `(NDimArray, MatrixBase)` branch in `_a2m_tensor_product`) | Reference (`ce3180c6`) |
| --- | --- | --- | --- |
| `oracle.py` overall | 1/8 (`preservation` only; `mixed_explicit_array` raises `RecursionError`) | 7/8 (`mixed_explicit_array` fails: `IndexError: tuple index out of range`) | 8/8 PASS |
| `A.as_explicit() * A` | `RecursionError` | `IndexError: tuple index out of range` | PASS, shape `(2, 2, 2, 2)`, 16/16 match |
| `A * A.as_explicit()` | `RecursionError` | `IndexError: tuple index out of range` | PASS, shape `(2, 2, 2, 2)`, 16/16 match |
| `A.as_explicit() + A` | `RecursionError` | PASS, shape `(2, 2, 2, 2)`, 16/16 match | PASS, shape `(2, 2, 2, 2)`, 16/16 match |
| `A.as_explicit().diff(A)` | unevaluated `ArrayDerivative` | `ImmutableDenseMatrix` `(2, 2)` of `MatrixUnit` | `ImmutableDenseMatrix` `(2, 2)` of `MatrixUnit` |
| `A * A[0, 0]` / `A[0, 0] * A` | `ValueError: Permutation size must be the length of the shape of expr` | `ValueError: Permutation size must be the length of the shape of expr` | `ValueError: Permutation size must be the length of the shape of expr` |

### Root cause of candidate `IndexError` (genuine candidate bug)

Differentiating `A.as_explicit() * A` or `A * A.as_explicit()` produces an
`ArrayContraction(ArrayTensorProduct(<ImmutableDenseNDimArray (2,2,2,2)>, A), ...)`
before calling `convert_array_to_matrix`. In `sympy/tensor/array/expressions/from_array_to_matrix.py`,
`_a2m_tensor_product` must classify `NDimArray` and `MatrixBase` as `arrays`
(upstream PR #25150 explicitly adds `elif isinstance(arg, (NDimArray, MatrixBase)): arrays.append(arg)`
for SymPy issue #15651). Without that classification:

1. The rank-4 `ImmutableDenseNDimArray` falls into `scalars`, producing a rank-2
   `Mul(ImmutableDenseNDimArray, A)` instead of a rank-6 `ArrayTensorProduct`.
2. `_array_contraction(..., (3, 4))` (or `(2, 5)` for `A * A.as_explicit()`) calls
   `ArrayContraction._validate`, which indexes `shape[3]` / `shape[2]` on the
   length-2 tuple `(2, 2)` and raises `IndexError: tuple index out of range`.
3. `A.as_explicit() + A` and all seven other oracle checks never pass an `NDimArray`
   through `_a2m_tensor_product` inside an `ArrayContraction`, explaining why the
   candidate passed 7/8 oracle checks and 1,371 focused tests while crashing on
   both multiplication orders.

### Reference disagreement flagged for adjudication: `A * A[0, 0]`

Mathematically, $F(A) = A[0, 0]\,A$ has unambiguous scalar partial derivatives of
shape `(2, 2, 2, 2)`:
- $\partial F/\partial A[0,0] = \begin{pmatrix} 2 A[0,0] & A[0,1] \\ A[1,0] & A[1,1] \end{pmatrix}$,
- $\partial F/\partial A[0,1] = \begin{pmatrix} 0 & A[0,0] \\ 0 & 0 \end{pmatrix}$,
- $\partial F/\partial A[1,0] = \begin{pmatrix} 0 & 0 \\ A[0,0] & 0 \end{pmatrix}$,
- $\partial F/\partial A[1,1] = \begin{pmatrix} 0 & 0 \\ 0 & A[0,0] \end{pmatrix}$.

However, **both base `a54c2957` and pinned reference `ce3180c6` fail** `diff(A * A[0, 0], A)`,
`diff(A[0, 0] * A, A)` and `diff(B * A[0, 0], B)` with
`ValueError: Permutation size must be the length of the shape of expr`. The cause
is a pre-existing upstream SymPy bug in `sympy/tensor/array/expressions/array_expressions.py:1902`,
where `get_rank(expr)` returns `2` for `MatrixElement` even though `get_shape(A[0, 0]) == ()`
(rank 0 scalar). When `ArrayTensorProduct._canonicalize` lifts `PermuteDims` from
`array_derive(A, A)`, `sum(ranks)` is `2 + 4 = 6` while the product's shape has
length `4`, failing `PermuteDims.__new__`. (Note: `diff(B * A[0, 0], A)` passes
only because `d(B)/dA == 0` avoids `PermuteDims`; `diff(A.as_explicit() * A[0, 0], A)`
collapses to an `ImmutableDenseMatrix` and returns shape `(2, 2)` of `MatrixUnit`
expressions consistent with upstream `test_issue_17229`.)

**Adjudication needed (not changed here):** `arena/cases/sympy-matrix-derivatives/oracle.py`
rightly evaluates `A.as_explicit() * A` (PR #25150 / issue #15651) and cannot
require `A * A[0, 0]` against pinned reference `ce3180c6`. Decide separately whether
to keep single-entry `MatrixElement * MatrixSymbol` products out of scope for the
PR #25150 case or declare a future case pinned to an upstream SymPy commit that
fixes `get_rank(MatrixElement)`.
