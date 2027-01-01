# 0009. Retire the GitHub Pages rollback copy

Status: Accepted (owner decision, 2027-01-01)
Date: 2027-01-01
Deciders: Chelsea Kelly-Reif
Relates to: ADR 0008, whose move to S3 and CloudFront stands. This ends the part
of it that kept GitHub Pages as the way back.

## Context

With city and ZIP code pages (#86) and prior-year totals (#83), the published
tree is about 1,117 MB. GitHub Pages takes 1 GB, so the rollback copy could no
longer follow the site. A copy that stops being updated would answer a rollback
with old figures about named schools.

## Decision

Publish both features in full and stop publishing to GitHub Pages. `pages.yml`
is removed, and with it the weekly deploy staleness sentinel, which read only
the GitHub Pages deployment record.

## Consequences

- The way back is to revert the commit on `main`. ci runs and
  `site-publish.yml` syncs the previous tree. The bucket is also versioned and
  keeps superseded objects for 30 days by its template.
- There is no second host. An outage of S3 or CloudFront is an outage of the
  site.
- `live-integrity.yml` remains the check that reads the served origin, daily.
  Nothing now reports how many commits a stale deploy is behind.
- Turning GitHub Pages off in the repository's settings is the owner's step.
  Until then it keeps serving its last tree at the `github.io` address.
