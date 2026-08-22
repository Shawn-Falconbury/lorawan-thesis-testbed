# Frozen ML environment - thesis-env

**Frozen 2026-08-21.** `requirements.txt` in this directory is the SINGLE AUTHORITY on
library versions for this thesis. Chapter 3 section 3.5.4 cites this file; it does not
restate version numbers in prose. Maintaining version strings in two places is what
produced two rounds of already-wrong documentation.

## Provenance

| Field | Value |
|---|---|
| Host | DEB1 - network-server / ML host |
| Virtualenv | $HOME/thesis-env |
| Python | 3.13.5 |
| Platform | Linux 6.12.101+deb13-amd64, glibc 2.41 (Debian 13 Trixie) |
| Lockfile | requirements.txt, 155 packages, pip freeze --all |
| sha256 | ddfc0e79978abf6956dbdd2e2fcf32bdf622e40b5589b37fec127b9329d2b4be |

## Core pins

    scikit-learn==1.9.0      numpy==2.5.0        pandas==3.0.3
    tensorflow==2.21.0       keras==3.15.0       scipy==1.18.0
    matplotlib==3.11.0       seaborn==0.13.2     psutil==7.2.2
    influxdb-client==1.50.0  redis==8.1.0        chirpstack-api==4.19.0
    protobuf==7.35.1         pip==26.1.2         setuptools==82.0.1

pip and setuptools are pinned deliberately (--all), because a differing build backend
can resolve different wheels.

### These are NOT the versions in the original methodology draft

Planning specified scikit-learn 1.7.2 / TensorFlow 2.18.0 / numpy 2.3.4 / pandas 2.3.3.
The live environment had already drifted past all four. pandas 3.0 is a MAJOR version -
copy-on-write by default, deprecated APIs removed.

The freeze captures what the experiment ACTUALLY RUNS ON, not what was planned. Do not
correct the lockfile back toward the draft; correct the draft to cite the lockfile.

## Validation at freeze time

validate_env.py - all 8 checks PASS:

- IsolationForest (n_estimators=100, contamination=0.05)
- OneClassSVM (rbf, nu=0.05, gamma=auto) with StandardScaler
- Autoencoder (TensorFlow/Keras, Adam, MSE)
- Metrics: f1_score, confusion_matrix, roc_auc_score
- merge_asof sparse-to-dense join  <- the DEC-006 device-window join
- Forward-filled ADR state         <- the DEC-009 carried-state features
- groupby + resample windowing
- pandas 3.0 copy-on-write semantics

The last four matter more than the estimators. pandas 3.0 copy-on-write is the
realistic breakage risk for this pipeline, and the feature design rests entirely on
merge_asof and forward-fill. Re-run validate_env.py after ANY environment change.

Resolution check: pip install --dry-run -r requirements.txt resolves 0 packages, so the
lockfile is internally consistent and exactly satisfied by the live environment.

## The rule

DO NOT UPGRADE ANYTHING IN THIS ENVIRONMENT FOR THE DURATION OF THE STUDY.

Baseline and attack runs must be trained and evaluated under identical libraries. An
upgrade between them does not merely make documentation stale - it INVALIDATES THE
COMPARISON ITSELF, because a measured difference could come from the library rather
than from the detector.

pip currently offers an upgrade to 26.2.1. Decline it. Declining upgrades is the
purpose of this file.

If an upgrade becomes genuinely unavoidable:

1. Record it in the vault Decision Log with the reason.
2. Re-freeze, re-run validate_env.py, note the new sha256 here.
3. Treat all data collected before the change as a SEPARATE DATASET - the same
   discipline as the 8-byte payload cutover (DEC-012, exclusion E-003).

## Reproducing

    python3.13 -m venv thesis-env
    ./thesis-env/bin/python -m pip install -r requirements.txt
    ./thesis-env/bin/python validate_env.py     # expect: ALL PASS

Related: vault DEC-012 (payload parity), DEC-013 (collector), Chapter 3 sections
3.2.3, 3.5.4, 3.11.
