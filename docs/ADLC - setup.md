# ADLC setup

*Last updated: 2026-12-26*

You set up ADLC once for each repository, and an agent does almost all of it.
It studies your repository, proposes the configuration, and shows it to you before it commits anything.
This page covers the part that only you can do: sign in, change three settings in Orca, answer a few questions, and approve the result.

- [Before you start](#before-you-start)
- [Install ADLC](#install-adlc)
- [Approve the result](#approve-the-result)
- [Upgrade ADLC](#upgrade-adlc)

---

## Before you start

### Sign in to your coding agents

Install all three, start each one, and sign in:

1. **Claude Code**
2. **Codex**
3. **Antigravity**

Together they work best: agents from different providers check each other's work, and ADLC spreads the work across your subscriptions.

### Change three settings in Orca

Do this once on each computer:

| Setting | Choose | Why |
| --- | --- | --- |
| **Workspace Directory** | A folder outside your repository, with **Nest Workspaces** on | Workspaces inside the repository prevent ADLC from reusing test results. |
| **Branch Prefix** | **None**, with **auto-rename branch from work** off | ADLC finds a feature by the name of its branch. |
| **Ask Before Deleting Workspaces** | On | Deleting a workspace deletes the unsaved work in it. |

### Connect Linear

If you plan your work in Linear, open **Orca Settings → Integrations → Linear**, connect it, and select your workspace.
Orca keeps the credential, so no agent ever sees it.
If you do not use Linear, skip this step and tell the agent so.
When you start a feature, add *"without a Linear issue"*.
ADLC then sends nothing to Linear.
If a feature leaves some work for later, the agent keeps the list in the feature's retrospective and shows it to you at the end.

### Know what leaves your computer

ADLC has no server of its own, but the services you use with it receive your data:

| Service | What it receives | How to limit it |
| --- | --- | --- |
| **AI providers** (Anthropic, OpenAI, Google, and xAI if you choose Grok) | Everything the agents read: code, documents, test output, and Linear issues | Keep private records out of the repository, the tests, and Linear issues. |
| **GitHub**, or wherever you host the repository | The code, the specification, the reviews, your decisions, the text of the Linear issue, test results, and the name of your computer, at the latest when the feature merges | Keep the repository private. |
| **Linear** (optional) | New issues, a comment after each stage, and the final report | Do not connect it, tell the agent that you do not use it, and start features *"without a Linear issue"*. |
| **TypeSafe** (optional) | Requests and specifications when Claude Code and Codex cannot answer, and code changes if you choose it to select tests | Do not add its key. Without a key, it receives nothing. |

---

## Install ADLC

Open the [latest release](https://github.com/PowerInside-Lab/adlc/releases/latest), copy the link to the file that ends with `.whl`, and give this request to an agent in your repository:

> Install ADLC in this repository using this release wheel: PASTE THE LINK HERE.
> Follow the bundled setup procedure, show me the configuration diff, and wait for my approval before committing it and starting a test feature.

The agent finds out most things by itself and asks you only about the rest.
If you already know the answers, add them to the request:

- **Linear** — which team and project new issues go to.
- **Product documents** — which documents say how your product must behave.
- **Tests** — which tests cost money or must not run on their own.
- **Budget** — whether the default limit of USD 50 per feature for paid test runs suits you.

### Choose the optional Codex rule

If you use Codex, the agent asks one separate question: may Codex run ADLC commands without asking you each time?

- **If you say no,** nothing changes: Codex keeps asking, and the setup continues.
- **If you say yes,** you confirm less often, but these commands then run outside the protection of the Codex sandbox and can execute code from the repository.
  If someone puts malicious code there, it can read the passwords and keys on your computer and send them out.
  Once the rule is committed, it applies to everyone who trusts this repository in Codex.

If you are not sure, say no.

---

## Approve the result

The agent shows you exactly what it wants to add to the repository and what it could not check.
Nothing is committed until you approve.

After your approval, the agent commits the setup and runs a small test feature to prove that everything works.
If something still needs you, such as a missing sign-in, it says so.

Now you can start your first real feature: see the [ADLC guide](ADLC%20-%20guide.md#start-a-feature).

---

## Upgrade ADLC

Tell an agent: *"upgrade ADLC to the latest release"*.
It reads the [changelog](../CHANGELOG.md), makes the changes that the release needs, and puts everything into one commit that you can review.

You do not have to stop the features that are already running; they can pick up the new version when they merge.
If the new version causes trouble, ask the agent to revert the upgrade.
