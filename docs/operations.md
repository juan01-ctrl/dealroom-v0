# Dealroom operations

## Authenticated service

Configure `DEALROOM_ENV=production` on both the API and worker. Set `DEALROOM_OIDC_ISSUER`, `DEALROOM_OIDC_CLIENT_ID`, `DEALROOM_OIDC_CLIENT_SECRET`, `DEALROOM_OIDC_CALLBACK` and `DEALROOM_OIDC_STATE_KEY` on the API through its secret store. The callback is the application's HTTPS URL ending in `/api/auth/callback`. Strip query strings from authentication route access logs. Apply the access migration before starting the API.

Provision the issuer and stable subject in `challenge_principal` with the corresponding role and creator ID. Give an existing conversation a brand principal only through a verified migration. Browser requests use an opaque HTTPS session and a separate CSRF value. Remove the session row to revoke access. Expired rows can be purged through routine database maintenance.

## Worker and recovery

Production defaults to `DEALROOM_PUBLICATION_MODE=review_only`. This leaves authenticated jobs queued without sending a reply. A separate authenticated review workflow remains required before pilot use. Demo workers are fenced from claiming authenticated jobs. Autonomous publication requires `DEALROOM_PUBLICATION_MODE=autonomous` and a passed release checklist.

Each claim has a 22-second turn budget and at most eight provider requests. At least two seconds of that window are reserved for the deterministic response and persistence. All model stages share one recovery opportunity, available only when measured latency fits. The local Qwen 3.5 9B profile remains evaluation-only following the [turn budget evaluation](challenge-evals/task4-turn-budget.md). An expired lease cannot publish a reply even if a replacement worker has yet to claim the job.

During an incident, switch to review-only and drain the workers. Reconcile pending jobs against committed messages and agreements before resuming. Use the same durable action ID for a retry. Restore a synthetic backup in isolation and time the restore against the release checklist.

## Telemetry

Production turn records expose queue time, processing time, provider step durations, model and revision metadata, resulting status and redacted error classification. Restrict checkpoint database access because recoverable checkpoints contain conversation data. Restrict the existing evaluation workspace to synthetic or explicitly authorized records. Use the release evidence to set latency and provider-error alarms.
