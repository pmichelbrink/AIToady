# AIToady.EmailArchive

Extract mbox email archives into one JSON file per conversation, then ask questions about them
with a local LLM. The browser UI works from any machine on the network. All processing runs
on the host machine.

- **Extract** (host only): reads `.mbox` and `.eml` files (Gmail Takeout, Thunderbird, Apple Mail
  exports, ...). Writes one file per conversation and saves attachments. Removes quoted replies
  and signatures from the text the LLM sees. Shows live stats and a log.
- **Vector Index** (host only): embeds the cleaned text with a local embedding model. Updates
  only re-embed conversations that changed.
- **Ask** (everyone): chat with any installed local model. Answers cite the emails they used.
  Citations open the conversation, and attachments can be downloaded from the answer.

## Setup

```powershell
.\run.ps1 -Setup     # installs Python 3.12, Node.js and Ollama if missing, builds the UI, pulls models
.\run.ps1            # starts the server on port 8020
```

Open `http://localhost:8020` on the host. Other machines use `http://<host-ip>:8020`; the
script prints the addresses. Windows Firewall blocks other machines until you allow the port.
Run this once in an administrator PowerShell:

```powershell
New-NetFirewallRule -DisplayName 'AIToady Email Archive' -Direction Inbound -Protocol TCP -LocalPort 8020 -Action Allow -Profile Private
```

### Access codes for other machines

The first time a remote browser opens the app, it asks for an access code:

1. The remote user chooses **Request access code**.
2. A 6-digit code pops up in the app on the host, and is also printed in the server console.
   Keep the app open in a browser on the host to see the pop-up.
3. The remote user types the code. Their browser stores a token in a cookie for 400 days, so they
   are not asked again unless they clear cookies or the host revokes the device.

On the host, the devices icon in the top bar lists pending requests and devices with access.
Pending requests can be denied there, and devices can be revoked.

Codes expire after 10 minutes. Each code only works from the IP address that requested it, and
allows 5 attempts. An IP address that enters 10 wrong codes in an hour is blocked for the rest of
that hour. Tokens are stored only as SHA-256 hashes, in `<dataDir>\access.db`.

The app uses plain HTTP, so someone who can capture traffic on your network could copy a token.
Only open the port on a network you trust. Use `.\run.ps1 -LocalOnly` to keep the UI on the host.
Set `requireAccessCode` to `false` to let anyone on the network in without a code.

## Models

The defaults suit a 16 GB GPU:

| Purpose | Model | Size |
|---|---|---|
| Embeddings (vector index) | `qwen3-embedding:0.6b` | 0.6 GB |
| Answers (default) | `gemma4:12b` | 8 GB |
| Answers (alternative) | `gpt-oss:20b` | 14 GB |

The UI lists every model from every running host: Ollama, plus OpenAI-compatible servers such
as LM Studio, llama.cpp and Jan on their default ports. Edit `providers` in `config.json` to
add others. Chat and embedding models are told apart by Ollama's model capabilities, or by
name for other servers.

Changing the embedding model rebuilds that source's index. The chat model can change at any time.

## Using it

1. **Extract**: create a source, enter a file or folder path on the host, choose **Find archives**,
   then **Extract**. Run it again with later archives whenever you like:
   - messages already extracted are skipped (matched by Message-ID, or by a content fingerprint
     when there is none);
   - new replies are added to the existing conversation file;
   - if a new message links two conversations, they are merged into one file.
   **Senders to skip** (on the Extract page) lists senders whose emails you may not want, such as
   social network notifications, newsletters and store promotions. Suggestions come from the
   emails already extracted into the source: senders you never wrote to that send bulk mail
   (unsubscribe or bulk headers), use automated addresses (`noreply@`, `notification@`...) or are
   social networks. A company's addresses are grouped into one domain entry, for example
   "Anyone @ facebookmail.com". You can also add an address or domain by hand. Nothing is
   skipped until you check it, and choices are saved per source in `<source>\skip_senders.json`.
   Checked senders are left out of later extractions and counted as "Skipped senders". Emails
   already extracted stay until you click **Remove … extracted emails**, which shows the counts,
   asks for confirmation, then takes those emails out of their conversations, deletes conversations
   left empty, and deletes attachments no other email uses. Changed conversations need
   **Update index** afterwards. Skipped and removed emails are not recorded, so if you uncheck a
   sender and extract the same archive again, its emails are picked up.
2. **Vector Index**: pick the source and the embedding model, then **Build index**. After later
   extractions, choose **Update index**.
3. **Ask**: pick a source and a model and ask a question.
4. **Email Details Search**: find emails by their details without the LLM. Every field you fill in
   must match:
   - **From**, **To / Cc** and **Subject** match any part of the text, ignoring case.
   - **Body** matches whole words, including other word endings ("invoice" finds "invoices"),
     and "quoted phrases". It searches the email's own text, without quoted replies or signatures.
   - **From date** and **To date** accept dates typed or pasted in almost any format: `6/26/2009`,
     `2009-06-26`, `Jun 26 2009`, `26 June 09`, an email header such as
     `Fri, 26 Jun 2009 05:53:45 +0000`, `today` or `yesterday`. Ambiguous numeric dates use the
     browser's locale order (month first for US English). Without a year, the most recent past
     date is used. The line under each field shows how it was read. With only a From date, the
     search covers that one day. Days are in the browser's time zone, and both ends are included.
   - **Attachment** matches any part of the original file name (`invoice`, `.pdf`), or the stored
     file's name, full path or hash prefix (`07c170a35f`).
   - **Only emails with attachments**.
   - Click a column header to sort by it, and click again to reverse. Text columns ignore case,
     leading punctuation and emoji, and Subject ignores "Re:" and "Fwd:". Attachments sorts by
     how many an email has.

   Results link to the conversation, and attachments download under their original names.
   Everyone with access can use this tab.

   **Ask about these results** sends a question about exactly the listed emails (up to 500; use
   Load more to include more) to a language model, for example "Find all of the unique order
   totals and give me the sum". Emails are numbered as in the # column, and the answer cites
   them. If the emails don't fit in one prompt, they are read in batches: the model notes the
   facts the question needs from each batch (with email numbers, order numbers, dates and
   amounts), then answers from all the notes. The model is told to count an item mentioned in
   several emails (confirmation, shipped, delivered) only once. Links are removed from the text
   it reads, and attachment contents are never sent. Check totals against the cited emails:
   local models make arithmetic and matching mistakes. `gpt-oss:20b` is usually more careful
   with numbers than `gemma4:12b`.

## How it works

- **Threading** uses `Message-ID`, `In-Reply-To` and `References`, plus Gmail's `X-GM-THRID`.
  If a reply (`Re:`, `Fwd:`, ...) has no usable references, it joins a conversation with the same
  subject, a shared participant and activity within 120 days.
- **Cleaning** (`backend/app/cleaner.py`) prefers the plain-text body and converts HTML when
  there is no plain text. It cuts quoted history ("On ... wrote:", Outlook "From:/Sent:" blocks,
  `>` lines) and removes signatures. A signature is any of:
  - the text after the `-- ` delimiter;
  - device footers ("Sent from my iPhone") and confidentiality disclaimers;
  - lines that keep ending one sender's messages. A line counts once it ends at least 3 messages
    and 30% of that sender's messages. After each extraction, the conversations it touched are
    cleaned again using the final counts.

  Forwarded messages are kept in full after the sender's own text. A forward starts at a marker
  ("---------- Forwarded message ---------", "Begin forwarded message:") or, when the subject
  starts with "Fw:"/"Fwd:", at a "From:/Sent:" block or quoted text. A reply that quotes a forward
  still drops the quote.

  The original bodies are always kept unchanged. When the cleaning rules change, the server cleans
  existing conversations again at startup (a "clean" job); then run **Update index** for the
  conversations that changed.
- **Retrieval** combines vector similarity with SQLite FTS5 keyword search (reciprocal rank
  fusion). Names, invoice numbers and exact phrases are found even when embeddings miss them.
  Up to 12 messages are passed to the model, limited to what fits in `numCtx` (default 16384 tokens).
- **Attachments** are stored once per unique file (SHA-256). Only their file names are indexed
  and shown to the LLM. Their contents never are.
- **Thumbnails** of image and PDF attachments (first page) appear in the conversation viewer and
  the Email Details Search results. They are made on first view and cached as small WebP files in
  `<source>\thumbnails\`; other file types show an icon. Clicking an image or PDF opens it in a
  new tab; every other type downloads. Images over about 64 megapixels are not previewed.

The file format is documented in [FORMAT.md](FORMAT.md) for writing an importer.

## Configuration

Copy `config.example.json` to `config.json` to change settings. Environment variables override
it: `EMAIL_DATA_DIR`, `EMAIL_PORT`, `EMAIL_HOST`, `EMAIL_CHAT_MODEL`, `EMAIL_EMBED_MODEL`,
`EMAIL_NUM_CTX`, `EMAIL_MAX_CONTEXT_MESSAGES`, `EMAIL_REQUEST_TIMEOUT`, `EMAIL_SAVE_RAW_EML`,
`EMAIL_REQUIRE_ACCESS_CODE`.

| Setting | Default | Meaning |
|---|---|---|
| `dataDir` | `C:\AIToady\EmailArchive` | Where sources, logs and indexes are stored |
| `port` | `8020` | Web UI and API port |
| `numCtx` | `16384` | Context window requested from Ollama |
| `maxContextMessages` | `12` | Most emails passed to the model per question |
| `saveRawEml` | `false` | Also keep each original message as `.eml` (exact copies for import) |
| `requireAccessCode` | `true` | Remote browsers must enter a code from the host before they can query |

Host-only features are allowed for requests from this machine's own addresses (loopback or any
local interface IP). The check uses the connection's address, not request headers.

## Development

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
cd backend; ..\.venv\Scripts\python.exe -m pytest       # backend tests
..\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8020 --reload
cd ..\frontend; npm test                                 # frontend tests (date parsing)
npm run dev                                              # UI with hot reload on http://localhost:5173
```

The Vite dev server forwards `/api` to port 8020. Every dev-server request reaches the backend
from 127.0.0.1, so the dev UI always counts as the host.
