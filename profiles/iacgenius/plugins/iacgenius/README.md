# IaCGenius

IaCGenius for [Hermes Agent](https://github.com/NousResearch/hermes-agent): turn a
plain-language infrastructure request into **validated Terraform/OpenTofu and a reviewable pull request**.
The model proposes; the toolchain decides.

It is one plugin: the mission tools, the desk engine that keeps the record, the guard that refuses `apply`, and the
**IaC Board** dashboard tab.

## Install

```bash
hermes plugins install iacgenius
hermes plugins enable iacgenius
```

Then ask for infrastructure in plain language. Nothing else has to be running: the plugin starts its own engine for
each action. It uses only Python's standard library.

- **Validation tools:** put `terraform` (or `tofu`), `tflint` and `checkov` on the `PATH`. One that is missing is
  reported as `NOT_RUN`, never as a pass, and delivery stays blocked while `terraform validate` has not run.
- **Where your work goes:** the active Hermes profile's own plugin data folder,
  `<hermes home>/plugin-data/iacgenius/`. `state/` is the record and `missions/<mission id>/` holds each stack.
  Profiles do not share missions or remembered conventions.
- **Dashboard tab:** restart the dashboard after enabling the plugin if the tab does not appear.

The full Community Edition adds the `iacgenius` profile, its skills, the pinned toolchain and a separate desk service:
see the [repository](https://github.com/RajaRenga/iacgenius-ce).

## What it does

- Records every input in a **decision ledger** (STATED / SOURCE / MUST_ASK) and asks the costly or
  irreversible questions before any generation spend. The cloud + IaC tool are **locked at mission creation**.
- Freezes the agreed scope as **one build-sheet hash**; generation runs only on the frozen revision.
- Grounds every resource argument on the **pinned binary provider schema** (`terraform providers schema -json`),
  not on prose. Read-only MCPs (Terraform registry, AWS Knowledge, DeepWiki) are guidance only.
- Runs the deterministic toolchain — `terraform fmt/init/validate`, `tflint`, `checkov`, and a secret scan —
  and records each as evidence with tool + version. A scanner that did not run is `NOT_RUN`, never `PASS`.
- Repairs within a **bounded budget**, then escalates to a person. Soft findings need a **named human acceptance**.
- Works on **one exact set of files**. Validation, approval and delivery all name the same snapshot digest; change one
  byte and the evidence and the approval no longer count.
- Packages each mission (the `.tf` stack plus a separate `work/` provenance folder) as a zip inside the mission's own
  folder. Delivers a PR with exactly the approved files, reported as `VERIFIED` only after GitHub confirms the open PR
  and every file has been read back and compared. A PR that could not be created is `FAILED`.
- Shows it all on the **IaC Board** tab: state, evidence with tool and version, repair budget, what is still open and
  who acts next. The board shows what the desk recorded, never invented live state.

## What a mission folder may contain

Terraform and plain text files. Links, binaries, other dotfiles (such as `.tflint.hcl` or `.checkov.yaml`, which can load
code), state files and unreadable files are refused by name, not skipped, and so is a missing folder. `.terraform/` is
ignored. `work/` belongs to the desk and is never part of the pull request.

## What the checks may run

`terraform validate` runs provider binaries, so the project does not choose freely:

- A person approves running the checks on a mission's code, through Hermes's approval prompt.
- The tools run on a private copy, from an empty directory, without credentials.
- Only these HashiCorp providers can be installed: archive, aws, awscc, azuread, azurerm, cloudinit, google, google-beta,
  helm, kubernetes, local, null, random, time, tls. The AWS provider must be the agreed version.
- Modules must be directories of the mission. Remote modules are not downloaded.
- Your own Terraform CLI configuration (mirrors, development overrides) is not used.

## Surfaces used

- Tools: `iacg_mission` (structured desk access), `iacg_templates` (read-only grounding guidance).
- Hooks: `pre_llm_call` (the mission board summary on the first turn), `pre_tool_call` (the hard boundary below).
- Dashboard tab: `/iacg-board`, with a small backend that serves the board page.
- No middleware. No override of Hermes core.

## Disclosure (what it runs and reads)

- Runs its bundled engine (`iacg_desk/`) as a **subprocess** from the plugin's own folder, in Python's isolated mode, with a
  small allowlisted environment that leaves out your model and cloud keys.
- If the full edition's installer wrote a `local.json`, the plugin talks to that desk service over a local **Unix socket**
  instead. The service answers one Hermes profile and cannot confirm, approve or deliver.
- The engine runs the validation toolchain. `terraform init` **fetches providers from the public registry**
  (read-only network) into a shared cache; `tflint`/`checkov` run locally. The secret scan reads the mission tree.
- **Hard-refuses** `terraform apply` / `tofu apply` / `destroy` and cloud **write** commands (`aws`/`gcloud`/`az`/
  `kubectl` writes) at `pre_tool_call`. While the plugin is enabled this covers **every terminal call of every
  session**, not only IaCGenius missions. It holds **no cloud credentials** and never changes cloud state.
- `validate`, `confirm`, `approve` and `deliver` each raise Hermes's approval prompt; a person must grant them, so they do not
  run unattended. The prompt names the files, the snapshot and the target repository. Answering "always" covers only that
  snapshot (for `validate`, that mission).
- Delivery to GitHub uses `IACG_GITHUB_TOKEN` from Hermes's secret scope, only after the gates pass and a human
  approval. It creates a branch, one commit and a pull request. No other network writes. No telemetry, no self-update.
- The board page runs in a sandboxed frame (scripts allowed, no same-origin access).

## Coming from `iacg-desk` and `iacg-board`

Those two plugins are now this one. Remove them first, so the tools and the tab are not registered twice:

```bash
hermes plugins remove iacg-desk
hermes plugins remove iacg-board
hermes plugins install iacgenius && hermes plugins enable iacgenius
```

Each profile starts with an empty record. The old plugins kept missions in one shared folder (`~/iacg-work`); to continue
one, create a new mission and copy its `.tf` files into the folder it reports.

## Limits

- **Linux only** is supported and tested.
- It **proposes** validated code and a PR; a person applies the infrastructure elsewhere. It never applies.
- Early build (0.3.0). Validation truth comes from the real binaries; the desk never claims a scan it did not run.

Apache-2.0. Part of [IaC Genius Community Edition](https://github.com/RajaRenga/iacgenius-ce).
