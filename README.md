# skops (ARCHIVED 2026-07-31)

> SUPERSEDED. Do NOT install or deploy this repo.

skops was an earlier-generation sovereign ITIL/ITSM orchestration layer. It never
reimplemented ITIL: it wrapped `skcapstone.itil` and the same primitives the live
stack already uses. Its engine is fully superseded by the live skcapstone ITIL and
CMDB stack plus the Atlas operator seat.

Its genuinely useful ideas (plain-language ops onboarding, monitoring ingest
adapters, recurring-incident-to-problem promotion, governance cadences, and
external ITSM/CMDB interop ports) were reviewed and are being harvested into the
new **skbrain** capability pack: a private operations wiki plus ITIL and CMDB,
RAG-backed and Atlas-operated, installable as one signed pluggable bolt-on.

Replacement architecture (internal clawd docs):
- `docs/superpowers/plans/2026-07-31-skops-review-and-salvage.md` (the salvage review)
- `docs/superpowers/specs/2026-07-31-skbrain-ops-wiki-itil-cmdb-architecture.md`
- `docs/superpowers/specs/2026-07-31-sk-ops-pluggable-bolton-and-ootb-install.md`

SECURITY NOTE: `config.py` hardcodes the documented default skmem-pg password,
another reason not to run this. The original README and all code remain in git
history.
