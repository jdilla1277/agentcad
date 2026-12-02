# Account-wide cloud retention

Prepared for the next client release. Requires a host with retention controls
and verified deletion enabled. Check the actual host before promising support.

Your account starts with **Keep until deleted**. You can instead expire remote
design files after one hour, one day, seven days, or thirty days. This covers
submitted scripts/models, generated versions, renders, exports and reports.
Existing work is affected too. Expiration blocks access and further processing;
a daily cleanup removes stored copies afterward. Pending cleanup is not proof
of completed deletion. Read the host's published deletion allowance.

Use your self-service account key or approved CLI connection, then:

```sh
agentcad cloud retention status
agentcad cloud retention preview --after 1h
# Review the preview and get the account owner's agreement, then use its values:
agentcad cloud retention set --after 1h --revision REVISION --confirm TOKEN
agentcad cloud retention status
```

Choices for `--after`: `keep`, `1h`, `1d`, `7d`, `30d`. A stale preview fails;
read and confirm a fresh one. There is no implicit confirmation. Increasing
retention or choosing Keep never restores expired content. Polling/downloading,
reconnecting, key rotation and replaying an existing request do not reset clocks.
A version's original job completion starts its timer. Unfinished jobs have a
bounded processing grace. Reports/exports produced by new jobs have their own
timers. New processing can be refused if a source expires before it can finish.

Local and hosted MCP provide `cloud_retention`, `cloud_retention_preview` and
`cloud_retention_set`. Their duration is seconds: 3600, 86400, 604800, 2592000,
or null for Keep. Pass the returned revision as `expected_revision` and the exact
`confirmation` token to set. Agents must obtain owner agreement before applying
an irreversible change. Legacy manually provisioned pilot keys cannot change
account policy.

The API exposes `GET /v1/retention`, `POST /v1/retention/preview` and
`PUT /v1/retention`. Web `/account/retention` confirms status without edit controls.
Expired content returns HTTP 410; job polling retains history and explains that
files are unavailable. Completed deletion is distinct from expiration and cleanup
overdue status. Retrying a deleted request returns its original history without
re-uploading its input or running a new job.

Content-free usage/cost records and minimal retry/deletion records remain under
the host's separate operational retention policy. Downloads on your computer
and material sent to your LLM/provider follow that recipient's policy. There
are no project/version exceptions in this release. Experimental staged changes
are unavailable with automatic retention because their files are shared across
attempts; ordinary cloud runs/imports remain supported.
