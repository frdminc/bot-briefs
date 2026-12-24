# multiemail-link

Static HTTPS redirect page that opens an email in the FairEmail Android app
by its RFC 5322 Message-ID (FairEmail handles `mid:<url-encoded-message-id>`,
without angle brackets).

Live: https://multiemail-link.pages.dev/

Previously published as `fairemail-link`. https://fairemail-link.pages.dev/ still serves the same pages, so older links keep working.

## Usage

- `https://multiemail-link.pages.dev/m/<url-encoded-message-id>`
- `https://multiemail-link.pages.dev/?mid=<url-encoded-message-id>`
- `https://multiemail-link.pages.dev/m/?mid=<url-encoded-message-id>`
- Optional Gmail fallback: add `?th=<gmail-thread-hex>&account=<email>`
  Picks mobile or desktop Gmail automatically: the Gmail button points to
  the detected one, and a smaller link offers the other.

Surrounding `< >` and whitespace are stripped; raw, encoded and
double-encoded ids are accepted. The page tries `mid:` automatically and
always shows a large "Open in FairEmail" button.

## Email client picker (primary)

- `https://multiemail-link.pages.dev/e/?th=<gmail-thread-hex>&account=<email>&mid=<url-encoded-message-id>`
- `mid` and `account` are optional. `/?th=<hex>&account=<email>&mid=...` shows the same picker
  (Cloudflare Pages redirects `/e?th=...` to `/?th=...`).

The picker never auto-redirects and stores no default. It shows four buttons in this order:

1. Dodosend: `https://dodosend.com/t/<hex>?account=<account>`
2. Desktop Gmail: `https://mail.google.com/mail/?authuser=<account>#all/<hex>`
3. FairEmail: `mid:<url-encoded-message-id>` (shown disabled with a note when `mid` is missing or invalid)
4. Mobile Gmail: `https://mail.google.com/mail/mu/mp/111/?authuser=<account>#cv/All%20Mail/<hex>`

Without `account`, the account-less Gmail/Dodosend URLs are used. If `th` is missing or invalid,
the thread buttons are disabled when `mid` is valid; otherwise an error card is shown.
`/mail/u/<email>/` is never used.

## Smart Gmail thread links

- `https://multiemail-link.pages.dev/g/<gmail-thread-hex>?account=<email>`
- `https://multiemail-link.pages.dev/g/?th=<gmail-thread-hex>&account=<email>`

`account` is optional. The page detects mobile vs desktop
(`navigator.userAgentData.mobile`, mobile user agent, or touch + width <= 820),
redirects to the matching Gmail URL, and shows both buttons with the detected
one highlighted.

- Mobile, with account: `https://mail.google.com/mail/mu/mp/111/?authuser=<account>#cv/All%20Mail/<hex>`
- Mobile, no account: `https://mail.google.com/mail/mu/mp/111/#cv/All%20Mail/<hex>`
- Desktop, with account: `https://mail.google.com/mail/?authuser=<account>#all/<hex>`
- Desktop, no account: `https://mail.google.com/mail/#all/<hex>`

`<hex>` must match `^[0-9a-fA-F]+$` (max 64 chars); otherwise an error card is shown.
`/mail/u/<email>/` is never used.

## Test

```bash
node test/mid.test.js
```

## Deploy

Set `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` (same account as dodo-link).

```bash
npx wrangler@4 pages deploy site --project-name multiemail-link --branch main
```
