# Free recall check: the retention front door

Plan, 2026-12-28. Steps 1 to 3 are built on the branch `feat/recall-check`; a real clinic export has not been tried.

## Why

The free offering should be about retention. Google already gives a business its review link and QR code, and a rating lookup tells an owner nothing new. Google does not know a clinic's patients.

## What a clinic gets

A public page at `/reputation/check` (the address can change). The visitor chooses a CSV file of visits and sees:

- how many patients have **not been seen** in 3, 6 and 12 months;
- the same, by the treatment at their last visit;
- if they type a typical visit value: what one more visit from each of those patients would be worth.

Then: "Request an account to see who they are and follow up", using the request form that is already live.

No account, no key and no charge per use.

## The file

| Column | Needed | Notes |
|---|---|---|
| patient | yes | Any stable reference. A code is enough; names and phone numbers are not needed. |
| visit date | yes | `YYYY-MM-DD` or `DD/MM/YYYY`, as the product's import accepts |
| treatment | no | Adds the breakdown |
| status | no | Cancelled and no-show visits are ignored |

The page offers a sample file, lets the visitor pick which column is which, and reports the rows it could not read.

## Counting rules

- A patient counts once, by their latest visit.
- A patient with a visit dated after today is not counted as missing.
- "Not seen since" is the wording, not "lost": some patients finished a one-off treatment.
- The visitor's own date is "today". This is the one place a date does not come from the server, because nothing is sent to it.
- The periods are months. The signed-in dashboard's lapse bands are 30 and 60 days, so the two will not match, and the page should not use the word "lapsed".
- The value figure is labelled an illustration, not a forecast.

## Privacy

The file is read in the browser and never sent.

- The page is served with a stricter policy, `connect-src 'none'; form-action 'none'`, so the browser itself blocks sending.
- A test checks that header and that choosing a file makes no request.
- No analytics, no storage in the browser, nothing from outside sites.
- The page says all this in one sentence next to the file button.

## How to build it

- A second Vite entry in `web/ui`, React and TypeScript like the app. No new dependency.
- The counting is a plain function with its own tests. CSV reading must handle quoted fields and a byte-order mark.
- One route that serves the built page with the stricter policy.
- No database change and no new API.
- Limit the file to 5 MB so a wrong file does not freeze the browser.

## Public pages

- The landing page leads with the check. The review toolkit becomes one of the things an account includes, without presenting the QR code as something special.
- Remove the rating lookup: `/reputation/audit`, the Places code, its limits and settings, and its tests.
- The request form and approval screen stay.

## Steps

1. Counting and CSV reading, tests first.
2. The page and its route, with the no-sending tests and a phone-width check.
3. Change the landing page and remove the rating lookup.
4. Try it with a real export from a clinic.

## Done when

A clinic's own export gives counts that match a hand count on a small sample, the page sends nothing, and the full test suite passes.

## Before building

Ask a few clinics what they can export. It decides which date formats and column layouts matter, and whether they would open patient data on a website at all.

## Still open

- A privacy policy and terms for the public pages. The request form is already live without them.
- Is `/reputation/...` still the right address for a retention offer?
