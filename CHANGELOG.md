# Changelog

All notable changes are recorded here. Cloudmake follows semantic versioning
once a version is published as a GitHub release.

## Unreleased

## 1.1.3 - 2026-12-03

- Classify Colab allocation failures by the terminal CLI exception. An HTTP 503
  fails after one allocation attempt even when a traceback quotes
  `TooManyAssignmentsError`. Genuine capacity rejections retain bounded retry.

## 1.1.2

- Add host-side deadlines for Colab ownership checks, metadata reads and source
  setup so a hung client releases the session lock before target submission.
- Retry transient read-only authentication and access checks. Let explicit
  cleanup reach the selected session without another discovery probe.
- Record failed Colab target preflight as `not_submitted` and preserve
  at-most-once target delivery.
- Reconcile unresolved Colab allocations across invocations, reusing late
  named sessions and bounding replacement attempts.
- Verify uploaded Colab source against its archive digest before extraction.

## 1.1.1 - 2026-09-12

- Reorganize the stateless source tree by ownership under `cmd/`, `core/`, and
  `backend/`, while preserving the installed `PREFIX/bin/cloudmake` command.
- Reconcile UofT ancestry with the shared release/1.x source layout. This is a
  source-organization release with no product semantic change.

## 1.1.0 - 2026-09-12

Compatibility notice: v1.1.0 intentionally changes Cloudmake's collection and
source-selection contract. It is not a transparent drop-in replacement for
v1.0.1. The minor-version compatibility exception was approved before this
contract had external adoption; every v1.0.1 project must still complete the
documented migration preflight before upgrading.

- Make Colab doctor reject the reproduced local `google-colab-cli` kernel-client
  API mismatch before probing account access or allocating compute.
- Clarify that Colab reuse is limited to the current live runtime and document
  the provider CLI's independent Python requirement for clean installations.
- Document that the official Colab keep-alive daemon requires its client host
  to remain awake and online for session reuse.
- Record that UofT course projects own environment dependencies and that the
  teaching release does not rely on Dev Container functionality.

- Move Cloudmake-owned collection output to `.cloudmake/artifacts/`, reserve
  root `.cloudmake/` from synchronization and fingerprinting, and return root
  `artifacts/` and `.artifacts/` to ordinary project source without migrating or
  dual-writing legacy output.
- Add an artifact migration preflight, including the rollback privacy rule to
  ignore `.cloudmake/artifacts/` in both `.gitignore` and `.cloudmakeignore`.
  Positively identified v1 collection output blocks remote synchronization until
  excluded, deliberately changed/removed, or explicitly accepted by exact
  fingerprint as project source.
- Keep UofT course repositories and other consumers with immutable v1.0.1 pins
  on that version until their maintainers explicitly review the new reserved
  namespace, add the required ignores, complete the preflight, and advance the
  pin in those repositories.
- Add invocation-only `--idempotent` target semantics and
  `--replay-for=DURATION` bounded delivery policy. No current backend can prove
  fenced non-overlap at every ambiguous boundary, so all reject the replay
  request before provider contact. Normal nonzero Make results remain final.
- Make that rejection descriptor-driven: bundled API-1 backends explicitly
  declare `BACKEND_TARGET_REPLAY := none`, older API-1 descriptors default to
  `none`, and the shared contract rejects unknown values.
- Normalize run provenance with the existing v1 lifecycle/submission fields and
  additive replay safety, target semantics, delivery policy, and ordered attempt
  evidence.
- Add the Day 1 stateless remote Make tutorial and link it from the README.

## 1.0.1 - 2026-09-07

- Accept the notebook kernel's injected `-f <connection-file>` argument when
  running the remote Colab control-state probe, while retaining strict argument
  validation for local control-state receipt parsing.

## 1.0.0 - 2026-09-07

- Establish the stable stateless Cloudmake base release. Durable workspaces,
  checkpoints, and cross-VM restoration are outside this release line and begin
  with the stateful 2.0 series.
- Add opt-in, deadline-bounded retry for positively classified Colab allocation
  capacity failures, with exponential backoff, temporary-failure exit status,
  and allocation attempts recorded in the existing run provenance.

## 0.9.1 - 2026-09-07

- Derive the default native Colab session from stable local project identity,
  while preserving explicit `COLAB_SESSION` values and existing v0.9
  `cuda-build` state, with an explicit per-project command to persist migration.
- Replace the two-shot Colab readiness check with configurable deadline-bounded
  polling, cleaning up only a never-ready session created by that invocation
  and never replaying a project target.
- Confirm missing remote Colab control state before treating it as a fresh/reset
  runtime, refuse synchronization when control-state reads are ambiguous, force a
  full stateless source sync, support an optional idempotent session-preparation
  target with source-bound receipts, and record structured lifecycle and
  retry-safety provenance.

## 0.9.0 - 2026-08-28

- Separate expected nonzero Colab Make results from notebook infrastructure
  exceptions, preserving project output and exit status without exposing an
  internal `CalledProcessError` traceback.
- Print compact execution-context banners with the known backend, accelerator,
  resource identity, and started/reused state, and persist explicit accelerator
  selection for subsequent project targets.
- Add the `local` reference backend. Project targets invoke the selected
  project's `Makefile` directly, with no engine dispatch, source transfer,
  session, or injected Make variables, while preserving Cloudmake selection,
  provenance, and target-agnostic artifact collection.
- Define local execution as the semantic baseline that remote backends must
  preserve while adding only transport and provider lifecycle behavior.

## 0.8.0 - 2026-08-25

- Add the `ssh` / `host-ssh` backend and locally persisted `--host` selector for
  incremental execution on any existing user-managed OpenSSH host without
  provisioning, lifecycle control, credential handling, or Git-based transfer.
- Bundle read-only generic, OCI Always Free, and GCP `e2-micro` SSH alias
  templates with installed-runtime listing and rendering commands.
- Document Kaggle's current preinstalled GPU framework/JIT surfaces and clarify
  that its image does not guarantee the standalone `nvcc` compiler.
- Sharpen the project narrative around fragmented accelerator-cloud access and
  distinguish that problem from mature general-purpose CPU cloud tooling.
- State the non-goal principles explicitly, including that Cloudmake preserves
  rather than changes the intended capabilities of backend VMs and runtimes.
- Document transport-aware incremental source synchronization and the separate
  incremental Make behavior available in reusable remote workspaces.

## 0.7.0 - 2026-08-25

- Remove legacy direct-engine `build`, `test`, and `run` shortcuts so every
  project target enters through the single generic dispatch path.
- Make user documentation explicit that example target names are supplied by
  the project's Makefile, and move the internal engine contract to maintainer
  documentation.
- Document Cloudmake's deliberate non-goals and the responsibilities retained
  by projects, provider clients, developers, and cloud services.
- Replace the externally hosted SVG license badge with a portable Apache-2.0
  license link.

## 0.6.0 - 2026-08-25

- Add the `lightning` / `lightning-studio-ssh` backend for persistent CPU and
  GPU Studios through the shared SSH, rsync, remote-Make, and artifact surface.
- Reconcile running Studios onto the requested machine with Lightning's explicit
  switch operation and keep remote state in the documented persistent Studio
  home.
- Keep Lightning login and SSH keys provider-owned, with read-only doctor checks,
  exact SSH-identity references, and offline lifecycle/security regressions.

## 0.5.1 - 2026-08-25

- Remove the hosted live-Colab workflow and its GitHub-secret credential-copy
  path. Live provider gates now run only from a locally authenticated host.
- Add a regression assertion that GitHub workflows never reference repository
  or environment secrets.
- Clarify that Cloudmake delegates authentication to local provider clients and
  never exports, reconstructs, or stores their credentials in hosted CI.

## 0.5.0 - 2026-08-25

- Install the complete Cloudmake runtime instead of only the launcher.
- Add bounded Colab readiness retry without retrying project targets or
  destructively recreating an ambiguously owned session.
- Add artifact file-count, size, archive-size, and expansion-ratio limits.
- Add local execution provenance with hashed Make-assignment values.
- Refuse unmistakable private keys and access tokens before source transfer.
- Prevent failed collection targets from exposing stale artifact archives.
- Add cross-platform CI, scheduled upstream-project checks, a manual live Colab
  gate, and checksummed release automation.
- Add contributor, security, and release policies.

## 0.4.3 - 2026-08-24

- Initial public project with Colab, Kaggle, Codespaces, and paid Colab SSH
  backends; external-project dispatch; artifact collection; resilience controls;
  and real NVIDIA and GPU MODE CUDA regressions.
