# YASAFlaskified

**Open-source web platform for automated polysomnography analysis.**

AI-based sleep staging + AASM-compliant respiratory scoring + multilingual clinical reports (NL/FR/EN/DE).

[![Live](https://img.shields.io/badge/live-slaapkliniek.be-blue)](https://slaapkliniek.be)
[![psgscoring](https://img.shields.io/pypi/v/psgscoring?label=psgscoring)](https://pypi.org/project/psgscoring/)
[![License](https://img.shields.io/badge/license-BSD--3-green)](LICENSE)
[![CI](https://github.com/bartromb/YASAFlaskified/actions/workflows/ci.yml/badge.svg)](https://github.com/bartromb/YASAFlaskified/actions/workflows/ci.yml)
<!-- static release badge: the dynamic github/v/release endpoint intermittently
     fails with "Unable to select next GitHub token from pool" (shields.io token-pool
     rate limit). Bump the version here on each new release. -->
[![Release](https://img.shields.io/badge/release-v0.40.13-blue)](https://github.com/bartromb/YASAFlaskified/releases/latest)

## Demo

~90-second walkthrough of the full pipeline: landing → sign in → anonymised EDF upload → channel selection (thermistor and nasal pressure separately) → analysis → dashboard → report with provenance table (including the autonomic arousal re-ranking row) → event review on the signals.

[![Demo video — click to play](images/demo-poster.png)](https://github.com/bartromb/YASAFlaskified/releases/download/v0.38.6/en.mp4)

Available in 🇬🇧 [English](https://github.com/bartromb/YASAFlaskified/releases/download/v0.38.6/en.mp4) · 🇧🇪 [Dutch](https://github.com/bartromb/YASAFlaskified/releases/download/v0.38.6/nl.mp4) · 🇫🇷 [French](https://github.com/bartromb/YASAFlaskified/releases/download/v0.38.6/fr.mp4) · 🇩🇪 [German](https://github.com/bartromb/YASAFlaskified/releases/download/v0.38.6/de.mp4). Full-HD (1920×1080), ~9 MB each. The recording in the video is synthetic (`myproject/generate_demo_edf.py`) — no patient data.

## Paper

> Rombaut B, Rombaut B, Rombaut C, et al. **Graded evidence in place of thresholds: an open-source, AASM-compliant method for respiratory event detection in polysomnography.** Manuscript in preparation, 2026.

Technical supplement: **[psgscoring Technical Reference](https://github.com/bartromb/psgscoring/wiki/Technical-Reference)**

## What it does

Upload an anonymised **EDF or BDF** recording via browser → receive a complete
PSG analysis within 5–10 minutes. No local Python, Docker, or GPU required.
BDF is read natively — 24-bit stays 24-bit, with no conversion step that would
clip a DC-coupled amplifier's range.

**Try it:** [slaapkliniek.be](https://slaapkliniek.be) — request a free account via the corresponding author.
The two-tile landing (referral portal for GPs / EDF analysis for sleep professionals) is available at `/start`, and shows on `/` for the hosts listed in `LANDING_HOSTS` (config.json or `YASAFLASKIFIED_LANDING_HOSTS`). Production keeps that list empty since 2026-09-30, so slaapkliniek.be shows the product page with embedded login; the app itself starts at `/analyse` (login required).

### Recent (September 2026)

- **Autonomic arousal re-ranking** — on montages with a finger plethysmogram
  and heart-rate channel, arousal candidates are re-ranked by a frozen
  logistic model over pulse-wave and heart-rate features (pre-registered
  replication on 40 held-out nights: median ΔF1 +0.0097, p = 0.0001, count
  unchanged; AHI never touched). The report's provenance table shows whether
  it ran, and why not when it didn't. *Since v0.39.2 the U-Net arousal
  detector is the default and the re-ranker only runs under the LightGBM
  fallback (a montage without EOG or chin EMG).*
- **Measured in the FDA currency** — respiratory event agreement expressed
  exactly the way 510(k) autoscorers report it (percent agreement on pooled
  epochs vs a 2-of-3 scorer consensus): median PPA 78.8 % across all 220
  three-scorer panels of a 12-scorer reference set — at or above published
  FDA-cleared figures, with the population caveats stated.
- **The report tells you how much to trust it** — expected human
  inter-scorer agreement at this disease burden printed next to the event
  table (a property of the recording, not the software); central apneas
  carry an explicit manual-confirmation advisory; positional phenotypes are
  only claimed when the recorder's position coding is recognised.
- **Split-nights in halves** — diagnosis and titration are indexed
  separately; severity, phenotypes and stage-AHIs are never asserted across
  two incomparable halves.

### Analysis pipeline

| Step | What | How |
|------|------|-----|
| 1 | Sleep staging | YASA LightGBM (Vallat & Walker, *eLife* 2021) |
| 2 | Respiratory scoring | psgscoring — AASM Manual rules, graded evidence, measured bias corrections |
| 3 | Arousal detection | 1D U-Net on EEG + EOG + chin EMG (`unet_v1`, default since v0.39.2); without EOG or chin EMG it falls back to the multi-derivation EEG + LightGBM chain with autonomic re-ranking, and the report says why |
| 4 | PLM scoring | AASM rules + WASM criteria |
| 5 | SpO₂ analysis | ODI 3%/4%, baseline (P90), T90, hypoxic burden (Azarbarzin 2019) |
| 5b | Beyond the AHI | Pulse response per event (ΔHR), arousal burden, Edwards low-arousal-threshold score, descriptive endotype clues (since v0.40.0) |
| 6 | Signal quality | Per-channel grading (flat-line, clipping, disconnect), file-invariance tested |
| 7 | Clinical reports | PDF, Excel, EDF+, FHIR R4 — NL/FR/EN/DE |

### Key features

- **AHI across profiles** — every study scored under several profiles, with the
  matrix in the report, so a severity class that depends on the hypopnea rule is
  visible rather than implied by a single number
- **Graded evidence** — the AASM Rule 1A conjunction as a product of graded
  terms rather than a chain of yes/no cuts; on MESA (n=150, held out) that
  raises event agreement over the rule cascade without costing AHI accuracy
- **Bias corrections with the measurement attached** — systematic over- and
  under-counting correction with per-fix event counters; every change carries
  the measurement that motivated it in the psgscoring `CHANGELOG`
- **Visual event review** — an administrator route (`/review/<job_id>`) that
  draws every scored respiratory event with its signals, its qualifying rule,
  and the neighbouring events that were *not* scored
- **Split-night studies** — the transition to titration is detected from flow
  amplitude and SpO₂ baseline together, and the diagnostic and therapeutic
  halves are indexed separately. The headline is the half without therapy: a
  single average over both hides exactly the diagnosis you are looking for
- **BDF and DC-coupled amplifiers** — 24-bit BDF is read natively, and a
  standing DC offset (which makes EEG look like a flat line no gain can fix) is
  detected and removed with a high-pass before analysis, with a note in the
  report
- **Scoring profiles from psgscoring** — the profile list fills itself from the library (22 profiles: AASM v1–v3 rule sets, CMS 4 %, Chicago 1999, breath-graded and dual-sensor variants); the reference deployment runs `aasm_v3_breath_dual`
- **Interactive EDF browser** — event overlay with epoch navigation
- **Multi-site access control** — data isolation per clinical centre, enforced from a `job` table in the database on every job route ([details](MULTI_SITE_GUIDE.md#toegangsmodel-klinische-sites-binnen-één-stack))
- **Representative epoch examples** — signal snapshots in PDF report for clinical review

## Validation

- **PSG-IPA** (PhysioNet): 5 recordings, 59 scorer sessions — bias +1.69/h, MAE 1.76/h, r = 0.997, weighted κ = 0.839, severity concordance 4/5
- **MESA** (NSRR, single scorer): on n=150 the rule cascade `aasm_v3_rec` has a bias of **−1.4/h** against a like-for-like reference (MAE 10.1/h against the standard reference), and breath-graded scoring raises event F1 by +0.029 (p = 7·10⁻⁸). On 140 of those nights, pre-registered, the current default `aasm_v3_breath_dual` reaches bias **+0.5/h**, MAE 8.0/h, event F1 0.557. The often-quoted −5.3/h is measured against a reference that credits hypopneas qualifying only through an arousal — a limb this profile does not apply — so about three quarters of it is a rule we do not run rather than events we miss. Both figures and the caveats are in the [psgscoring README](https://github.com/bartromb/psgscoring#validation)
- **AZORG** (approved, EC 2026-07-23): n≥50, Bland-Altman, weighted κ — protocol AZORG-YASA-2026-001

Five recordings and one external cohort is enough to expose defects, not
enough to represent another centre's population. If you are considering this
software, see **[Using it in your own centre](#using-it-in-your-own-centre)**.

## Release policy

Releases are **measurement points, not milestones**. Several may be cut on the
same day: each one pins a validated combination of this app and a `psgscoring`
version, and the version number is what makes that combination citable.

Scored output is produced by `psgscoring`, so the stability guarantee lives
there — in the **profiles**, not in this app's version number. `mesa_shhs` and
`chicago_1999` are frozen because they reproduce published results; the other
profiles track the current best understanding of the AASM rules and may move
when a measurement justifies it.

If you need scored values to stay identical across time, pin both: the
`psgscoring` version in `requirements.txt` (also recorded in
`myproject/version.py` as `PSGSCORING_VERSION`) and the profile you selected.
A profile name alone is not a guarantee.

## Self-hosting

**One command, fresh server.** On a vanilla Ubuntu 22.04+ / Debian host,
[`deploy.sh`](deploy.sh) installs the whole stack — Docker, Nginx, UFW, a
generated `SECRET_KEY`, the job-registry backfill, and optionally a Let's
Encrypt certificate:

```bash
curl -sSL https://raw.githubusercontent.com/bartromb/YASAFlaskified/main/deploy.sh \
  | sudo YASA_USER=yourname YASA_DOMAIN=yourdomain.com bash
```

`YASA_USER` is **required** when piping: there is no tty to ask, and no
`SUDO_USER` to infer from. `YASA_DOMAIN` is optional but triggers the Let's
Encrypt certificate — without it you get an HTTP-only site.

It is version-agnostic: it installs whatever `myproject/version.py` declares,
so it does not need bumping per release.

**Re-running it does not reset your configuration.** It keeps `.env` and
`instance/config.json` — deliberately, since those hold your `SECRET_KEY` and
admin password. If you need a genuinely clean install, use
[`redeploy.sh`](redeploy.sh), which purges the application directory and
generates a **new** admin password. It also rewrites the Nginx site file, so
pass `YASA_DOMAIN` again or the TLS block that certbot added is lost.

**Existing Docker host.** If you already run Docker and want to manage Nginx
and TLS yourself:

```bash
git clone https://github.com/bartromb/YASAFlaskified.git
cd YASAFlaskified
cp .env.example .env   # configure SECRET_KEY, database path
docker compose up -d
```

Requirements: Docker, 4+ GB RAM. The platform runs on CPU only (Hetzner Ryzen 9 5950X, 128 GB RAM in production).

Upgrades, backups, rollback and the multi-site setup are in
**[DEPLOY_RUNBOOK.md](DEPLOY_RUNBOOK.md)**.

## Using it in your own centre

Other sleep centres are explicitly invited to install this, modify it, and
test it against their own scoring — BSD-3, no licence fee, no permission
needed. What we ask in return is not payment but contradiction: numbers from
your own cohort, especially where they disagree with ours.

Three routes: a free account on [slaapkliniek.be](https://slaapkliniek.be) for
pseudonymised recordings, self-hosting via `deploy.sh` above, or
`pip install psgscoring` to run the scoring logic inside your own pipeline.

**Before you rely on it, read these.** They are here rather than in the small
print because we have an interest in you adopting the software:

1. **Not a medical device.** Not CE-marked (MDR 2017/745), not FDA-cleared.
   Research software. Every report requires physician review before any
   diagnostic or therapeutic decision.
2. **Validated on five recordings and one external cohort.** See
   [Validation](#validation). Montages, sensors and scoring habits differ per
   centre, and the two cohorts contradict each other on some points.
3. **Test it against your own scoring first.** Score a few dozen recordings
   your team has already read, and look at Bland-Altman and weighted κ — not a
   mean AHI. An average hides exactly the spread that matters.
4. **The AHI is an estimate, and the report shows how much it moves.** Each
   study is scored under several profiles and the report carries the resulting
   matrix, so you can see whether the severity class survives a different
   hypopnea rule. On one split-night recording the diagnostic AHI ran from 83.5
   to 127.1/h across two accepted rules — the clinical picture held, the number
   did not. (An earlier A/B/C "robustness grade" was removed in v0.15.0: a
   coloured letter reads as a quality verdict, and it assumed strict ≤ standard
   ≤ sensitive, which measurement contradicted.)
5. **Personal data stays your responsibility.** The hosted instance runs in the
   EU (Hetzner, Germany), but upload only pseudonymised recordings; use
   [`anonymize_edf.py`](anonymize_edf.py), which handles BDF unchanged and
   leaves the signal data byte-for-byte identical. Note that anonymising the
   *filename* does not touch the header — the patient and recording identifiers
   live inside the file. For identifiable data, self-host —
   your centre then remains the data controller.
6. **No support SLA.** This is one clinical team, not a company. Issues are
   read and usually answered, with no guaranteed response time. To keep scored
   values identical over time, pin both the `psgscoring` version and the
   profile; only `mesa_shhs` and `chicago_1999` are frozen.

Considering it, or already tested it and your numbers differ? The latter is
what we most want to hear — *bart.rombaut@gmail.com*.

## Stack

Python 3.11 · Flask/Gunicorn · Redis 7 + RQ · MNE-Python · YASA 0.7 · psgscoring · ReportLab · Docker Compose

## Standalone library

The respiratory scoring algorithms are available as a standalone Python library:

```bash
pip install psgscoring
```

See [github.com/bartromb/psgscoring](https://github.com/bartromb/psgscoring) for documentation and the [Technical Reference](https://github.com/bartromb/psgscoring/wiki/Technical-Reference) for signal-processing details.

## Citation

```bibtex
@article{rombaut2026psgscoring,
  title     = {Graded evidence in place of thresholds: an open-source,
               {AASM}-compliant method for respiratory event detection in
               polysomnography},
  author    = {Rombaut, Bart and Rombaut, Briek and Rombaut, Cedric},
  year      = {2026},
  note      = {Manuscript in preparation}
}
```

## Disclaimer

**YASAFlaskified and psgscoring are research software — not medical devices.** Not CE-marked (MDR 2017/745) or FDA-cleared. All reports include an explicit disclaimer and require physician verification before clinical action. See **[DISCLAIMER.md](https://github.com/bartromb/YASAFlaskified/blob/main/DISCLAIMER.md)** for the full text.

## License

BSD-3-Clause. See [LICENSE](LICENSE).

---

*Contact: bart.rombaut@gmail.com*
