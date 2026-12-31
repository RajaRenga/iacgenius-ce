![IaC Genius Community Edition](docs/media/marketplace-banner.png)

# IaC Genius Community Edition

Describe the infrastructure you want in plain English. IaCGenius writes the Terraform (or OpenTofu),
runs the real validators over it, fixes what it can within a fixed budget, and hands you a pull request
to review. It runs on [Hermes Agent](https://github.com/NousResearch/hermes-agent).

It never applies anything. You remain the one who runs `terraform apply`, somewhere else, after you have
read the diff. IaCGenius holds no cloud credentials and does not need them to validate.

**New to it? Start with the [getting-started guide](docs/GETTING-STARTED.md)** — a screenshot-driven
walkthrough of a real mission: set it up, ask for something, watch it validate, read the board, make the
decisions, and finish with a PR or a download. The shorter [user workflow](docs/WORKFLOW.md) covers the
same path as a quick reference.

## See it in action

You describe the infrastructure; IaCGenius writes it, runs the real validators, and shows you the
evidence on a board. The model proposes — a deterministic, credential-less desk decides what is true:

![IaCGenius CE architecture](docs/media/diagrams/ce-architecture.png)

Each mission card shows the tool and version behind every check, the repair budget, exactly what is still
open, and a plain-language next step. A card can say `failed` while the code is perfectly valid — that
means a decision is pending, not that the Terraform is wrong:

![The IaC mission board](docs/media/screens/guide-01-board.png)

Interactive diagrams (zoom, trace the flow, read the source behind each box):
[architecture](docs/media/diagrams/ce-architecture.html) ·
[mission journey](docs/media/diagrams/ce-workflow.html) ·
[where your work lives](docs/media/diagrams/ce-dataflow.html).

## How it works

Ask for something like "a private RDS database with customer-managed encryption." IaCGenius writes down
what you said in a decision ledger, then asks the few questions that actually cost money or cannot be
undone before it spends anything. It pins the Terraform and provider versions and checks every resource
argument against the real provider schema (`terraform providers schema -json`) instead of guessing, drawing
on read-only registry knowledge (the Terraform MCP, AWS Knowledge MCP, DeepWiki) as guidance.

Then it generates the stack and runs the toolchain: `terraform validate`, `tflint`, `checkov`, and a secret
scan. Correctness problems block. Security findings are yours to accept or fix, by name; IaCGenius will not
quietly pass them. It repairs within a bounded budget, then stops and asks a person. Everything it did
shows up on a board with the tool, the version, and the result. A scanner that did not run is marked
`NOT_RUN`, never `PASS`.

When you are happy, it opens a PR with exactly the files you approved and the decision ledger as its body, then
reads the commit back to confirm it landed. On the AWS edition an operator does this last step on the host: see
[decisions on the host](deploy/aws-single/README.md#confirm-approve-and-deliver).

## Your work, kept in one folder

Each mission is one folder. The generated `.tf` files sit at the top. A separate `work/` folder keeps what
was decided and who decided it: the ledger, the frozen build sheet, the validation evidence, the named
acceptances. A `README` in the folder explains how to pick it up again later. Ask IaCGenius to `package` a
mission and it zips the whole folder, so you can download it from the dashboard Files tab and explore it
offline.

## It remembers your conventions

Tell IaCGenius once that your region is `us-east-1`, or your naming prefix, owner tag, or retention
policy, and it stops asking. Declared facts are kept as small knowledge cards (Open Knowledge Format,
with who said it and when) and reused across missions: a new stack resolves your region from knowledge
instead of asking again, and the build brief carries those facts as inputs. You can still override any
of them per mission by saying so. Use `remember`, `knowledge`, and `forget` to manage them; confirming a
mission also remembers its org-level choices automatically.

## What it never does

- Run `terraform apply` / `tofu apply`, or call any cloud write API.
- Use cloud credentials. Validation needs none.
- Claim a scan passed when it did not run.

## Run it

There are two ways to run it. Both use the same single plugin, `iacgenius`: the mission tools, the desk engine,
the guard that refuses `apply`, and the **IaC Board** tab.

**The full Community Edition on AWS.** One instance, a pinned Hermes 1.0.8 image, your model key, plus the
`iacgenius` profile and its skills. See [`deploy/aws-single/README.md`](deploy/aws-single/README.md). The toolchain
(terraform, tflint, checkov) and a shared provider cache install once and are reused, so there are no per-mission
provider downloads.

**Just the plugin, in the Hermes you already run** (Linux, Hermes 0.23.1 or later):

```bash
hermes plugins install iacgenius && hermes plugins enable iacgenius
```

Install `terraform`, `tflint` and `checkov` yourself on this path; a tool that is missing is reported as `NOT_RUN`.
The plugin has no skills of its own. Details are in the [plugin README](profiles/iacgenius/plugins/iacgenius/README.md).

Coming from the separate `iacg-desk` and `iacg-board` plugins? See
[what to remove](profiles/iacgenius/plugins/iacgenius/README.md#coming-from-iacg-desk-and-iacg-board).

## Status

Early build (0.3.0, on Hermes 1.0.8). It proposes validated code and a reviewable PR; it does not apply infrastructure.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).