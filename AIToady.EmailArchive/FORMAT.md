# Extracted email format

Each email source is a folder under the data directory (default `C:\AIToady\EmailArchive\sources\<slug>`).
This document describes the files in it, so other programs can read them, for example to import
the email into another mail system.

```
<source>/
  source.json                         {"name": "...", "created": "..."}
  threads/<id[:2]>/<id>.json           one file per conversation (format below)
  attachments/<sha[:2]>/<sha256><ext>  attachment contents, stored once per unique file
  raw/<sha[:2]>/<sha256>.eml           original messages, only when "saveRawEml" is on
  index.db                             SQLite used by this app (de-duplication, search index)
```

An importer needs only `threads/` and `attachments/` (plus `raw/` if enabled). `index.db` is
internal to this app and can be rebuilt.

## Conversation file

All dates are ISO 8601. Text is UTF-8. Paths are relative to the source folder and use `/`.

```jsonc
{
  "format": "aitoady-email-thread",
  "version": 1,
  "threadId": "3f2a9c0d1e4b5a67",
  "subject": "Quarterly plan",          // subject of the earliest message
  "participants": [{"name": "Alice", "address": "alice@example.com"}],
  "firstDate": "2024-01-01T10:00:00+00:00",
  "lastDate": "2024-01-03T08:00:00+00:00",
  "messageCount": 2,
  "created": "2026-12-19T20:00:00+00:00",
  "updated": "2026-12-19T20:05:00+00:00",
  "messages": [                          // sorted by date
    {
      "key": "p1@example.com",           // de-duplication key: Message-ID without <>, or "sha:..." when missing
      "messageId": "p1@example.com",     // null when the message had no Message-ID
      "inReplyTo": ["..."],
      "references": ["..."],
      "date": "2024-01-01T10:00:00+00:00",
      "dateHeader": "Mon, 01 Jan 2024 10:00:00 +0000",
      "from": {"name": "Alice", "address": "alice@example.com"},
      "to": [], "cc": [], "bcc": [], "replyTo": [],
      "subject": "Quarterly plan",
      "labels": ["Inbox", "Important"],  // Gmail labels (X-Gmail-Labels), merged across exports
      "headers": [["From", "Alice <alice@example.com>"], ["Subject", "..."]],
      "bodyText": "original text/plain body, or null",
      "bodyHtml": "original text/html body, or null",
      "cleanText": "text given to the LLM: no quoted replies, no signature; forwarded messages kept",
      "signature": "the signature that was removed from cleanText",
      "quotedTextRemoved": true,
      "attachments": [
        {
          "filename": "plan.pdf",
          "contentType": "application/pdf",
          "size": 48213,
          "sha256": "9b1c...",
          "path": "attachments/9b/9b1c....pdf",
          "contentId": null,             // set for inline images referenced as cid: in bodyHtml
          "disposition": "attachment"    // "attachment" or "inline"
        }
      ],
      "archive": {"file": "C:\\Takeout\\Mail\\All mail.mbox", "offset": 1048576},
      "rawPath": "raw/ab/ab12....eml"    // only when saveRawEml is on
    }
  ]
}
```

## Importing into another mail system

For each message:

1. If `rawPath` exists, import that `.eml` file. It is the original message, byte for byte.
2. Otherwise rebuild a MIME message:
   - Copy `headers` in order. Values are raw: RFC 2047 encoded words and folding are preserved.
     Drop the `Content-Type`, `Content-Transfer-Encoding` and `MIME-Version` headers and let your
     MIME library generate new ones for the structure you build.
   - Body: `bodyText` and/or `bodyHtml` (as `multipart/alternative` when both exist).
   - Attach each file in `attachments` from its `path`, using `filename`, `contentType` and
     `disposition`. Set `Content-ID: <contentId>` on inline parts so `cid:` links in `bodyHtml` work.
   - Apply `labels` as folders or tags if the target system has them.

The rebuilt message matches the original's headers, text and attachments, but not its exact MIME
layout. Cryptographic signatures (S/MIME, PGP/MIME, DKIM) will not verify on rebuilt messages.
Turn on `saveRawEml` before extracting if you need exact copies.

Use `cleanText` only for search or AI use. Always import from `bodyText`/`bodyHtml`, which are unmodified.
