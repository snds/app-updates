# Shared checks

These run on pull requests in the snds projects: secrets, workflows, risky code, dependencies, agent
settings, and on-screen text. A project uses them through `.github/actions/review-harness` and
`.github/actions/product-docs`, pinned to a commit of this repo.

`.github/actions/local-ci-gate` tells a workflow whether one of the owner's machines already passed
the commit's checks, so it can skip a job.

This folder and those three actions are a published copy. Don't edit them here: a check on every pull
request compares them with `files.sha256` and fails, and the next publish replaces them.
