"""Authoritative exclusion table, encoded.

The prose list lives in the vault at `30 Data Collection/Data Hygiene and Exclusions`.
This module is its executable form; that note's `In pipeline?` column is the audit that
the two agree.

Why this exists rather than filters written inline at each call site: a rule that lives
only in prose gets applied inconsistently, or not at all, six months later.

Standing rule 4 is what this file is shaped around. A COVERAGE GAP and GENUINE CONVERGED
SILENCE look identical in the data and mean opposite things:

  DEC-006  absence of LinkADRReq while the collector was UP    -> feature value 0
  rule 4   absence while the collector was DOWN                -> NO INFORMATION

Encoding an outage as a run of well-behaved benign windows injects fabricated benign data
into the training set. Gaps are KIND_GAP and are dropped, never zero-filled.
"""
import datetime as dt

UTC = dt.timezone.utc
CDT = dt.timezone(dt.timedelta(hours=-5))


def _at(y, m, d, hh, mm, ss=0, tz=UTC):
    return dt.datetime(y, m, d, hh, mm, ss, tzinfo=tz).astimezone(UTC)


# ---------------------------------------------------------------- device roster
# DevEUIs live in the UNTRACKED pipeline/roster.py (see roster.sample.py). They are
# identifying literals and one of the six patterns the secrets gate exists to keep out
# of the repository. Indirection, not deletion: the module still works.
# Identity confirmed ON AIR from the compiled application payload (DEC-032), read from
# ChirpStack's decrypted uplink events -- not assumed from a wiring diagram.
from roster import (STM32_NODE1, STM32_NODE2, RAK4631_NODE2, RAK4631_NODE3,
                    T1000A_NODE1, HELTEC_1, HELTEC_2, LILYGO_2, LILYGO_1)

# NODE NUMBERING IS 1-BASED, FLEET-WIDE, AND KEYED TO CHIRPSTACK.
#
# ChirpStack device names are the authority: HELTEC-V3-Node1/2, LILYGO-T3v16-Node1/2,
# STM32-BL072Z-Node1/2, RAK4631-Node2/3. That name is a TAG on network_stats
# (device_name), so the convention is already in the dataset -- renaming devices to fit
# some other scheme would split that tag across the rename boundary, which is the same
# "InfluxDB cannot rename a tag in place" problem DEC-029 hit.
#
# The LILYGO constants were 0-based until 2026-08-30 and disagreed with ChirpStack, the
# Node Register and the key files. During the bench block that mismatch meant the ADR-on
# board was node2.h on LILYGO but node1.h on Heltec -- mirror images. Assuming symmetry
# would have put ADR on the wrong sibling and destroyed the within-vendor control, with
# NOTHING IN THE DATA LOOKING WRONG: a model would have separated device identity
# instead of ADR regime.
#
# LAGGING: the on-air payload strings are still THESLIL0 / THESLIL1 and will read
# THESLIL1 / THESLIL2 after the RAK4631-Node3 bench cycle. Payload CONTENT is not a
# feature -- only payload SIZE is (section 2.2), and the collector records phy_len, never
# the bytes -- so this lag changes nothing measurable. It was deferred rather than
# reopening E-009, which closed 2026-08-30T17:22:00Z.
SKETCH_NODES = [HELTEC_1, HELTEC_2, LILYGO_1, LILYGO_2]

# Not a device. ChirpStack logs a DUPLICATE copy of some successfully-attributed uplinks
# under a zero DevEUI -- three of the four sketch nodes, sporadically (DEC-031). The
# frames are NOT lost: every fcnt checked is present in network_stats. But the collector
# tails every device:*:stream:frame key, so these rows reach adr_uplink and never reach
# network_stats, and would trip the DEC-029 row-count assertion correctly but spuriously
# -- which is how a good assertion gets muted. Filtered as a NAMED, COUNTED exclusion.
ZERO_EUI = "0000000000000000"

ALL_DEVICES = None          # scope sentinel

KIND_EXPERIMENT = "experiment"   # deliberate traffic; real observation, wrong population
KIND_CUTOVER    = "cutover"      # config changed; the two sides are not comparable
KIND_GAP        = "gap"          # NOTHING WAS OBSERVED. Never zero-fill. Rule 4.
KIND_ARTIFACT   = "artifact"     # bring-up / contention; not an observation of baseline
KIND_DEVICE     = "device"       # node permanently out of the dataset; NOT a time window


class Exclusion(object):
    def __init__(self, eid, start, end, scope, kind, exact, reason):
        self.eid, self.start, self.end = eid, start, end
        self.scope, self.kind, self.exact, self.reason = scope, kind, exact, reason

    def covers(self, dev_eui, ts):
        if self.scope is not ALL_DEVICES and dev_eui not in self.scope:
            return False
        if self.start is not None and ts < self.start:
            return False
        if self.end is not None and ts > self.end:
            return False
        return True

    def __repr__(self):
        return "<%s %s>" % (self.eid, self.kind)


EXCLUSIONS = [
    Exclusion("E-001", _at(2026, 8, 16, 10, 56, 0, CDT), _at(2026, 8, 16, 10, 59, 0, CDT),
              ALL_DEVICES, KIND_ARTIFACT, True,
              "Collector validation traffic - synthetic, not benign behaviour."),

    # Bounds were never pulled from the journal. Encoded INEXACT deliberately; see
    # assert_inexact_are_subsumed(), which refuses to build unless E-003 swallows it.
    Exclusion("E-002", None, _at(2026, 8, 22, 0, 0, 0, UTC),
              ALL_DEVICES, KIND_GAP, False,
              "Collector down / crash-looping ~2.8 days before the DEB1 reboot. "
              "A COVERAGE GAP, not an observation of silence."),

    Exclusion("E-003", None, _at(2026, 8, 21, 22, 11, 0, CDT),
              ALL_DEVICES, KIND_CUTOVER, True,
              "Payload-length cutover 12 B -> 8 B (DEC-012). Payload size is a feature, "
              "so the two sides are not comparable and must never share a dataset."),

    Exclusion("E-004", _at(2026, 8, 21, 20, 59, 0, CDT), _at(2026, 8, 21, 21, 50, 0, CDT),
              [STM32_NODE2], KIND_EXPERIMENT, False,
              "G1 / DEC-009 / DEC-011 on-air testing, plus three forced rejoins."),

    Exclusion("E-005", _at(2026, 8, 21, 21, 46, 0, CDT), _at(2026, 8, 21, 21, 50, 0, CDT),
              [STM32_NODE2], KIND_EXPERIMENT, False,
              "Episode-driver smoke test at a NON-STANDARD 15 s cadence. Burst spans do "
              "not transfer across cadences."),

    # E-006 is STANDING, not a date range. Applied by apply_e006() in features.py.

    Exclusion("E-007", _at(2026, 8, 29, 9, 54, 0, CDT), _at(2026, 8, 29, 9, 54, 30, CDT),
              [STM32_NODE1], KIND_ARTIFACT, True,
              "Serial contention on the control node: an AT probe was opened while "
              "lora-uplinker held the port and the service swallowed two replies."),

    # Widened 2026-08-30. The note recorded ~10:05-10:12, but DEC-019 observed a SECOND
    # convergence burst at 10:43 CDT that the original bound left outside -- it would
    # have entered a clean dataset while still being bring-up. Widening is conservative.
    Exclusion("E-008", _at(2026, 8, 29, 10, 5, 0, CDT), _at(2026, 8, 29, 10, 45, 0, CDT),
              [RAK4631_NODE2], KIND_ARTIFACT, True,
              "Multi-port driver bring-up (DEC-018): test run, service cutover and two "
              "forced rejoins from the unconditional AT+BAND write. Widened to include "
              "the 10:43 CDT burst."),

    # CLOSED 2026-08-30 at the bench block. START STAYS OPEN -- this is a CUTOVER, not
    # an experiment window, so it excludes everything BEFORE the boundary, exactly as
    # E-003 does. The procedure originally said to set a start bound at block start and
    # leave the end open (the E-010 experiment pattern); that would have UN-EXCLUDED
    # every 12 B / fPort 1 sketch frame recorded before the block and silently reopened
    # the DEC-022 training-set leak the block exists to close.
    #
    # End bound is the observed end of the block, not intent: last disturbance was the
    # gateway restart at 17:20:27 UTC (DEC-038), all 8 nodes recovered by 17:21:31.
    # 17:22:00 is just past full recovery. Covers the reflash cutover AND the block
    # itself -- four flashes, six board resets and the outage drill -- in one entry.
    Exclusion("E-009", None, _at(2026, 8, 30, 17, 22, 0, UTC),
              list(SKETCH_NODES), KIND_CUTOVER, True,
              "Bench-block reflash (DEC-022/DEC-023/DEC-030). Sketch nodes sent 12 B on "
              "fPort 1 before this boundary and 8 B on fPort 2 after; payload length and "
              "fPort are both features, so the two sides must never share a dataset. "
              "Also covers the block itself: flashing resets the boards and forces "
              "rejoins, and the DEC-038 outage drill ran inside it."),

    Exclusion("E-010", _at(2026, 8, 29, 17, 21, 23, UTC), _at(2026, 8, 29, 19, 42, 37, UTC),
              [STM32_NODE2], KIND_EXPERIMENT, True,
              "Gate G1b (DEC-025/DEC-026). Deliberate experiment traffic."),

    Exclusion("E-011", _at(2026, 8, 29, 23, 21, 53, UTC), _at(2026, 8, 30, 4, 4, 17, UTC),
              [STM32_NODE2], KIND_EXPERIMENT, True,
              "Run 003 (DEC-030), the G2 input. Bounds closed from the run_end record, "
              "not from intent."),

    # DEC-039. Both bounds open BY DESIGN: this is not a window, it is a node that never
    # enters the dataset. The node is still POWERED AND DELIVERING, so its rows keep
    # arriving in InfluxDB and must be filtered HERE -- absence must never be assumed.
    Exclusion("E-012", None, None,
              [T1000A_NODE1], KIND_DEVICE, True,
              "T1000A-Node1 retired from the dataset permanently (DEC-039). Non-compliant "
              "on FOUR axes, not one: 5 B and 42 B payloads, fPort 5, ~2.5 min cadence "
              "against the 30 s fleet, and alternating ConfirmedDataUp -- a live DEC-005 "
              "violation measured on air 2026-08-30. Payload length is not settable in "
              "vendor firmware. Cost recorded in DEC-039: this removes the only LIVE "
              "source of the DEC-028 finding-1 bare-ACK confounder, so the 2.1b dl_ack==0 "
              "guard is exercised only by the collector --selftest pin. Do not remove it."),

    # DEC-039. Total for now, exactly as E-009 was before the bench block closed it. At
    # the RAK4631-Node3 reflash this becomes a CUTOVER -- start open, end at the boundary
    # -- and the node is readmitted. Do NOT set a START bound at reflash time: that is
    # the E-009 trap, and it would un-exclude every 15 B frame recorded before it.
    Exclusion("E-013", None, None,
              [RAK4631_NODE3], KIND_DEVICE, True,
              "RAK4631-Node3 excluded pending its own bench cycle (DEC-039): 15 B payload "
              "and ~5 min cadence against the 30 s fleet. Cadence is a THIRD leak "
              "dimension alongside payload length and fPort, so a payload-only reflash "
              "would NOT make this node admissible. Readmission also requires accounting "
              "for its two-JoinEUI DevNonce history (48 nonces under one JoinEUI, 4 under "
              "another; every other device on the network server has exactly one)."),

    # Registered BEFORE the drill started, end bound deliberately OPEN (the E-011
    # pattern), so a drill that wedges the node cannot leave contaminated data unmarked.
    # Close it from the OBSERVED end, never from intent.
    Exclusion("E-014", _at(2026, 8, 30, 19, 25, 49, UTC), _at(2026, 8, 30, 19, 42, 0, UTC),
              [HELTEC_2], KIND_EXPERIMENT, True,
              "Rejoin-after-session-loss drill (DEC-038). Server-side device_session "
              "cleared on HELTEC-V3-Node2 to test whether a RadioLib sketch node DETECTS "
              "a session it no longer has, rather than transmitting into the void. "
              "Server-side delete preferred over clearing NVS nonces: DevNonce is "
              "monotonic on v1.1 and a cleared device may be unable to rejoin at all. "
              "HELT2 chosen because it is ADR-OFF, so its rejoin produces a join with NO "
              "convergence burst (DEC-021), the cheapest disturbance available - and "
              "because it has a PROVEN USB reflash recovery path, exercised 2026-08-30. "
              "Its ADR-on sibling HELT1 is untouched, preserving the DEC-023 pair. "
              "CLOSED from the OBSERVED end: session cleared 19:26:05Z, node did NOT "
              "self-recover, external reset at 19:38 forced a fresh OTAA join at "
              "19:39:22Z (DevAddr 007fdff3, DevNonce 7->8), delivering normally by "
              "19:40:47Z. End set to 19:42:00Z, safely past full recovery. "
              "Result recorded in DEC-043."),

    # Phase 2 (DEC-048). Registered BEFORE launch with the START bound set and the END
    # deliberately OPEN -- the E-010/E-011 experiment pattern, NOT the E-013 cutover
    # pattern. With end=None this covers every STM32-Node2 row from the start bound
    # onward, so a crash mid-run cannot leave attack traffic unmarked. Close the end
    # bound from the run_end record in the DEC-035 run file, never from intent.
    # The start bound is the registration time, minutes BEFORE launch: the extra minutes
    # are on a node that is silent by design outside episodes, so nothing is lost, and
    # the error runs the conservative way.
    Exclusion("E-015", _at(2026, 9, 24, 21, 6, 0, UTC), _at(2026, 9, 28, 16, 14, 19, UTC),
              [STM32_NODE2], KIND_EXPERIMENT, True,
              "Phase 2 paired episode run (DEC-048): 60 x (mech_b, honest), 90 uplinks "
              "per arm at 30 s, seed 20260924, order randomised within pair, fresh OTAA "
              "join per episode. Deliberate experiment traffic -- the headline dataset, "
              "NOT benign baseline. CLOSED from the run_end record (2026-09-28T16:14:18.524Z), "
              "rounded UP to 16:14:19 so restore_benign and run_end sit inside the window."),

    # OPEN-J / Run 006 (DEC-071). Registered BEFORE the ADR-plugin restart, END OPEN -- the
    # E-015 pattern. Covers plugin bring-up, the profile move, the smoke test, the run and
    # the profile restore. Closed from the OBSERVED profile-restore time (2026-10-05).
    Exclusion("E-016", _at(2026, 10, 3, 16, 15, 0, UTC), _at(2026, 10, 5, 16, 1, 3, UTC),
              [STM32_NODE2], KIND_EXPERIMENT, True,
              "OPEN-J Run 006 (DEC-071): honest episodes with the server holding DR0 / max "
              "TX power via the fixed_dr0_maxpower ADR plugin on a cloned device profile. "
              "Benign-stuck-at-DR0 comparator -- NOT benign baseline and NOT Run 005. Covers "
              "plugin bring-up, profile move, smoke test, run and profile restore. Close the "
              "end from the OBSERVED profile-restore time, never from intent. CLOSED: "
              "Node2 moved back to the original profile at 2026-10-05 16:01:02.679Z "
              "(re-queried); end rounded UP to 16:01:03. run_end was 15:10:53.317Z."),

    Exclusion("C-001", None, _at(2026, 8, 21, 22, 11, 0, CDT),
              [STM32_NODE2], KIND_EXPERIMENT, True,
              "Attack node left at DR0 in Mechanism B state. Label RESOLVED as attack "
              "signal - KEEP the points, exclude from the BENIGN baseline only."),
]


def e003_floor():
    return next(e for e in EXCLUSIONS if e.eid == "E-003").end


def assert_inexact_are_subsumed():
    """An exclusion with unknown bounds cannot be filtered. Refuse to pretend otherwise.

    E-002's bounds were never recovered from the journal. That is survivable ONLY because
    E-003 excludes everything before 2026-08-21 22:11 CDT and therefore swallows it whole,
    along with E-001, E-004, E-005 and C-001. This proves that rather than assuming it: if
    E-003 is ever narrowed, the build stops here instead of silently admitting an
    unbounded coverage gap.
    """
    floor = e003_floor()
    unresolved = []
    for e in EXCLUSIONS:
        if e.exact or e.eid == "E-003":
            continue
        # A TOTAL exclusion -- both bounds open -- is safe despite being inexact: it
        # removes every row in its scope, so no unbounded window can leak through. That
        # is E-009: the sketch nodes are excluded ENTIRELY until the bench-block reflash
        # sets its bounds. Conservative, and it fails in the safe direction.
        if e.start is None and e.end is None:
            continue
        # A HALF-OPEN inexact exclusion is only safe if something else covers it. That is
        # E-002, whose bounds were never recovered from the journal.
        if e.end is None or e.end > floor:
            unresolved.append(e.eid)
    if unresolved:
        raise AssertionError(
            "Inexact exclusions not subsumed by the E-003 floor (%s): %s. Resolve their "
            "bounds before building a clean dataset." % (floor.isoformat(), unresolved))
    return floor


def assert_device_exclusions_are_total():
    """A KIND_DEVICE entry removes a node from the dataset entirely, for all time.

    Guarded because the failure mode is catastrophic AND silent. A KIND_DEVICE entry
    accidentally scoped ALL_DEVICES would empty the dataset, and under standing rule 4 an
    empty dataset is indistinguishable from a converged fleet emitting nothing -- the
    absence-as-no-information failure that DEC-006, DEC-026, DEC-029, DEC-031, DEC-035
    and DEC-036 have each produced once already.

    A KIND_DEVICE entry is also required to be TOTAL. A device exclusion with a bound on
    it is not a retirement, it is a cutover, and it belongs in KIND_CUTOVER where the
    E-003/E-009 "start stays open" reasoning applies to it.
    """
    bad = []
    for e in EXCLUSIONS:
        if e.kind != KIND_DEVICE:
            continue
        if e.scope is ALL_DEVICES or not e.scope:
            bad.append((e.eid, "scope is ALL_DEVICES or empty"))
        if e.start is not None or e.end is not None:
            bad.append((e.eid, "bounded; a bounded device exclusion is a CUTOVER"))
    if bad:
        raise AssertionError("Malformed KIND_DEVICE exclusions: %s" % bad)
    return [e.eid for e in EXCLUSIONS if e.kind == KIND_DEVICE]


def subsumed_by_e003():
    floor = e003_floor()
    return [e.eid for e in EXCLUSIONS
            if e.eid != "E-003" and e.end is not None and e.end <= floor]
