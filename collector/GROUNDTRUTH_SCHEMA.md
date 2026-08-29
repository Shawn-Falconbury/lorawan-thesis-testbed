# `adr_abuse_groundtruth.jsonl` — record schema

Ground-truth log emitted by `adr_abuse.py`. One JSON object per line.

**The data files are not in this repository.** They are measurement output and grow with
every episode. They live in dated run directories under the archive root recorded in the
vault Run Log, one directory per run, each with a `SHA256SUMS`. `collector/*.jsonl` is
gitignored; `adr_abuse_groundtruth.sample.jsonl` is committed as a two-line format
exemplar so the schema can be validated without the archive being reachable.

## Why the archive and not the repo

A 60-episode-pair Phase-2 run produces on the order of a thousand records per run and a
new file per run. Committing them would make the repository a data store, and the repo's
job is code and configuration. Reproducibility is served by the schema plus the sample
plus the checksummed archive, not by carrying the bytes in git history where they cannot
be removed.

## Record types

Every record carries `type` and `ts` (ISO 8601, UTC, from the driver host clock — **not**
a device clock; see `DEC-004`).

| `type` | Emitted | Fields beyond `type`/`ts` |
|---|---|---|
| `run_start` | Once per driver invocation | `seed`, `plan`, `uplinks_per_episode`, `interval_s`, `payload_len`, `port` |
| `episode_start` | Once per episode | `episode`, `mechanism`, `devaddr`, `intended`, `measured`, `state_ok`, `interval_s`, `payload_len` |
| `uplink` | **Once per uplink** | `episode`, `mechanism`, `uplink`, `devaddr`, `measured`, `tx`, `violation` |
| `episode_end` | Once per episode | `episode`, `mechanism`, `devaddr`, `uplinks`, `tainted` |
| `restore_benign` | On every exit path | `measured` |
| `run_end` | Once per driver invocation | — |

## The fields that carry the label

`measured` is an object holding the **readback** of device state at that moment:
`defy` (`AT$ADRDEFY?`), `adr`, `dr`. This is the ground truth. `intended` on
`episode_start` records what the driver asked for, and exists **only** so the two can be
compared — it must never be used as a label.

`g_adr_defy` is volatile: the board can reset and silently drop out of attack state while
the driver still believes the episode is running (`DEC-010`). Hence the per-`uplink`
readback rather than a per-episode one.

- `state_ok` — `intended` and `measured` agreed at episode start.
- `violation` — the measured state diverged from the asserted state at this uplink. The
  driver re-asserts and continues; the record stands.
- `tainted` — at least one `violation` occurred during the episode.

## Consuming this for labelling

Window labels come from the `uplink` records, not from `episode_start`/`episode_end`
boundaries. A window's ground-truth axis is the measured `defy` flag across the uplinks
falling inside it. **If that flag is not constant across the window, the window is
excluded from both training and evaluation** (`E-006`, `DEC-017`).

Episode boundaries are useful for run accounting and for pairing, not for labelling.

## Related

See the vault: `Decision Log` `DEC-010`, `DEC-017`; `Data Hygiene and Exclusions`;
`Run Log`.
