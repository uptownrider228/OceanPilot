# Operating the MVP

## Local operation

Use the two commands in the README, one backend worker and a single browser origin. Start with a new browser profile and synthetic data. Stop both processes with Ctrl-C. A new visitor starts without an enterprise source. Disabling demo mode switches back to that visitor's uploaded sources. Sessions are not durable.

The model key and Sandbox key belong only on the server. Set the directory for private source data with the **process environment** variable OCEANPILOT_DATA_DIR; keep it outside the repository with restrictive permissions. The default is the ignored .phase07b directory. Local ETA history may also exist under .phase05. Never include these directories, a real workbook, .env, a local model catalog, cookies or raw chat/evaluation transcripts in an issue, screenshot, archive or release.

## Public deployment decision: hold

A Vite development proxy and a loopback-only API are intentionally not a public hosting configuration. Origin checks, the visitor cookie and bounded agent turns are not internet rate limiting or an account-wide spending ceiling.

Proposed low-maintenance interview demo: one TLS origin, one Render Free web service and one worker, serving prebuilt assets and FastAPI together. Use only synthetic data and Sandbox, ideally disable customer uploads for the public demo. No database or persistent disk. This is a plan, not a deployed service. Do not publish the existing dev server or use an anonymous tunnel.

Before turning it on:

1. Use a separate least-privilege provider key with a verified **hard** spending or token allocation. Alerts alone are insufficient. If no enforceable ceiling exists, leave public chat off.
2. Require an exact HTTPS origin/host, Secure & HttpOnly cookies, controlled proxy trust and same-origin writes. Reject unknown hosts and cross-origin requests. Test session, file, download and monitoring isolation with two independent browsers.
3. Limit by visitor and globally; include initial model verification, all LLM calls in multi-step turns, external tracking and retry paths. Bound concurrency and disk usage. Restarting or clearing a cookie must not reset the effective global spend ceiling.
4. Confirm cold-start and restart behavior, service capacity (the current local catalog caps resident profiles at 32), cleanup, HTTPS and denial paths on the actual host. Only then add a verified URL to the README.

Free hosting compute can be $0/month within allowance. Render Free sleeps after inactivity and local data can disappear on restart, redeploy or sleep; it is not storage for a company's ledger. Bandwidth/build limits can incur charges depending on billing settings. Model usage is separate and depends on tokens; a multi-step turn can make multiple calls. No paid logistics plan is needed for supported Sandbox examples. See https://render.com/docs/free for current limits. Until deployment, there is **no new cloud infrastructure cost**.

## Maintenance and recovery

- Check /health, then a synthetic query; a green health response alone does not prove the upstream model or tracker works. Preserve Sandbox labelling.
- Rotate exposed keys at the provider. Update only the backend environment, restart and verify; never post a key to chat or GitHub.
- Before upgrading dependencies, rerun Python tests, frozen frontend install/build, browser isolation/import checks and package advisories. Keep research runs separate from release artifacts.
- Keep only authorized private backups outside Git. To remove an upload use Data Sources. For a complete disposable demo reset, stop the service and rotate to a fresh private data directory; never clear a user's work directory to test a release.
- To reproduce the MVP, use the v1.0.0 tag in a separate checkout. Do not force-push private branches or all tags to the public repository.
