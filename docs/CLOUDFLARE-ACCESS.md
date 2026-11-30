# Cloudflare Access — protected ThermoFLOW panels

This setup protects the data endpoints used by the selected panels on
`https://thermoflow.rafalonthe.net`. The dashboard shell and public panels remain
available without signing in. The protected panels cannot retrieve their data
unless the request passes Cloudflare Access.

## Access policy

Create one reusable Allow policy:

- Name: `ThermoFLOW — owner email`
- Action: `Allow`
- Include: `Emails` → add the one permitted mailbox in the Cloudflare dashboard
- Do not add a whole email domain or an `Everyone` rule.
- Authentication provider: enable **One-time PIN** and disable other providers
  for these applications if OTP must be the only login method.

The permitted email address is intentionally not stored in this repository.

Cloudflare OTP sends a single-use code to an address that matches the Allow
policy. The PIN expires after 10 minutes. See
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

For each application:
1. Add the public hostname and the exact path above.
2. Attach the reusable Allow policy.
3. Select **One-time PIN** as the identity provider.
4. Save the application.

Do not create an Access application with an empty path for this hostname:
that would put the entire dashboard behind login.

## Why Diagnostics has its own history URL

The public History tab and Diagnostics both previously used `/api/history`.
Protecting that shared URL would also break the public History tab. Diagnostics
now uses `/api/diagnostics/history`, which returns the same bounded history
projection but can be protected independently. The public `/api/history`
endpoint remains unchanged.

## Verification checklist

Test in a private/incognito browser window with no existing Cloudflare session:

- `/api/fibaro/dashboard?days=14` → Access login; after OTP, JSON response.
- `/api/system/storage` → Access login; after OTP, JSON response.
- `/api/diagnostics` and `/api/diagnostics/history?hours=24` → Access login.
- `/api/thermoflow/v1/shadow`, `/intelligence`, and `/acceptance` → Access login.
- `/api/status`, `/api/statistics`, and `/api/history` → remain public.
- Root dashboard and the ordinary Overview/Fuel/History panels → remain public.

Also verify that the origin cannot be reached directly around Cloudflare. Cloudflare
recommends validating Access tokens at the origin (for example, through the
Cloudflare Tunnel **Protect with Access** setting) so a routing mistake cannot
bypass the edge policy. See
[Publish a self-hosted application](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/).

## Scope

This repository change only separates the Diagnostics history endpoint. The
Cloudflare Access applications and email policy must be created in the
Cloudflare account; they cannot be provisioned from this repository.
