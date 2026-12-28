# Reputation: the manual review toolkit

Plan, 2026-12-28. Built on the branch `feat/review-toolkit`; a scan with a real phone is still to do.

## What it is

A signed-in clinic gets a QR code for its Google review link, a printable reception sheet and a neutral invitation to copy. It needs no Google API access and stores no patient data.

It is the first slice of the RetainIQ Reputation specification (v1.0, 28 December 2026).

## Assumptions (confirmed by going ahead with the build)

- The current stack stays (FastAPI, plain SQL, React and Vite). The specification assumes Next.js and Prisma.
- We onboard pilot clinics ourselves. The public audit and self-serve sign-up are not part of this.
- One organization is one clinic. Multiple locations are not part of this.

## Already there

- The clinic's review link: `clinic_settings.review_url`, set by an admin under Outreach → Templates.
- Review-request follow-ups sent by a person over WhatsApp. A patient's rating no longer affects who gets one (`0a48dd3`).

## What to build

| Part | Approach |
|---|---|
| QR code | SVG and PNG, made on request from the saved link and returned by `GET /api/outreach/review-toolkit` as data URLs, so the demo access code still applies. Nothing is stored. |
| Reception sheet | A print view in the app with the clinic name, the QR code and one neutral line. The browser prints it or saves it as PDF. |
| Invitation text | Fixed English text with the clinic name and link, and a Copy button. |
| Screen | A "Review toolkit" section in the Outreach tab, with "Open link" so staff can check the destination. |

**Permissions:** `outreach.view` (staff and above) to use the toolkit. `outreach.manage` (admin) to change the link, as now. No new permission.

**One new dependency:** `segno`, a small pure-Python QR library. It avoids writing a QR encoder. A print view avoids a PDF library.

**No schema change.** Downloads, prints and copies are recorded in `audit_logs` with no link text or patient data. `POST /api/outreach/review-toolkit/activity` records them, including downloads.

## Wording rules

- Ask for honest feedback. No discount, gift or reward.
- Everyone gets the same invitation, however satisfied they seem.
- Nothing that pressures a patient to review at the clinic, and no review targets for staff.

## Steps

1. QR endpoint, with tests first: no link set, correct target, each clinic gets only its own code, roles, rate limit.
2. Activity endpoint, with tests for what is recorded and what is not.
3. Toolkit screen and print view, with UI tests and a check on a phone-width screen.
4. Print a sheet and scan it with a real phone.

## Done when

A clinic with a saved link can print a sheet whose code opens its review page, and a clinic without one is told how to add it. The full test suite passes.

## Open questions

- Any `https://` address is accepted as a review link today. Should the screen warn when it is not a Google address?
- Is English enough for the pilot, or is Hindi needed?

## Not in this plan

Public audit, sign-up, Google connection and review inbox, AI reply drafts, plans and payments, analytics, automated invitations.

Findings that affect those later parts, from Google's published pages as read on 2026-12-28 (no "last updated" date was shown):

- Stored Business Profile content is limited to 30 days and may not be manipulated or aggregated, which puts sentiment, theme and trend analytics over Google reviews in doubt.
- API access requires a Business Profile of our own, verified and active for 60 days or more, with a website. Worth starting now.
- It is unclear whether one API project may serve many clinics. Confirm before building the integration.
