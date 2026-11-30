# Cloudflare Access — protected ThermoFLOW panels

This setup protects selected data endpoints on
`https://thermoflow.rafalonthe.net`. The dashboard shell and public panels remain
available without signing in. The protected panels cannot retrieve their data
unless the request passes Cloudflare Access.

## Access policy

Create one reusable Allow policy:

- Name: `ThermoFLOW — owner email`
- Action: `Allow`
- Include: `Emails` → add the one permitted mailbox in the Cloudflare dashboard
- Do not add a whole email domain or an `Everyone` rule.
- Enable **One-time PIN** as an identity provider and allow it for these
  applications. If OTP must be the only login method, do not enable other
  identity providers for these applications.

The permitted email address is intentionally not stored in this repository.

Cloudflare OTP sends a single-use code to an address that matches the Allow
policy. The PIN expires 10 minutes after the request. See
[Cloudflare One-time PIN documentation](https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/one-time-pin/).

## Access applications

In **Zero Trust → Access controls → Applications**, create Self-hosted
applications for the following hostname/path destinations. Attach the same
Allow policy to every application:

| Application name | Hostname | Path |
| --- | --- | --- |
| ThermoFLOW — Fibaro API | `thermoflow.rafalonthe.net` | `/api/fibaro/*` |
| ThermoFLOW — Backup status API | `thermoflow.rafalonthe.net` | `/api/system/storage` |
| ThermoFLOW — Diagnostics API | `thermoflow.rafalonthe.net` | `/api/diagnostics` |
| ThermoFLOW — Diagnostics history API | `thermoflow.rafalonthe.net` | `/api/diagnostics/history` |
| ThermoFLOW — Intelligence API | `thermoflow.rafalonthe.net` | `/api/thermoflow/v1/*` |
| ThermoFLOW — Model monitoring API | `thermoflow.rafalonthe.net` | `/api/thermoflow/models/monitoring` |
| ThermoFLOW — Data readiness API | `thermoflow.rafalonthe.net` | `/api/thermoflow/data-readiness` |

For each application:
1. Add the public hostname and the exact path above.
2. Attach the reusable Allow policy.
3. Select **One-time PIN** as the identity provider.
4. Save the application.

Do not create an Access application with an empty path for this hostname:
that would put the entire dashboard behind login.

Cloudflare supports public hostname destinations with path patterns and
wildcards. The wildcard entries above are intended to cover the matching API
subpaths, not the dashboard root. See
[Cloudflare self-hosted application setup](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/).

## Why Diagnostics has its own history URL

The public History tab and Diagnostics both previously used `/api/history`.
Protecting that shared URL would also break the public History tab. Diagnostics
now uses `/api/diagnostics/history`, which returns the same history projection
but can be protected independently. The public `/api/history` endpoint
remains unchanged.

## Verification checklist

Test in a private/incognito browser window with no existing Cloudflare session:

- `/api/fibaro/dashboard?days=14` → Access login; after OTP, JSON response.
- `/api/system/storage` → Access login; after OTP, JSON response.
- `/api/diagnostics` and `/api/diagnostics/history?hours=24` → Access login.
- `/api/thermoflow/v1/shadow`,
  `/api/thermoflow/v1/intelligence`, and
  `/api/thermoflow/v1/acceptance` → Access login.
- `/api/thermoflow/models/monitoring` and
  `/api/thermoflow/data-readiness` → Access login.
- `/api/status`, `/api/statistics`, and `/api/history` → remain public.
- Root dashboard and the ordinary Overview/Fuel/History panels → remain public.

Also verify that the origin cannot be reached directly around Cloudflare. Cloudflare
recommends placing Access in front of the origin and validating access at the
edge; where supported, enable Cloudflare Tunnel **Protect with Access** so a
routing mistake cannot bypass the edge policy. See
[Publish a self-hosted application](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/).

## Scope

This repository change only separates the Diagnostics history endpoint. The
Cloudflare Access applications and email policy must be created in the
Cloudflare account; they cannot be provisioned from this repository.
